"""Supervised llama-server.exe lifecycle for Windows 11.

The child process is created suspended and attached to a Windows Job Object
with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` so that a crash, a model swap or a
backend shutdown can never leave an orphaned ``llama-server.exe`` behind.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from backend.config import ModelProfile
from backend.execution.win_job import (
    IS_WINDOWS,
    WindowsJobObject,
    kernel32,
    resume,
    spawn_suspended,
    terminate_process,
)

logger = logging.getLogger(__name__)

# Re-exported for backwards compatibility (scripts/verify_job_object.py).
JobObject = WindowsJobObject

STILL_ACTIVE = 259

@dataclass
class LlamaServerStatus:
    """Snapshot of the supervised local runtime."""

    running: bool = False
    profile_id: str = ""
    pid: int | None = None
    base_url: str = ""
    health: str = "stopped"
    error: str | None = None
    started_at: float | None = None
    log_path: str | None = None


@dataclass
class _RunningServer:
    profile: ModelProfile
    pid: int
    job: JobObject | None = None
    process_handle: int | None = None
    log_path: Path | None = None
    started_at: float = field(default_factory=time.time)


class LlamaServerManager:
    """Launch, health-check, stop and swap local llama-server instances."""

    def __init__(
        self,
        log_dir: str | Path = "logs",
        health_timeout: float = 180.0,
        poll_interval: float = 1.0,
    ) -> None:
        self.log_dir = Path(log_dir)
        self.health_timeout = health_timeout
        self.poll_interval = poll_interval
        self._current: _RunningServer | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ helpers
    @property
    def status(self) -> LlamaServerStatus:
        if not self._current:
            return LlamaServerStatus()
        running = self._current.pid > 0 and self._is_alive(self._current)
        return LlamaServerStatus(
            running=running,
            profile_id=self._current.profile.id,
            pid=self._current.pid,
            base_url=self._current.profile.openai_base_url or f"http://{self._current.profile.host}:{self._current.profile.port}",
            health="running" if running else "stopped",
            started_at=self._current.started_at,
            log_path=str(self._current.log_path) if self._current.log_path else None,
        )

    @staticmethod
    def _is_alive(server: _RunningServer) -> bool:
        if server.process_handle and IS_WINDOWS:  # pragma: no cover - Windows path
            code = ctypes.c_ulong()
            if kernel32().GetExitCodeProcess(server.process_handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
        return True

    def build_command(self, profile: ModelProfile) -> list[str]:
        """Full argv for llama-server.exe for the given profile."""
        if not profile.server_path:
            raise ValueError(f"No llama-server.exe configured for profile '{profile.id}'")
        if not profile.model_path:
            raise ValueError(f"No GGUF model path configured for profile '{profile.id}'")
        binary = Path(profile.server_path)
        if not binary.exists():
            raise FileNotFoundError(f"llama-server.exe not found: {binary}")
        model = Path(profile.model_path)
        if not model.exists():
            raise FileNotFoundError(f"GGUF model not found: {model}")

        args = list(profile.args)
        # Keep --host / --port synchronized with env-resolved profile.host / profile.port.
        for flag, value in (("--host", profile.host), ("--port", str(profile.port))):
            if flag in args:
                idx = args.index(flag)
                if idx + 1 < len(args):
                    args[idx + 1] = value
                else:
                    args.append(value)
            else:
                args.extend([flag, value])
        return [str(binary), "-m", str(model), *args]

    # -------------------------------------------------------------------- start
    async def start(self, profile: ModelProfile) -> LlamaServerStatus:
        """Start llama-server for the profile (serialized to prevent overlapping swaps)."""
        async with self._lock:
            await self._stop_unlocked()
            command = self.build_command(profile)
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / f"llama-server-{profile.id}.log"

            if IS_WINDOWS:
                pid, job, process_handle = await asyncio.to_thread(
                    self._spawn_windows, command, log_path
                )
                server = _RunningServer(
                    profile=profile, pid=pid, job=job, process_handle=process_handle,
                    log_path=log_path,
                )
            else:  # pragma: no cover - non-Windows fallback
                with log_path.open("ab") as log_file:
                    process = await asyncio.create_subprocess_exec(
                        *command, stdout=log_file, stderr=asyncio.subprocess.STDOUT
                    )
                pid = process.pid
                server = _RunningServer(profile=profile, pid=pid, log_path=log_path)

            self._current = server
            healthy = await self.wait_for_health(profile, timeout=self.health_timeout)
            if not healthy:
                tail = ""
                if log_path.exists():
                    try:
                        tail = log_path.read_text(encoding="utf-8", errors="replace")[-400:].strip()
                    except OSError:
                        tail = ""
                error = f"llama-server did not become healthy within {self.health_timeout:.0f}s"
                if tail:
                    error = f"{error}: {tail}"
                await self._stop_unlocked()
                return LlamaServerStatus(
                    profile_id=profile.id, pid=pid, health="failed", error=error,
                    log_path=str(log_path),
                )
            return self.status

    def _spawn_windows(
        self, command: list[str], log_path: Path
    ) -> tuple[int, WindowsJobObject, int]:
        """Create the process suspended, attach the job object, then resume it."""
        job = WindowsJobObject()
        spawned = None
        try:
            spawned = spawn_suspended(command, stdout_path=log_path, stderr_path=log_path)
            job.assign(spawned.process_handle)
            resume(spawned)
        except Exception:
            if spawned is not None:
                terminate_process(spawned)
                spawned.close_thread()
                spawned.close_process()
            job.close()
            raise

        spawned.close_thread()
        # Keep the process handle open so GetExitCodeProcess can report liveness.
        return spawned.pid, job, spawned.process_handle

    # --------------------------------------------------------------------- stop
    async def _stop_unlocked(self) -> None:
        server = self._current
        self._current = None
        if not server:
            return
        if server.job is not None:  # pragma: no cover - Windows path
            server.job.terminate()
            server.job.close()
        elif server.process_handle and IS_WINDOWS:  # pragma: no cover
            kernel32().TerminateProcess(server.process_handle, 1)
        if server.process_handle and IS_WINDOWS:  # pragma: no cover
            kernel32().CloseHandle(server.process_handle)
            server.process_handle = None

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_unlocked()

    async def swap(self, profile: ModelProfile) -> LlamaServerStatus:
        """Stop the running server (if any) and start the requested profile."""
        return await self.start(profile)

    # ------------------------------------------------------------------- health
    async def wait_for_health(self, profile: ModelProfile, timeout: float | None = None) -> bool:
        limit = timeout if timeout is not None else self.health_timeout
        deadline = time.monotonic() + limit
        url = profile.health_url
        async with httpx.AsyncClient(timeout=5.0) as client:
            while time.monotonic() < deadline:
                if self._current and not self._is_alive(self._current):
                    return False
                try:
                    response = await client.get(url)
                    if response.status_code == 200:
                        return True
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(self.poll_interval)
        return False

    async def health(self, profile: ModelProfile | None = None) -> dict[str, Any]:
        target = profile or (self._current.profile if self._current else None)
        if not target:
            return {"status": "stopped", "running": False}
        url = target.health_url
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(url)
            if response.status_code == 200:
                return {
                    "status": "healthy",
                    "running": True,
                    "profile_id": target.id,
                    "url": url,
                    "detail": response.json() if response.content else {},
                }
            return {
                "status": "unhealthy",
                "running": False,
                "profile_id": target.id,
                "url": url,
                "http_status": response.status_code,
            }
        except httpx.HTTPError as exc:
            return {
                "status": "offline",
                "running": False,
                "profile_id": target.id,
                "url": url,
                "error": str(exc),
            }
