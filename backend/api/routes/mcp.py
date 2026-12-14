"""MCP server management.

Routes
------
``GET    /api/mcp/servers``                   list every server with its status
``POST   /api/mcp/servers``                   add a custom server
``PATCH  /api/mcp/servers/{server_id}``       update a server configuration
``DELETE /api/mcp/servers/{server_id}``       disconnect and delete a server
``POST   /api/mcp/servers/{server_id}/connect``    connect a server
``POST   /api/mcp/servers/{server_id}/disconnect`` disconnect a server
``POST   /api/mcp/servers/{server_id}/reconnect``  reconnect a server
``GET    /api/mcp/servers/{server_id}/tools``      inspect the discovered tools

SECURITY
--------
Only environment-variable *references* are stored and returned.  The
resolved values never leave the backend: they are injected into the child
process environment (or the HTTP headers) at connect time and are never
echoed in an API response, a log line, a tool schema or the model context.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from backend.api.deps import get_mcp_manager, get_registry
from backend.mcp.manager import McpManager
from backend.mcp.models import McpServerConfig, McpTransport
from backend.tools.registry import ToolRegistry

router = APIRouter(tags=["mcp"])


class McpServerCreateRequest(BaseModel):
    """The body of ``POST /api/mcp/servers``."""

    server_id: str = Field(min_length=1, description="Stable identifier of the server")
    name: str = ""
    transport: McpTransport = McpTransport.STDIO
    command: str = ""
    args: list[str] = Field(default_factory=list)
    url: str = ""
    env_refs: list[str] = Field(default_factory=list)
    headers_env_refs: list[str] = Field(default_factory=list)
    enabled: bool = False
    default_tier: int = 2
    project_ids: list[str] | None = None
    tool_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)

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

    @field_validator("default_tier")
    @classmethod
    def _validate_tier(cls, value: int) -> int:
        tier = int(value)
        if tier < 0 or tier > 3:
            raise ValueError(f"Invalid MCP tier: {value!r} (expected 0-3)")
        return tier

    def to_config(self) -> McpServerConfig:
        """The validated configuration model."""
        return McpServerConfig.from_dict(self.model_dump(mode="json"))


class McpServerUpdateRequest(BaseModel):
    """The body of ``PATCH /api/mcp/servers/{server_id}``."""

    name: str | None = None
    transport: McpTransport | None = None
    command: str | None = None
    args: list[str] | None = None
    url: str | None = None
    env_refs: list[str] | None = None
    headers_env_refs: list[str] | None = None
    enabled: bool | None = None
    default_tier: int | None = None
    project_ids: list[str] | None = None
    tool_overrides: dict[str, dict[str, Any]] | None = None

    @field_validator("default_tier")
    @classmethod
    def _validate_tier(cls, value: int | None) -> int | None:
        if value is None:
            return None
        tier = int(value)
        if tier < 0 or tier > 3:
            raise ValueError(f"Invalid MCP tier: {value!r} (expected 0-3)")
        return tier


@router.get("/api/mcp/servers")
async def list_mcp_servers(
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Every configured MCP server with its live status."""
    servers = await manager.list_servers()
    return {"servers": servers, "count": len(servers)}


@router.post("/api/mcp/servers")
async def create_mcp_server(
    payload: McpServerCreateRequest,
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Add a custom stdio or HTTP MCP server."""
    config = payload.to_config()
    if config.transport is McpTransport.STDIO and not config.command:
        raise HTTPException(
            status_code=400, detail="A stdio server requires a 'command'"
        )
    if config.transport is McpTransport.HTTP and not config.url:
        raise HTTPException(
            status_code=400, detail="An HTTP server requires a 'url'"
        )
    existing = await manager.get_config(config.server_id)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"An MCP server with id '{config.server_id}' already exists",
        )
    await manager.upsert_config(config)
    return manager.describe_server(config)


@router.patch("/api/mcp/servers/{server_id}")
async def update_mcp_server(
    server_id: str,
    payload: McpServerUpdateRequest,
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Update a server configuration, its enabled flag or its tool overrides."""
    config = await manager.get_config(server_id)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server_id}")

    updates = payload.model_dump(mode="json", exclude_none=True)
    if not updates:
        return manager.describe_server(config)

    merged = config.to_dict()
    merged.update(updates)
    merged["server_id"] = config.server_id
    try:
        updated = McpServerConfig.from_dict(merged)
    except Exception as exc:  # noqa: BLE001 - surfaced as a 400
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await manager.upsert_config(updated)
    return manager.describe_server(updated)


@router.delete("/api/mcp/servers/{server_id}")
async def delete_mcp_server(
    server_id: str,
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Disconnect and delete an MCP server."""
    config = await manager.get_config(server_id)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server_id}")
    await manager.delete_config(server_id)
    return {"deleted": True, "server_id": server_id}


@router.post("/api/mcp/servers/{server_id}/connect")
async def connect_mcp_server(
    server_id: str,
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Connect an MCP server and register its tools."""
    config = await manager.get_config(server_id)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server_id}")
    state = await manager.connect_server(server_id)
    return {
        "server_id": server_id,
        "status": state.status.value,
        "last_error": state.last_error,
        "tool_count": len(state.discovered_tools),
        "connected_at": state.connected_at,
    }


@router.post("/api/mcp/servers/{server_id}/disconnect")
async def disconnect_mcp_server(
    server_id: str,
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Disconnect an MCP server and unregister its tools."""
    config = await manager.get_config(server_id)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server_id}")
    state = await manager.disconnect_server(server_id)
    return {
        "server_id": server_id,
        "status": state.status.value,
        "last_error": state.last_error,
    }


@router.post("/api/mcp/servers/{server_id}/reconnect")
async def reconnect_mcp_server(
    server_id: str,
    manager: McpManager = Depends(get_mcp_manager),
) -> dict[str, Any]:
    """Disconnect and connect an MCP server again."""
    config = await manager.get_config(server_id)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server_id}")
    state = await manager.reconnect_server(server_id)
    return {
        "server_id": server_id,
        "status": state.status.value,
        "last_error": state.last_error,
        "tool_count": len(state.discovered_tools),
        "connected_at": state.connected_at,
    }


@router.get("/api/mcp/servers/{server_id}/tools")
async def list_mcp_server_tools(
    server_id: str,
    manager: McpManager = Depends(get_mcp_manager),
    registry: ToolRegistry = Depends(get_registry),
) -> dict[str, Any]:
    """The discovered tools of a server with their schemas and tiers."""
    config = await manager.get_config(server_id)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server_id}")
    tools = await manager.describe_tools(server_id)
    registered = {spec.name for spec in registry.server_tools(server_id)}
    for tool in tools:
        tool["registered"] = tool["namespaced_name"] in registered
    return {"server_id": server_id, "tools": tools, "count": len(tools)}


__all__ = [
    "McpServerCreateRequest",
    "McpServerUpdateRequest",
    "router",
]
