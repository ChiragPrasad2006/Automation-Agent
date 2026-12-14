"""The Phase 4 MCP subsystem.

The three modules are deliberately independent so each of them can be
tested on its own:

* :mod:`backend.mcp.models` — the JSON-serializable configuration models
  and the JSON-Schema to Pydantic model builder,
* :mod:`backend.mcp.client` — the thin, safe wrapper around the official
  ``mcp`` Python SDK (scrubbed environment, Windows Job Object, bounded
  result normalisation),
* :mod:`backend.mcp.manager` — the lifecycle manager that registers the
  discovered tools in the unified :class:`~backend.tools.registry.ToolRegistry`.
"""

from __future__ import annotations

from backend.mcp.client import (
    McpClient,
    McpError,
    namespaced_tool_name,
    normalize_tool_result,
    split_namespaced_tool_name,
)
from backend.mcp.manager import (
    McpManager,
    load_config_file,
    mask_env_refs,
)
from backend.mcp.models import (
    DEFAULT_SERVER_TIER,
    McpServerConfig,
    McpServerState,
    McpServerStatus,
    McpToolDescriptor,
    McpToolOverride,
    McpTransport,
    build_args_model,
    untrusted_envelope,
)

__all__ = [
    "DEFAULT_SERVER_TIER",
    "McpClient",
    "McpError",
    "McpManager",
    "McpServerConfig",
    "McpServerState",
    "McpServerStatus",
    "McpToolDescriptor",
    "McpToolOverride",
    "McpTransport",
    "build_args_model",
    "load_config_file",
    "mask_env_refs",
    "namespaced_tool_name",
    "normalize_tool_result",
    "split_namespaced_tool_name",
    "untrusted_envelope",
]
