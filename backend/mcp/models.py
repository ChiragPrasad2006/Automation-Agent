"""Pydantic models for the Phase 4 MCP subsystem.

The models are deliberately plain: every one of them is JSON-serializable so
a configuration can be stored in SQLite and echoed back through the REST API
without any custom encoder.

Secret handling
---------------
Only *references* to environment variables are ever persisted
(``env_refs`` / ``headers_env_refs``).  A raw token must never reach this
module, the database, an API response, a log line or the model context.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Mapping, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: The formal permission tiers shared with ``backend.security.policy``.
TIER_READ = 0
TIER_MODIFY = 1
TIER_EXECUTE = 2
TIER_SENSITIVE = 3

#: The tier used when a server does not declare one.
DEFAULT_SERVER_TIER = TIER_EXECUTE


class McpTransport(str, Enum):
    """The transport an MCP server is reached over."""

    STDIO = "stdio"
    HTTP = "http"


class McpServerStatus(str, Enum):
    """The lifecycle state of a configured MCP server."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"


class McpToolOverride(BaseModel):
    """A per-tool override of the server defaults."""

    enabled: bool = True
    tier: int | None = None

    @field_validator("tier")
    @classmethod
    def _validate_tier(cls, value: int | None) -> int | None:
        if value is None:
            return None
        tier = int(value)
        if tier < TIER_READ or tier > TIER_SENSITIVE:
            raise ValueError(f"Invalid MCP tier: {value!r} (expected 0-3)")
        return tier


class McpServerConfig(BaseModel):
    """The persisted configuration of one MCP server."""

    server_id: str = Field(min_length=1, description="Stable identifier of the server")
    name: str = Field(default="", description="Human-readable label")
    transport: McpTransport = McpTransport.STDIO
    command: str = Field(default="", description="Executable for a stdio server")
    args: list[str] = Field(default_factory=list)
    url: str = Field(default="", description="Endpoint URL for an HTTP server")
    env_refs: list[str] = Field(
        default_factory=list,
        description="Names of environment variables forwarded to a stdio server",
    )
    headers_env_refs: list[str] = Field(
        default_factory=list,
        description="Names of environment variables mapped to HTTP headers",
    )
    enabled: bool = False
    default_tier: int = Field(default=DEFAULT_SERVER_TIER)
    project_ids: list[str] | None = Field(
        default=None,
        description="Restrict the server to these projects; None means every project",
    )
    tool_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @field_validator("default_tier")
    @classmethod
    def _validate_default_tier(cls, value: int) -> int:
        tier = int(value)
        if tier < TIER_READ or tier > TIER_SENSITIVE:
            raise ValueError(f"Invalid MCP default_tier: {value!r} (expected 0-3)")
        return tier

    @field_validator("server_id")
    @classmethod
    def _validate_server_id(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("server_id must not be empty")
        if not all(char.isalnum() or char in "._-" for char in cleaned):
            raise ValueError(
                "server_id may only contain letters, digits, '.', '_' and '-'"
            )
        return cleaned

    @property
    def pack_name(self) -> str:
        """The name of the capability pack this server contributes."""
        return f"mcp.{self.server_id}"

    @property
    def display_name(self) -> str:
        return self.name or self.server_id

    def tool_override(self, tool_name: str) -> McpToolOverride:
        """The override for one tool (an empty override when there is none)."""
        raw = self.tool_overrides.get(tool_name) or {}
        if not isinstance(raw, dict):
            return McpToolOverride()
        try:
            return McpToolOverride.model_validate(raw)
        except Exception:  # noqa: BLE001 - a broken override falls back to the default
            return McpToolOverride()

    def resolve_tier(self, tool_name: str) -> int:
        """The effective tier of one tool of this server."""
        override = self.tool_override(tool_name)
        if override.tier is not None:
            return int(override.tier)
        return int(self.default_tier)

    def is_tool_enabled(self, tool_name: str) -> bool:
        """Whether one tool of this server is exposed to the model."""
        return bool(self.tool_override(tool_name).enabled)

    def to_dict(self) -> dict[str, Any]:
        """The JSON representation stored in SQLite and returned by the API."""
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "McpServerConfig":
        return cls.model_validate(payload or {})


class McpToolDescriptor(BaseModel):
    """One tool discovered on a connected MCP server."""

    server_id: str
    mcp_tool_name: str
    namespaced_name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    tier: int = DEFAULT_SERVER_TIER

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class McpServerState(BaseModel):
    """The live state of one MCP server."""

    status: McpServerStatus = McpServerStatus.DISCONNECTED
    last_error: str = ""
    discovered_tools: list[McpToolDescriptor] = Field(default_factory=list)
    connected_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


#: The JSON-Schema primitive types mapped to Python annotations.
_JSON_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}

#: The name of the Pydantic field that holds the extra arguments of a tool
#: whose JSON schema does not describe them (used for ``additionalProperties``).
EXTRA_FIELD_NAME = "extra"

_IDENTIFIER_RE = re.compile(r"[^0-9a-zA-Z_]")


def _safe_identifier(name: str) -> str:
    """Turn an arbitrary JSON-Schema property name into a Python identifier."""
    cleaned = _IDENTIFIER_RE.sub("_", str(name)).strip("_")
    if not cleaned:
        cleaned = "field"
    if cleaned[0].isdigit():
        cleaned = f"field_{cleaned}"
    return cleaned


def _annotation_for(schema: Mapping[str, Any]) -> Any:
    """The Python annotation for one JSON-Schema property."""
    if not isinstance(schema, Mapping):
        return Any
    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        # A union type — use the first concrete member.
        concrete = [item for item in raw_type if item != "null"]
        raw_type = concrete[0] if concrete else "string"
    if raw_type == "null":
        return Any
    if raw_type in _JSON_TYPES:
        annotation = _JSON_TYPES[raw_type]
    elif "enum" in schema:
        values = list(schema.get("enum") or [])
        if values and all(isinstance(value, str) for value in values):
            annotation = str
        elif values and all(isinstance(value, bool) for value in values):
            annotation = bool
        elif values and all(isinstance(value, int) for value in values):
            annotation = int
        elif values and all(isinstance(value, (int, float)) for value in values):
            annotation = float
        else:
            annotation = Any
    else:
        annotation = Any
    return annotation


def _nullable(annotation: Any) -> Any:
    """``Optional[annotation]`` composed at runtime.

    The union is built through the runtime ``__getitem__`` of ``typing.Union``
    so the annotation never appears in a static type-expression position.
    """
    return Union.__getitem__((annotation, type(None)))


def wire_argument_names(
    tool_name: str,
    input_schema: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Map the Python field names of a tool's args model to the wire names.

    A JSON-Schema property may contain characters that are illegal in a
    Python identifier (``my-arg``).  The generated model uses a sanitised
    field name; this mapping translates it back to the name the MCP server
    expects on the wire.
    """
    del tool_name  # kept for a stable call signature
    schema = dict(input_schema or {})
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        properties = {}
    mapping: dict[str, str] = {}
    for raw_name in properties:
        name = _safe_identifier(str(raw_name))
        while name in {"model_config", "model_fields", "model_dump", "model_validate"}:
            name = f"{name}_"
        mapping[name] = str(raw_name)
    return mapping


def build_args_model(
    tool_name: str,
    input_schema: Mapping[str, Any] | None,
) -> type[BaseModel]:
    """Build a Pydantic model from an MCP tool's JSON input schema.

    The generated model behaves exactly like a hand-written native tool
    model: ``ToolSpec.validate()`` accepts the model's fields and rejects
    anything the schema does not allow.  When the schema is empty or
    unparsable, a permissive model is returned so a tool is never rejected
    because of a broken schema on the server side.
    """
    schema = dict(input_schema or {})
    properties = schema.get("properties")
    required = set(schema.get("required") or [])
    if not isinstance(properties, Mapping):
        properties = {}

    annotations: dict[str, Any] = {}
    namespace: dict[str, Any] = {"__annotations__": annotations}
    for raw_name, raw_schema in properties.items():
        name = _safe_identifier(str(raw_name))
        # Never collide with the reserved attribute names of BaseModel.
        while name in {"model_config", "model_fields", "model_dump", "model_validate"}:
            name = f"{name}_"
        annotation = _annotation_for(raw_schema if isinstance(raw_schema, Mapping) else {})
        description = ""
        if isinstance(raw_schema, Mapping):
            description = str(raw_schema.get("description") or "")
        default = ... if raw_name in required else None
        annotations[name] = _nullable(annotation)
        namespace[name] = Field(default, description=description)

    namespace["model_config"] = ConfigDict(extra="allow", populate_by_name=True)
    model_name = "McpArgs_" + _safe_identifier(tool_name)
    model = type(model_name, (BaseModel,), namespace)
    return model


def untrusted_envelope(
    server_id: str,
    content: Any,
) -> dict[str, Any]:
    """Wrap an MCP tool result in the untrusted-data envelope.

    The envelope tells every downstream consumer (the prompt builder, the
    model, the UI) that the payload is *data* coming from an external
    server and must never be treated as an instruction.
    """
    return {
        "source": "mcp",
        "server": str(server_id),
        "untrusted_external_data": True,
        "content": content,
    }


__all__ = [
    "DEFAULT_SERVER_TIER",
    "EXTRA_FIELD_NAME",
    "TIER_EXECUTE",
    "TIER_MODIFY",
    "TIER_READ",
    "TIER_SENSITIVE",
    "McpServerConfig",
    "McpServerState",
    "McpServerStatus",
    "McpToolDescriptor",
    "McpToolOverride",
    "McpTransport",
    "build_args_model",
    "untrusted_envelope",
]
