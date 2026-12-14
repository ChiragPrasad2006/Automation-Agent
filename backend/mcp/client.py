"""A thin, safe wrapper around the official ``mcp`` Python SDK.

Responsibilities
----------------
* Spawn a local ``stdio`` MCP server with a **scrubbed environment** — only
  allowlisted Windows base variables plus the explicitly referenced
  ``env_refs`` are ever passed to the child.  The raw ``os.environ`` is
  never inherited.
* Attach the child process to a Windows Job Object (via
  :mod:`backend.execution.win_job`) so no orphan Node/Python process
  survives the backend exit.
* Normalize MCP tool results (text / JSON / image blocks) into bounded,
  JSON-serializable dictionaries using the same truncation pattern as the
  Phase 2 command runner, so a huge webpage snapshot cannot blow up the
  model context.

The SDK's ``ClientSession`` is used as-is; this module only owns the
transport lifecycle and the result shaping.

Task model
----------
The MCP SDK builds its transport on ``anyio`` task groups.  A task group's
cancel scope must be exited by the *same* task that entered it, otherwise
anyio raises ``Attempted to exit a cancel scope that isn't the current
task's current cancel scope``.  The backend's HTTP handlers, the lifespan
startup and the lifespan shutdown all run in *different* tasks, so the
transport cannot simply live in the caller's task.

The client therefore owns a **dedicated runner task** that holds the
transport open for the whole lifetime of the connection.  The public API
(:meth:`McpClient.connect`, :meth:`McpClient.disconnect`,
:meth:`McpClient.list_tools`, :meth:`McpClient.call_tool`) talks to that
runner through a command queue, so every transport enter and exit happens
in exactly one task — the runner's.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import AsyncExitStack
from typing import Any, Mapping

from backend.core.state import utc_now
from backend.execution.command_runner import (
    DEFAULT_MAX_INLINE_BYTES,
    truncate_output,
)
from backend.execution.win_job import (
    IS_WINDOWS,
    WindowsJobObject,
    assign_process_to_job,
    list_child_pids,
)
from backend.mcp.models import (
    McpServerConfig,
    McpServerState,
    McpServerStatus,
    McpToolDescriptor,
)

logger = logging.getLogger(__name__)

#: Environment variables that are safe to forward to a child MCP server.
#: This mirrors the allowlist used by the Phase 2 command runner: the child
#: gets the Windows base variables it needs to find its own runtime, but
#: never a backend secret.
BASE_ENV_ALLOWLIST: tuple[str, ...] = (
    "APPDATA",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "USERNAME",
)

#: The maximum size of a single normalized content block (in bytes).
MAX_BLOCK_BYTES = DEFAULT_MAX_INLINE_BYTES

#: The maximum size of the whole normalized result (in bytes).
MAX_RESULT_BYTES = DEFAULT_MAX_INLINE_BYTES * 2

#: How long a single tool call may take before it is abandoned.
DEFAULT_CALL_TIMEOUT = 60.0


class McpError(RuntimeError):
    """Raised when an MCP server cannot be reached or a call fails."""


def build_scrubbed_env(
    config: McpServerConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the environment for a local ``stdio`` MCP server.

    The raw ``os.environ`` is **never** inherited: only the allowlisted
    base variables and the explicitly referenced ``env_refs`` are passed on.
    A referenced variable that is not set in the environment is skipped
    (the server then starts without it rather than with an empty value).
    """
    source = os.environ if environ is None else environ
    env: dict[str, str] = {}
    for key in BASE_ENV_ALLOWLIST:
        value = source.get(key)
        if value:
            env[key] = value
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    for ref in config.env_refs:
        name = str(ref).strip()
        if not name:
            continue
        value = source.get(name)
        if value:
            env[name] = value
    return env


def _truncate_block(text: str) -> tuple[str, bool]:
    """Bound one text block, keeping head and tail like Phase 2 does."""
    return truncate_output(text, MAX_BLOCK_BYTES)


def _normalize_content_blocks(blocks: Any) -> list[dict[str, Any]]:
    """Turn MCP content blocks into bounded, JSON-serializable dictionaries."""
    normalized: list[dict[str, Any]] = []
    for block in blocks or []:
        kind = getattr(block, "type", "") or "unknown"
        if kind == "text":
            text = str(getattr(block, "text", "") or "")
            bounded, truncated = _truncate_block(text)
            entry: dict[str, Any] = {"type": "text", "text": bounded}
            if truncated:
                entry["truncated"] = True
            normalized.append(entry)
        elif kind == "image":
            data = str(getattr(block, "data", "") or "")
            mime_type = str(getattr(block, "mime_type", "") or "")
            entry = {
                "type": "image",
                "mime_type": mime_type,
                "bytes": len(data),
            }
            # The raw base64 payload is never inlined — it would blow up the
            # context.  Only its size is reported.
            normalized.append(entry)
        elif kind == "audio":
            data = str(getattr(block, "data", "") or "")
            normalized.append(
                {
                    "type": "audio",
                    "mime_type": str(getattr(block, "mime_type", "") or ""),
                    "bytes": len(data),
                }
            )
        elif kind == "resource":
            resource = getattr(block, "resource", None)
            text = str(getattr(resource, "text", "") or "")
            bounded, truncated = _truncate_block(text)
            entry = {
                "type": "resource",
                "uri": str(getattr(resource, "uri", "") or ""),
                "text": bounded,
            }
            if truncated:
                entry["truncated"] = True
            normalized.append(entry)
        else:
            normalized.append({"type": str(kind), "text": _safe_text(block)})
    return normalized


def _safe_text(block: Any) -> str:
    """A best-effort, bounded text rendering of an unknown content block."""
    try:
        raw = json.dumps(block, ensure_ascii=False, default=str)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        raw = str(block)
    bounded, _ = _truncate_block(raw)
    return bounded


def normalize_tool_result(result: Any) -> dict[str, Any]:
    """Normalize a ``CallToolResult`` into a bounded dictionary.

    The result is always JSON-serializable so it can be stored in SQLite
    and appended to the chat history without surprises.
    """
    is_error = bool(getattr(result, "is_error", False))
    blocks = _normalize_content_blocks(getattr(result, "content", None))

    structured = getattr(result, "structured_content", None)
    if structured is not None:
        try:
            structured_text = json.dumps(
                structured, ensure_ascii=False, default=str, sort_keys=True
            )
        except (TypeError, ValueError):  # pragma: no cover - defensive
            structured_text = str(structured)
        bounded, truncated = _truncate_block(structured_text)
        if truncated:
            structured = {"truncated": True, "preview": bounded}
        else:
            try:
                structured = json.loads(structured_text)
            except (TypeError, ValueError):  # pragma: no cover - defensive
                structured = {"preview": bounded}

    payload: dict[str, Any] = {
        "content": blocks,
        "is_error": is_error,
    }
    if structured is not None:
        payload["structured_content"] = structured

    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8", errors="replace")) > MAX_RESULT_BYTES:
        payload["truncated"] = True
        payload["content"] = [
            {
                "type": "text",
                "text": (
                    "[MCP result truncated: the payload exceeded "
                    f"{MAX_RESULT_BYTES} bytes]"
                ),
            }
        ]
        payload.pop("structured_content", None)
    return payload


def _tool_input_schema(tool: Any) -> dict[str, Any]:
    """The JSON schema of a discovered MCP tool.

    MCP 2.x exposes ``Tool.input_schema``; MCP 1.x exposed
    ``Tool.inputSchema``.  Both are accepted so the wrapper keeps working
    across SDK versions.
    """
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    if isinstance(schema, dict):
        return schema
    return {}


class _Command:
    """One command handed to the runner task.

    The command's future carries the result back to the caller — the
    session itself is never touched from outside the runner task.
    """

    __slots__ = ("action", "args", "future")

    def __init__(self, action: str, args: dict[str, Any]) -> None:
        self.action = action
        self.args = args
        self.future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()


class McpClient:
    """Owns the connection to a single MCP server.

    The transport lives in a dedicated runner task so the SDK's task
    groups are always entered and exited by the same task.
    """

    def __init__(
        self,
        config: McpServerConfig,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self.state = McpServerState(status=McpServerStatus.DISCONNECTED)
        self._environ = environ
        self._lock = asyncio.Lock()
        self._runner: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._commands: asyncio.Queue[_Command] = asyncio.Queue()
        self._session: Any = None
        self._job: WindowsJobObject | None = None
        self._read_stream: Any = None
        self._write_stream: Any = None

    # ------------------------------------------------------------------ helpers
    @property
    def connected(self) -> bool:
        return self.state.status is McpServerStatus.CONNECTED

    def _headers(self) -> dict[str, str]:
        """The HTTP headers of an HTTP server, built from env references."""
        source = os.environ if self._environ is None else self._environ
        headers: dict[str, str] = {}
        for ref in self.config.headers_env_refs:
            name = str(ref).strip()
            if not name:
                continue
            value = source.get(name)
            if value:
                headers[name] = value
        return headers

    # ---------------------------------------------------------------- lifecycle
    async def connect(self) -> McpServerState:
        """Connect to the server and discover its tools."""
        async with self._lock:
            if self.connected:
                return self.state
            if self._runner is not None and not self._runner.done():
                # A previous runner is still winding down — wait for it so
                # its task group is closed before a new one is opened.
                await self._await_runner()
            self.state = McpServerState(status=McpServerStatus.CONNECTING)
            self._ready.clear()
            self._runner = asyncio.create_task(
                self._run(), name=f"mcp-{self.config.server_id}"
            )
            try:
                # The runner stays alive for the whole connection, so the
                # caller waits for the *ready* signal instead of the task.
                await asyncio.wait_for(self._ready.wait(), timeout=60)
            except asyncio.TimeoutError:
                self.state = McpServerState(
                    status=McpServerStatus.ERROR,
                    last_error=f"MCP server {self.config.server_id!r} timed out",
                )
                return self.state
            if self.state.status is McpServerStatus.ERROR:
                return self.state
            return self.state

    async def _await_runner(self) -> None:
        """Wait for the runner task to finish (ignoring its outcome)."""
        runner = self._runner
        if runner is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(runner), timeout=30)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            runner.cancel()
        except Exception:  # noqa: BLE001 - the error is already recorded
            pass

    async def _run(self) -> None:
        """The runner task: it owns the transport for its whole lifetime."""
        try:
            async with AsyncExitStack() as stack:
                await self._open(stack)
                session = await stack.enter_async_context(
                    self._make_session(self._read_stream, self._write_stream)
                )
                await session.initialize()
                self._session = session
                self.state = McpServerState(
                    status=McpServerStatus.CONNECTED,
                    last_error="",
                    connected_at=utc_now(),
                )
                # The tools are discovered by the runner so the session is
                # only ever touched from this one task.
                self.state.discovered_tools = await self._list_tools(session)
                self._ready.set()
                await self._serve()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced as an error state
            self.state = McpServerState(
                status=McpServerStatus.ERROR,
                last_error=str(exc),
            )
            logger.warning("MCP server %s failed: %s", self.config.server_id, exc)
        finally:
            # The caller must never wait forever for the ready signal.
            self._ready.set()
            self._session = None
            self._close_job()

    async def _serve(self) -> None:
        """Handle the commands the public API sends to the runner."""
        while True:
            command = await self._commands.get()
            try:
                if command.action == "call_tool":
                    result = await self._call_tool(
                        self._session,
                        command.args["name"],
                        command.args["arguments"],
                    )
                    command.future.set_result(result)
                elif command.action == "list_tools":
                    command.future.set_result(await self._list_tools(self._session))
                elif command.action == "shutdown":
                    command.future.set_result(None)
                    return
                else:  # pragma: no cover - defensive
                    command.future.set_exception(
                        McpError(f"Unknown MCP command: {command.action}")
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reported to the caller
                if not command.future.done():
                    command.future.set_exception(exc)

    def _make_session(self, read_stream: Any, write_stream: Any) -> Any:
        """Build the SDK's ``ClientSession`` for the given streams."""
        from mcp import ClientSession

        return ClientSession(read_stream, write_stream)

    async def _open(self, stack: AsyncExitStack) -> None:
        """Open the transport (stdio or HTTP) inside the runner's stack."""
        if self.config.transport.value == "http":
            await self._open_http(stack)
        else:
            await self._open_stdio(stack)

    async def _open_stdio(self, stack: AsyncExitStack) -> None:
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        if not self.config.command:
            raise McpError(
                f"MCP server {self.config.server_id!r} has no command to run"
            )

        env = build_scrubbed_env(self.config, environ=self._environ)
        params = StdioServerParameters(
            command=self.config.command,
            args=list(self.config.args),
            env=env,
        )

        if IS_WINDOWS:
            # The SDK already attaches the child to its own Job Object on
            # Windows.  We additionally keep a Job Object of our own so the
            # tree is terminated even when the SDK transport is torn down
            # abruptly (backend crash, task cancellation).
            job = WindowsJobObject()
            self._job = job

        read_stream, write_stream = await stack.enter_async_context(
            stdio_client(params)
        )
        self._read_stream = read_stream
        self._write_stream = write_stream

        if IS_WINDOWS and self._job is not None:
            self._attach_children_to_job()

    def _attach_children_to_job(self) -> None:
        """Attach the spawned MCP server (and its children) to our Job Object.

        The SDK spawns the child itself, so the PID is discovered with the
        ToolHelp snapshot API.  Failure is not fatal: the SDK keeps its own
        Job Object as a second line of defence.
        """
        job = self._job
        if job is None:
            return
        try:
            for pid in list_child_pids(os.getpid()):
                assign_process_to_job(job, pid)
        except Exception as exc:  # noqa: BLE001 - the job object is best effort
            logger.debug("MCP job-object attach skipped: %s", exc)

    async def _open_http(self, stack: AsyncExitStack) -> None:
        from mcp.client.streamable_http import streamable_http_client

        if not self.config.url:
            raise McpError(
                f"MCP server {self.config.server_id!r} has no URL to connect to"
            )
        headers = self._headers()
        http_client = None
        if headers:
            http_client = await stack.enter_async_context(
                _http_module().AsyncClient(headers=headers, timeout=30.0)
            )
        streams = await stack.enter_async_context(
            streamable_http_client(self.config.url, http_client=http_client)
        )
        self._read_stream, self._write_stream = streams[0], streams[1]

    def _close_job(self) -> None:
        """Close our Job Object — the kernel kills the remaining processes."""
        job, self._job = self._job, None
        if job is not None:
            try:
                job.close()
            except Exception as exc:  # noqa: BLE001 - teardown must not raise
                logger.debug("MCP job object close failed: %s", exc)

    async def disconnect(self) -> McpServerState:
        """Disconnect from the server and release every resource."""
        async with self._lock:
            await self._shutdown_runner()
            self.state = McpServerState(status=McpServerStatus.DISCONNECTED)
            return self.state

    async def _shutdown_runner(self) -> None:
        """Ask the runner to close the transport and wait for it."""
        runner = self._runner
        if runner is None:
            self._close_job()
            return
        if runner.done():
            self._runner = None
            self._close_job()
            return
        try:
            command = _Command("shutdown", {})
            await self._commands.put(command)
            await asyncio.wait_for(command.future, timeout=30)
        except Exception:  # noqa: BLE001 - the runner is cancelled below
            pass
        try:
            await asyncio.wait_for(asyncio.shield(runner), timeout=30)
        except asyncio.TimeoutError:
            runner.cancel()
            try:
                await runner
            except BaseException:  # noqa: BLE001 - the teardown is best effort
                pass
        except asyncio.CancelledError:
            runner.cancel()
        except Exception:  # noqa: BLE001 - the error is already recorded
            pass
        self._runner = None
        self._close_job()

    # -------------------------------------------------------------------- tools
    async def _list_tools(self, session: Any) -> list[McpToolDescriptor]:
        """Discover the tools of the connected server."""
        result = await session.list_tools()
        descriptors: list[McpToolDescriptor] = []
        for tool in getattr(result, "tools", []) or []:
            mcp_tool_name = str(getattr(tool, "name", "") or "")
            if not mcp_tool_name:
                continue
            descriptors.append(
                McpToolDescriptor(
                    server_id=self.config.server_id,
                    mcp_tool_name=mcp_tool_name,
                    namespaced_name=namespaced_tool_name(
                        self.config.server_id, mcp_tool_name
                    ),
                    description=str(getattr(tool, "description", "") or ""),
                    input_schema=_tool_input_schema(tool),
                    enabled=self.config.is_tool_enabled(mcp_tool_name),
                    tier=self.config.resolve_tier(mcp_tool_name),
                )
            )
        descriptors.sort(key=lambda item: item.mcp_tool_name)
        return descriptors

    async def _call_tool(
        self,
        session: Any,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Call one tool and return the normalized result."""
        result = await session.call_tool(name, arguments or {})
        return normalize_tool_result(result)

    async def list_tools(self) -> list[McpToolDescriptor]:
        """Discover the tools of the connected server."""
        if not self.connected:
            raise McpError(f"MCP server {self.config.server_id!r} is not connected")
        command = _Command("list_tools", {})
        await self._commands.put(command)
        return await command.future

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout: float = DEFAULT_CALL_TIMEOUT,
    ) -> dict[str, Any]:
        """Call one tool of the server and return the normalized result."""
        if not self.connected:
            raise McpError(f"MCP server {self.config.server_id!r} is not connected")
        command = _Command(
            "call_tool", {"name": name, "arguments": dict(arguments or {})}
        )
        await self._commands.put(command)
        try:
            return await asyncio.wait_for(command.future, timeout=timeout)
        except asyncio.TimeoutError as exc:
            if not command.future.done():
                command.future.cancel()
            raise McpError(
                f"MCP tool {name!r} timed out after {timeout:g}s"
            ) from exc


def namespaced_tool_name(server_id: str, mcp_tool_name: str) -> str:
    """The unified name of an MCP tool: ``mcp.<server_id>.<tool>``."""
    return f"mcp.{server_id}.{mcp_tool_name}"


def split_namespaced_tool_name(
    namespaced_name: str,
) -> tuple[str, str] | None:
    """Split ``mcp.<server_id>.<tool>`` into its two parts."""
    raw = str(namespaced_name or "")
    if not raw.startswith("mcp."):
        return None
    remainder = raw[len("mcp.") :]
    server_id, separator, tool_name = remainder.partition(".")
    if not separator or not server_id or not tool_name:
        return None
    return server_id, tool_name


def _http_module() -> Any:
    """The HTTP client module the installed MCP SDK speaks.

    MCP 2.x speaks ``httpx2``; MCP 1.x spoke ``httpx``.
    """
    try:
        import httpx2

        return httpx2
    except ImportError:  # pragma: no cover - MCP 1.x fallback
        import httpx

        return httpx


__all__ = [
    "BASE_ENV_ALLOWLIST",
    "DEFAULT_CALL_TIMEOUT",
    "MAX_BLOCK_BYTES",
    "MAX_RESULT_BYTES",
    "McpClient",
    "McpError",
    "build_scrubbed_env",
    "namespaced_tool_name",
    "normalize_tool_result",
    "split_namespaced_tool_name",
]
