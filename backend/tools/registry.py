"""Tool registry with Pydantic argument validation and permission tiers."""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable

from pydantic import BaseModel, ValidationError

from backend.providers.base import ToolSchema

# Permission tiers:
#   0 = auto-execute, no user interaction
#   1 = auto-execute but log for review
#   2 = requires explicit user approval
#   3 = denied in Phase 1
TIER_AUTO = 0
TIER_LOGGED = 1
TIER_APPROVAL = 2
TIER_DENIED = 3


class ToolValidationError(ValueError):
    """Raised when tool arguments do not satisfy the tool's schema."""


class ToolPermissionError(PermissionError):
    """Raised when a tool may not run under the current tier policy."""


@dataclass
class ToolSpec:
    """A registered tool: schema, permission tier and implementation."""

    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[..., Awaitable[Any] | Any]
    tier: int = TIER_AUTO
    tags: list[str] = field(default_factory=list)
    # Phase 2 additions -------------------------------------------------
    # The formal Phase 2 tier (read/modify/execute/sensitive).  The legacy
    # ``tier`` field above keeps its Phase 1 meaning so existing tools and
    # tests are unaffected.
    permission_tier: int | None = None
    # Optional pre-approval preview hook (used to build a unified diff).
    preview: Callable[..., Awaitable[Any] | Any] | None = None
    # Phase 3 addition --------------------------------------------------
    # The capability pack this tool belongs to.  Packs are the unit of
    # session-sticky tool discovery: a pack is enabled once and stays
    # enabled for the rest of the session, so the ``tools`` array sent to
    # the model stays constant (preserving the llama.cpp KV prefix cache).
    pack: str = "core"
    # Phase 4 addition --------------------------------------------------
    # Where the tool comes from.  ``"native"`` for the built-in tools,
    # ``"mcp"`` for a tool discovered on an MCP server.
    source: str = "native"
    # The MCP server that provides the tool (``None`` for native tools).
    server_id: str | None = None

    @property
    def effective_tier(self) -> int:
        """The tier used for approval decisions."""
        if self.permission_tier is not None:
            return self.permission_tier
        return self.tier

    @property
    def requires_approval(self) -> bool:
        return self.tier >= TIER_APPROVAL

    def json_schema(self) -> dict[str, Any]:
        return self.args_model.model_json_schema()

    def to_schema(self) -> ToolSchema:
        return ToolSchema(
            name=self.name,
            description=self.description,
            parameters=self.json_schema(),
        )

    def validate(self, arguments: dict[str, Any]) -> BaseModel:
        """Validate raw arguments against the tool's Pydantic model."""
        raw = arguments or {}
        if "__invalid_json__" in raw:
            raise ToolValidationError(
                f"Invalid arguments for tool '{self.name}': malformed JSON ({raw['__invalid_json__'][:120]})"
            )
        try:
            return self.args_model.model_validate(raw)
        except ValidationError as exc:
            raise ToolValidationError(f"Invalid arguments for tool '{self.name}': {exc}") from exc

    async def execute(self, arguments: dict[str, Any], context: Any = None) -> Any:
        """Validate then invoke the handler with validated arguments.

        When ``context`` is supplied and the handler accepts a ``context``
        keyword, the :class:`ExecutionContext` is injected into it.
        """
        validated = self.validate(arguments)
        kwargs = _handler_kwargs(validated)
        if context is not None and _accepts_context(self.handler):
            kwargs["context"] = context
        result = self.handler(**kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def preview_call(self, arguments: dict[str, Any], context: Any = None) -> Any:
        """Run the optional pre-approval preview hook."""
        if self.preview is None:
            return None
        validated = self.validate(arguments)
        kwargs = _handler_kwargs(validated)
        if context is not None and _accepts_context(self.preview, name="context"):
            kwargs["context"] = context
        result = self.preview(**kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result


def _handler_kwargs(validated: BaseModel) -> dict[str, Any]:
    """Field values of a validated model, keeping nested models as objects.

    ``model_dump()`` would turn a nested model (e.g. an edit block) into a
    plain dict, which breaks handlers that rely on attribute access.
    """
    return {name: getattr(validated, name) for name in validated.model_fields}


def _accepts_context(handler: Callable[..., Any], name: str = "context") -> bool:
    """True when the handler accepts a ``context`` keyword argument."""
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):  # pragma: no cover - builtins
        return False
    parameters = signature.parameters
    if name in parameters:
        return True
    return any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )


class ToolRegistry:
    """Unified registry of every tool the agent may call."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        name: str,
        description: str,
        args_model: type[BaseModel],
        handler: Callable[..., Awaitable[Any] | Any],
        tier: int = TIER_AUTO,
        tags: list[str] | None = None,
        permission_tier: int | None = None,
        preview: Callable[..., Awaitable[Any] | Any] | None = None,
        pack: str = "core",
        source: str = "native",
        server_id: str | None = None,
    ) -> ToolSpec:
        spec = ToolSpec(
            name=name,
            description=description,
            args_model=args_model,
            handler=handler,
            tier=tier,
            tags=tags or [],
            permission_tier=permission_tier,
            preview=preview,
            pack=pack or "core",
            source=source or "native",
            server_id=server_id,
        )
        self._tools[name] = spec
        return spec

    def add(self, spec: ToolSpec) -> ToolSpec:
        self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def require(self, name: str) -> ToolSpec:
        spec = self._tools.get(name)
        if spec is None:
            raise KeyError(f"Unknown tool: {name}")
        return spec

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[ToolSpec]:
        return [self._tools[name] for name in self.names()]

    def schemas(self) -> list[ToolSchema]:
        return [spec.to_schema() for spec in self.all()]

    def schemas_for_packs(
        self,
        packs: Iterable[str],
        *,
        denied: Iterable[str] = (),
    ) -> list[ToolSchema]:
        """Schemas of the tools belonging to the given packs.

        Tools denied by the project policy are never part of the result, so
        a denied tool can never leak into the request sent to the model.
        """
        wanted = {str(pack) for pack in packs}
        blocked = {str(name) for name in denied}
        return [
            spec.to_schema()
            for spec in self.all()
            if spec.pack in wanted and spec.name not in blocked
        ]

    def specs_for_packs(
        self,
        packs: Iterable[str],
        *,
        denied: Iterable[str] = (),
    ) -> list[ToolSpec]:
        """The tool specs belonging to the given packs (denied ones removed)."""
        wanted = {str(pack) for pack in packs}
        blocked = {str(name) for name in denied}
        return [
            spec
            for spec in self.all()
            if spec.pack in wanted and spec.name not in blocked
        ]

    def requires_approval(self, name: str) -> bool:
        spec = self.get(name)
        return bool(spec and spec.requires_approval)

    def unregister_server(self, server_id: str) -> list[str]:
        """Remove every tool that belongs to the given MCP server.

        Returns the names of the tools that were removed.  Used when an MCP
        server disconnects so its tools cannot be dispatched any more.
        """
        target = str(server_id)
        removed = [
            name
            for name, spec in self._tools.items()
            if spec.source == "mcp" and spec.server_id == target
        ]
        for name in removed:
            self._tools.pop(name, None)
        return removed

    def server_tools(self, server_id: str) -> list[ToolSpec]:
        """Every registered tool of the given MCP server."""
        target = str(server_id)
        return [
            spec
            for spec in self.all()
            if spec.source == "mcp" and spec.server_id == target
        ]

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any = None,
    ) -> Any:
        spec = self.require(name)
        if spec.tier >= TIER_DENIED:
            raise ToolPermissionError(f"Tool '{name}' is denied by policy")
        return await spec.execute(arguments, context=context)

    async def preview(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any = None,
    ) -> Any:
        """Compute the pre-approval preview payload of a tool (if any)."""
        spec = self.get(name)
        if spec is None or spec.preview is None:
            return None
        return await spec.preview_call(arguments, context=context)
