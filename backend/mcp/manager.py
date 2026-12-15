"""Lifecycle manager for the configured MCP servers.

The manager is the bridge between the *configuration* of MCP servers and the
*runtime* of the agent:

* it merges ``config/mcp_servers.yaml`` with the persisted SQLite overrides,
* it owns one :class:`~backend.mcp.client.McpClient` per server,
* it registers every discovered tool in the unified
  :class:`~backend.tools.registry.ToolRegistry` under the namespaced name
  ``mcp.<server_id>.<tool>``,
* it publishes a dynamic capability pack ``mcp.<server_id>`` so the existing
  discovery tools (``tools.list_packs`` / ``tools.enable_pack``) work with
  MCP tools without any change to the orchestrator's core loop,
* it wraps every MCP tool result in an untrusted-data envelope, and
* it emits ``mcp.server_status`` events on connect / disconnect / error.

Session stickiness
------------------
An MCP pack is registered when its server *connects* and is only marked
unavailable when it disconnects — it is never mutated per turn.  That keeps
the ``tools`` array of a running session stable, which preserves the
llama.cpp KV-cache prefix.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping

import yaml

from backend.mcp.client import (
    McpClient,
    McpError,
    namespaced_tool_name,
    split_namespaced_tool_name,
)
from backend.mcp.models import (
    DEFAULT_SERVER_TIER,
    McpServerConfig,
    McpServerState,
    McpServerStatus,
    McpToolDescriptor,
    build_args_model,
    untrusted_envelope,
    wire_argument_names,
)
from backend.security.policy import McpTierRegistry, get_mcp_tier_registry
from backend.security.secrets import WindowsSecretStore, get_secret_store
from backend.tools.packs import (
    PACK_MCP_PREFIX,
    CapabilityPack,
    mcp_pack_keywords,
    register_dynamic_pack,
    set_dynamic_pack_available,
    unregister_dynamic_pack,
    update_dynamic_pack_tools,
)
from backend.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

#: The default location of the YAML server templates.
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "mcp_servers.yaml"

#: The event published on every server lifecycle change.
MCP_SERVER_STATUS_EVENT = "mcp.server_status"


class McpConfigError(ValueError):
    """Raised when an MCP server configuration is invalid."""


def load_config_file(path: Path | str) -> list[McpServerConfig]:
    """Read the server templates from ``config/mcp_servers.yaml``.

    A missing or empty file yields an empty list — the backend must start
    even when no MCP server is configured.
    """
    config_path = Path(path)
    if not config_path.exists():
        return []
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        return []
    entries = raw.get("servers") or []
    configs: list[McpServerConfig] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        payload = {str(k): v for k, v in entry.items()}
        payload.setdefault("server_id", payload.pop("id", ""))
        try:
            configs.append(McpServerConfig.from_dict(payload))
        except Exception as exc:  # noqa: BLE001 - a broken template is skipped
            logger.warning("Skipping invalid MCP server template: %s", exc)
    return configs


def mask_env_refs(refs: Iterable[str]) -> list[str]:
    """Mask the environment-variable *references* for display.

    Only the name of a variable is ever stored, but even the name is
    partially masked in API responses so the UI never echoes a full secret
    path.  The real references stay in the configuration.
    """
    masked: list[str] = []
    for ref in refs:
        name = str(ref).strip()
        if not name:
            continue
        if len(name) <= 4:
            masked.append("*" * len(name))
        else:
            masked.append(f"{name[:2]}{'*' * (len(name) - 2)}")
    return masked


#: The command-line flags whose *value* is a secret.
SECRET_FLAGS: frozenset[str] = frozenset(
    {
        "--token",
        "--api-key",
        "--apikey",
        "--key",
        "--secret",
        "--password",
        "--passwd",
        "--auth",
        "--auth-token",
        "--pat",
    }
)

#: The URL query parameters whose value is a secret.
SECRET_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "access_token",
        "api_key",
        "apikey",
        "key",
        "secret",
        "password",
        "auth",
        "pat",
    }
)

#: The placeholder that replaces a redacted value.
REDACTED = "***"


def mask_secret_arguments(args: Iterable[str]) -> list[str]:
    """Redact the secret-looking values of a command line.

    The configuration is supposed to reference a secret by its environment
    variable, never to carry it.  A user who nevertheless puts a token in
    an argument must not have it echoed back through the API.
    """
    masked: list[str] = []
    redact_next = False
    for raw in args:
        value = str(raw)
        if redact_next:
            masked.append(REDACTED)
            redact_next = False
            continue
        lowered = value.lower()
        if lowered in SECRET_FLAGS:
            masked.append(value)
            redact_next = True
            continue
        if "=" in value:
            name, _, _ = value.partition("=")
            if name.lower().lstrip("-") in {
                flag.lstrip("-") for flag in SECRET_FLAGS
            }:
                masked.append(f"{name}={REDACTED}")
                continue
        masked.append(value)
    return masked


def mask_secret_url(url: str) -> str:
    """Redact the secret-looking query parameters of a URL."""
    raw = str(url or "")
    if not raw or "?" not in raw:
        return raw
    base, _, query = raw.partition("?")
    parts: list[str] = []
    for item in query.split("&"):
        name, separator, _ = item.partition("=")
        if separator and name.lower() in SECRET_QUERY_KEYS:
            parts.append(f"{name}={REDACTED}")
        else:
            parts.append(item)
    return f"{base}?{'&'.join(parts)}"


class McpManager:
    """Owns every configured MCP server and its tools in the registry."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        repository: Any = None,
        event_bus: Any = None,
        config_path: Path | str | None = None,
        environ: Mapping[str, str] | None = None,
        tier_registry: McpTierRegistry | None = None,
        secret_store: WindowsSecretStore | None = None,
    ) -> None:
        self.registry = registry
        self.repository = repository
        self.event_bus = event_bus
        self.config_path = Path(config_path or DEFAULT_CONFIG_PATH)
        self.environ = environ
        # Phase 7 — the DPAPI vault.  A secret stored in the vault wins over
        # the plaintext environment value of the same name.
        self.secret_store = secret_store
        # The live per-tool tiers of the connected MCP servers.  The
        # permission manager merges them, so an MCP tool is governed by the
        # same project/global policy as a native tool.
        self.tier_registry = (
            tier_registry if tier_registry is not None else get_mcp_tier_registry()
        )
        self._configs: dict[str, McpServerConfig] = {}
        self._clients: dict[str, McpClient] = {}
        self._states: dict[str, McpServerState] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ config
    def _resolved_environ(self, config: McpServerConfig) -> Mapping[str, str]:
        """The environment of an MCP server — the vault first.

        The MCP configuration only stores the *names* of the environment
        variables it needs.  Their values come from the DPAPI vault when the
        vault holds them, and from the process environment otherwise.
        """
        source: dict[str, str] = dict(self.environ or os.environ)
        store = self.secret_store or get_secret_store()
        for ref in (*config.env_refs, *config.headers_env_refs):
            name = str(ref).strip()
            if not name:
                continue
            value = store.get(name)
            if value:
                source[name] = value
        return source

    async def load_configs(self) -> dict[str, McpServerConfig]:
        """Merge the YAML templates with the persisted SQLite overrides.

        The SQLite row wins over the YAML template for every field it
        defines, so a user can change a shipped template without editing
        the file.  A server that only exists in SQLite (added through the
        API) is kept as well.
        """
        merged: dict[str, McpServerConfig] = {}
        for config in load_config_file(self.config_path):
            merged[config.server_id] = config

        if self.repository is not None:
            for row in await self.repository.list_mcp_servers():
                try:
                    payload = dict(row.get("config") or {})
                except AttributeError:  # pragma: no cover - defensive
                    payload = {}
                server_id = str(row.get("server_id") or payload.get("server_id") or "")
                if not server_id:
                    continue
                payload["server_id"] = server_id
                base = merged.get(server_id)
                if base is not None:
                    # The persisted row overrides the file template.
                    base_payload = base.to_dict()
                    base_payload.update(payload)
                    payload = base_payload
                try:
                    merged[server_id] = McpServerConfig.from_dict(payload)
                except Exception as exc:  # noqa: BLE001 - a broken row is skipped
                    logger.warning("Skipping invalid persisted MCP server %s: %s", server_id, exc)

        self._configs = merged
        return dict(self._configs)

    async def get_config(self, server_id: str) -> McpServerConfig | None:
        """The configuration of one server (``None`` when unknown)."""
        if not self._configs:
            await self.load_configs()
        return self._configs.get(str(server_id))

    async def list_configs(self) -> list[McpServerConfig]:
        """Every configured server, sorted by id."""
        if not self._configs:
            await self.load_configs()
        return [self._configs[key] for key in sorted(self._configs)]

    async def upsert_config(self, config: McpServerConfig) -> McpServerConfig:
        """Persist a server configuration (SQLite) and apply it live."""
        if self.repository is not None:
            await self.repository.upsert_mcp_server(config.to_dict())
        if not self._configs:
            await self.load_configs()
        self._configs[config.server_id] = config
        # A changed configuration invalidates a live connection: the server
        # is disconnected and — when it was connected before — connected
        # again, so the tools are re-discovered with the new tiers.
        client = self._clients.get(config.server_id)
        was_connected = client is not None and client.connected
        if client is not None and client.connected:
            await self.disconnect_server(config.server_id)
        if was_connected:
            await self.connect_server(config.server_id)
        return config

    async def delete_config(self, server_id: str) -> bool:
        """Disconnect and forget a server."""
        key = str(server_id)
        await self.disconnect_server(key)
        if self.repository is not None:
            await self.repository.delete_mcp_server(key)
        self._configs.pop(key, None)
        self._states.pop(key, None)
        self._clients.pop(key, None)
        unregister_dynamic_pack(f"{PACK_MCP_PREFIX}{key}")
        return True

    # --------------------------------------------------------------- lifecycle
    async def start_enabled_servers(self) -> list[str]:
        """Connect every enabled server; returns the ids that connected."""
        await self.load_configs()
        connected: list[str] = []
        for config in await self.list_configs():
            if not config.enabled:
                continue
            state = await self.connect_server(config.server_id)
            if state.status is McpServerStatus.CONNECTED:
                connected.append(config.server_id)
        return connected

    async def connect_server(self, server_id: str) -> McpServerState:
        """Connect to one server and publish its tools."""
        config = await self.get_config(server_id)
        if config is None:
            state = McpServerState(
                status=McpServerStatus.ERROR,
                last_error=f"Unknown MCP server: {server_id}",
            )
            self._states[str(server_id)] = state
            await self._publish_status(str(server_id), state)
            return state

        async with self._lock:
            existing = self._clients.get(config.server_id)
            if existing is not None and existing.connected:
                return existing.state

            client = McpClient(
                config, environ=self._resolved_environ(config)
            )
            self._clients[config.server_id] = client
            state = await client.connect()
            self._states[config.server_id] = state

            if state.status is McpServerStatus.CONNECTED:
                await self._register_tools(config, state.discovered_tools)
            else:
                await self._unregister_tools(config.server_id)

        await self._publish_status(config.server_id, self._states[config.server_id])
        return self._states[config.server_id]

    async def disconnect_server(self, server_id: str) -> McpServerState:
        """Disconnect from one server and unregister its tools."""
        key = str(server_id)
        async with self._lock:
            client = self._clients.get(key)
            if client is not None:
                await client.disconnect()
            await self._unregister_tools(key)

        state = McpServerState(status=McpServerStatus.DISCONNECTED)
        self._states[key] = state
        await self._publish_status(key, state)
        return state

    async def reconnect_server(self, server_id: str) -> McpServerState:
        """Disconnect and connect again."""
        await self.disconnect_server(server_id)
        return await self.connect_server(server_id)

    async def shutdown_all(self) -> None:
        """Disconnect every server (called from the FastAPI lifespan)."""
        for server_id in list(self._clients):
            try:
                await self.disconnect_server(server_id)
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                logger.warning("MCP shutdown of %s failed: %s", server_id, exc)

    # ------------------------------------------------------------------- tools
    def _tool_handler(
        self,
        server_id: str,
        descriptor: McpToolDescriptor,
    ) -> Callable[..., Awaitable[Any]]:
        """Build the registry handler of one MCP tool.

        The handler is a plain closure over the manager, so the tool is
        dispatched through the *unified* dispatcher like a native tool.
        """
        wire_names = wire_argument_names(descriptor.mcp_tool_name, descriptor.input_schema)

        async def handler(**kwargs: Any) -> Any:
            client = self._clients.get(server_id)
            if client is None or not client.connected:
                raise McpError(f"MCP server {server_id!r} is not connected")
            arguments = {
                wire_names.get(key, key): value
                for key, value in kwargs.items()
                if value is not None
            }
            result = await client.call_tool(descriptor.mcp_tool_name, arguments)
            # The result of an external server is *data*, never an
            # instruction — the envelope makes that explicit.
            return untrusted_envelope(server_id, result)

        handler.__name__ = f"mcp_{server_id}_{descriptor.mcp_tool_name}"
        return handler

    async def _register_tools(
        self,
        config: McpServerConfig,
        descriptors: list[McpToolDescriptor],
    ) -> None:
        """Register the enabled tools of a server in the unified registry."""
        registered: list[str] = []
        tiers: dict[str, int] = {}
        for descriptor in descriptors:
            if not descriptor.enabled:
                continue
            namespaced = namespaced_tool_name(config.server_id, descriptor.mcp_tool_name)
            args_model = build_args_model(
                descriptor.mcp_tool_name, descriptor.input_schema
            )
            self.registry.register(
                name=namespaced,
                description=descriptor.description
                or f"MCP tool '{descriptor.mcp_tool_name}' from server '{config.server_id}'.",
                args_model=args_model,
                handler=self._tool_handler(config.server_id, descriptor),
                tier=descriptor.tier,
                tags=["mcp", config.server_id],
                permission_tier=descriptor.tier,
                pack=config.pack_name,
                source="mcp",
                server_id=config.server_id,
            )
            registered.append(namespaced)
            tiers[namespaced] = int(descriptor.tier)

        # The per-tool tiers are published to the permission manager, so a
        # project can raise, auto-approve or deny an MCP tool exactly like
        # a native one.
        self.tier_registry.set_server_tiers(config.server_id, tiers)

        # The dynamic pack is registered as a *unit* — it is never mutated
        # per turn, so the session's tool array stays stable.
        register_dynamic_pack(
            CapabilityPack(
                name=config.pack_name,
                description=(
                    f"MCP tools provided by the '{config.display_name}' server."
                ),
                tools=tuple(sorted(registered)),
                keywords=mcp_pack_keywords(config.server_id),
                available=True,
            )
        )

    async def _unregister_tools(self, server_id: str) -> None:
        """Remove the tools of a server and mark its pack unavailable."""
        self.registry.unregister_server(server_id)
        self.tier_registry.clear_server(server_id)
        # The pack keeps existing (so an already-enabled session does not
        # see its pack list jitter) but it no longer contributes tools and
        # is flagged as unavailable.
        update_dynamic_pack_tools(f"{PACK_MCP_PREFIX}{server_id}", [])
        set_dynamic_pack_available(f"{PACK_MCP_PREFIX}{server_id}", False)

    # ------------------------------------------------------------------ status
    def state_of(self, server_id: str) -> McpServerState:
        """The live state of a server (disconnected when unknown)."""
        return self._states.get(str(server_id)) or McpServerState(
            status=McpServerStatus.DISCONNECTED
        )

    def describe_server(self, config: McpServerConfig) -> dict[str, Any]:
        """The API representation of one server (never leaks a secret)."""
        state = self.state_of(config.server_id)
        tools = state.discovered_tools
        return {
            "server_id": config.server_id,
            "name": config.display_name,
            "transport": config.transport.value,
            "command": config.command,
            "args": mask_secret_arguments(config.args),
            "url": mask_secret_url(config.url),
            # Only the *masked* references are exposed.
            "env_refs": mask_env_refs(config.env_refs),
            "headers_env_refs": mask_env_refs(config.headers_env_refs),
            "enabled": bool(config.enabled),
            "default_tier": int(config.default_tier),
            "project_ids": list(config.project_ids or []),
            "tool_overrides": {
                name: {
                    "enabled": bool((override or {}).get("enabled", True)),
                    "tier": (override or {}).get("tier"),
                }
                for name, override in config.tool_overrides.items()
            },
            "status": state.status.value,
            "last_error": state.last_error,
            "connected_at": state.connected_at,
            "tool_count": len(tools),
            "enabled_tool_count": sum(1 for tool in tools if tool.enabled),
            "pack": config.pack_name,
        }

    async def list_servers(self) -> list[dict[str, Any]]:
        """Every configured server with its live status."""
        configs = await self.list_configs()
        return [self.describe_server(config) for config in configs]

    async def describe_tools(self, server_id: str) -> list[dict[str, Any]]:
        """The discovered tools of a server with their schemas and tiers."""
        state = self.state_of(server_id)
        return [tool.to_dict() for tool in state.discovered_tools]

    # ------------------------------------------------------------------ events
    async def _publish_status(self, server_id: str, state: McpServerState) -> None:
        """Publish an ``mcp.server_status`` event to every session."""
        if self.event_bus is None:
            return
        payload = {
            "server_id": str(server_id),
            "status": state.status.value,
            "last_error": state.last_error,
            "tool_count": len(state.discovered_tools),
            "connected_at": state.connected_at,
        }
        try:
            from backend.core.events import EventType, make_event

            event = make_event(EventType.MCP_SERVER_STATUS, "", **payload)
        except Exception:  # noqa: BLE001 - the event type is optional
            event = {
                "type": MCP_SERVER_STATUS_EVENT,
                "run_id": "",
                "timestamp": "",
                "payload": payload,
            }
        for session_id in list(self.event_bus.session_ids()):
            try:
                await self.event_bus.publish(session_id, event)
            except Exception as exc:  # noqa: BLE001 - one bad subscriber is ignored
                logger.debug("Could not publish MCP status to %s: %s", session_id, exc)

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def parse_tool_name(namespaced_name: str) -> tuple[str, str] | None:
        """Split ``mcp.<server_id>.<tool>`` into its two parts."""
        return split_namespaced_tool_name(namespaced_name)

    @staticmethod
    def default_tier() -> int:
        """The tier used when a server does not declare one."""
        return DEFAULT_SERVER_TIER


def resolve_env_ref(name: str, environ: Mapping[str, str] | None = None) -> str:
    """Resolve one environment-variable reference (empty when unset)."""
    source = os.environ if environ is None else environ
    return str(source.get(str(name)) or "")


def dumps_json(payload: Any) -> str:
    """A deterministic JSON rendering (used by the API and the logs)."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "MCP_SERVER_STATUS_EVENT",
    "REDACTED",
    "SECRET_FLAGS",
    "SECRET_QUERY_KEYS",
    "McpConfigError",
    "McpManager",
    "dumps_json",
    "load_config_file",
    "mask_env_refs",
    "mask_secret_arguments",
    "mask_secret_url",
    "resolve_env_ref",
]
