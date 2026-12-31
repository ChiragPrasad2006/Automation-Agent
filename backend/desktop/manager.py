"""Supervisor for the isolated desktop_controller child process.

Uses the single shared :class:`~backend.execution.win_job.WindowsJobObject`
implementation so an unexpected exit or backend shutdown never leaves an
orphan desktop controller process behind.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import secrets
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from backend.core.events import EventBus, EventType, make_event
from backend.desktop.client import DesktopClient, DesktopClientError
from backend.execution.win_job import (
    IS_WINDOWS,
    STILL_ACTIVE,
    WindowsJobObject,
    default_child_env,
    kernel32,
    resume,
    spawn_suspended,
    terminate_process,
)
from backend.tools.packs import (
    PACK_DESKTOP,
    register_desktop_pack,
    set_dynamic_pack_available,
)

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class DesktopControllerStatus:
    """Snapshot of the supervised desktop controller process."""

    status: str = "stopped"  # stopped | starting | running | killed | error
    running: bool = False
    killed: bool = False
    pid: int | None = None
    port: int = 8082
    dry_run: bool = False
    hotkey_active: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _ChildProcess:
    pid: int
    port: int
    token: str
    job: WindowsJobObject | None = None
    process_handle: int | None = None
    posix_proc: asyncio.subprocess.Process | None = None


class DesktopControllerManager:
    """Starts, supervises, health-checks and stops ``desktop_controller``."""

    def __init__(
        self,
        *,
        event_bus: EventBus | None = None,
        port: int = 8082,
        dry_run: bool | None = None,
        log_dir: str | Path = "data/logs",
        artifact_dir: str | Path = "data/artifacts",
        health_timeout: float = 15.0,
        poll_interval: float = 0.15,
        python_executable: str | None = None,
    ) -> None:
        self.event_bus = event_bus
        self.port = int(port)
        self._dry_run = dry_run
        self.log_dir = Path(log_dir)
        self.artifact_dir = Path(artifact_dir)
        self.health_timeout = float(health_timeout)
        self.poll_interval = float(poll_interval)
        self.python_executable = python_executable or sys.executable

        self._lock = asyncio.Lock()
        self._child: _ChildProcess | None = None
        self._client: DesktopClient | None = None
        self._status = DesktopControllerStatus(
            status="stopped",
            running=False,
            killed=False,
            port=self.port,
            dry_run=self.effective_dry_run,
        )
        self._active_run_ids: set[str] = set()
        self._orchestrator: Any = None

    @property
    def effective_dry_run(self) -> bool:
        if self._dry_run is not None:
            return bool(self._dry_run)
        return os.environ.get("DESKTOP_DRY_RUN", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

    def attach_orchestrator(self, orchestrator: Any) -> None:
        """Bind the orchestrator so emergency-stop can cancel active desktop runs."""
        self._orchestrator = orchestrator

    def track_run(self, run_id: str) -> None:
        if run_id:
            self._active_run_ids.add(run_id)

    def untrack_run(self, run_id: str) -> None:
        self._active_run_ids.discard(run_id)

    @property
    def status(self) -> DesktopControllerStatus:
        """Synchronous status snapshot (checks child liveness)."""
        if self._child is not None and not self._is_alive(self._child):
            self._status = DesktopControllerStatus(
                status="stopped",
                running=False,
                killed=False,
                pid=None,
                port=self.port,
                dry_run=self.effective_dry_run,
            )
        return self._status

    @property
    def client(self) -> DesktopClient | None:
        if self._child is None or not self._is_alive(self._child):
            return None
        return self._client

    @staticmethod
    def _is_alive(child: _ChildProcess) -> bool:
        if IS_WINDOWS and child.process_handle:
            code = ctypes.c_ulong()
            if kernel32().GetExitCodeProcess(child.process_handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
        if child.posix_proc is not None:
            return child.posix_proc.returncode is None
        return child.pid > 0

    async def _emit_status(self) -> None:
        if self.event_bus is None:
            return
        payload = self._status.to_dict()
        for session_id in self.event_bus.session_ids():
            await self.event_bus.publish(
                session_id,
                make_event(EventType.DESKTOP_STATUS, "", **payload),
            )

    def _build_child_env(self, token: str, port: int) -> dict[str, str]:
        extra = {
            "DESKTOP_IPC_TOKEN": token,
            "DESKTOP_CONTROLLER_PORT": str(port),
            "DESKTOP_ARTIFACT_DIR": str(self.artifact_dir),
            "DESKTOP_DRY_RUN": "1" if self.effective_dry_run else "0",
        }
        return default_child_env(extra)

    def _spawn_windows(
        self,
        command: list[str],
        env: dict[str, str],
        log_path: Path,
    ) -> tuple[int, WindowsJobObject, int]:
        job = WindowsJobObject()
        spawned = None
        try:
            spawned = spawn_suspended(
                command,
                cwd=REPO_ROOT,
                env=env,
                stdout_path=log_path,
                stderr_path=log_path,
            )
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
        return spawned.pid, job, spawned.process_handle

    async def start(self) -> DesktopControllerStatus:
        """Start the isolated desktop_controller child process and poll /health."""
        async with self._lock:
            if self._child is not None and self._is_alive(self._child):
                return await self.get_status()

            if self._child is not None:
                await self._terminate_child()
            dry = self.effective_dry_run
            token = secrets.token_urlsafe(32)
            self._status = DesktopControllerStatus(
                status="starting",
                running=False,
                killed=False,
                pid=None,
                port=self.port,
                dry_run=dry,
            )
            await self._emit_status()

            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / "desktop-controller.log"
            env = self._build_child_env(token, self.port)
            command = [self.python_executable, "-m", "desktop_controller.server"]

            try:
                if IS_WINDOWS:
                    # Transfer ownership without an intervening cancellation point.
                    pid, job, process_handle = self._spawn_windows(command, env, log_path)
                    child = _ChildProcess(
                        pid=pid,
                        port=self.port,
                        token=token,
                        job=job,
                        process_handle=process_handle,
                    )
                else:  # pragma: no cover - non-Windows fallback
                    with log_path.open("ab") as log_file:
                        proc = await asyncio.create_subprocess_exec(
                            *command,
                            cwd=str(REPO_ROOT),
                            env=env,
                            stdout=log_file,
                            stderr=asyncio.subprocess.STDOUT,
                        )
                    child = _ChildProcess(
                        pid=proc.pid,
                        port=self.port,
                        token=token,
                        posix_proc=proc,
                    )
            except Exception as exc:
                self._status = DesktopControllerStatus(
                    status="error",
                    running=False,
                    killed=False,
                    port=self.port,
                    dry_run=dry,
                    error=str(exc),
                )
                await self._emit_status()
                raise

            self._child = child
            self._client = DesktopClient(
                f"http://127.0.0.1:{self.port}",
                token,
            )

            try:
                healthy = await self._wait_for_health()
                if healthy:
                    live = await self._client.status()
            except BaseException:
                await self._terminate_child()
                raise
            if not healthy:
                await self._terminate_child()
                self._status = DesktopControllerStatus(
                    status="error",
                    running=False,
                    killed=False,
                    port=self.port,
                    dry_run=dry,
                    error=(
                        f"desktop_controller did not pass /health within "
                        f"{self.health_timeout:.1f}s"
                    ),
                )
                await self._emit_status()
                return self._status

            register_desktop_pack(available=True)
            self._status = DesktopControllerStatus(
                status="killed" if live.get("killed") else "running",
                running=True,
                killed=bool(live.get("killed")),
                pid=child.pid,
                port=self.port,
                dry_run=bool(live.get("dry_run", dry)),
                hotkey_active=bool(live.get("hotkey_active")),
            )
            await self._emit_status()
            return self._status

    async def _wait_for_health(self) -> bool:
        if self._client is None or self._child is None:
            return False
        deadline = time.monotonic() + self.health_timeout
        while time.monotonic() < deadline:
            if not self._is_alive(self._child):
                return False
            try:
                body = await self._client.health()
                if body.get("status") == "ok":
                    return True
            except DesktopClientError:
                pass
            await asyncio.sleep(self.poll_interval)
        return False

    async def _terminate_child(self) -> None:
        child = self._child
        self._child = None
        self._client = None
        if child is None:
            return
        if child.job is not None:
            child.job.terminate()
            child.job.close()
        elif child.process_handle and IS_WINDOWS:
            kernel32().TerminateProcess(child.process_handle, 1)
        if child.process_handle and IS_WINDOWS:
            kernel32().CloseHandle(child.process_handle)
            child.process_handle = None
        if child.posix_proc is not None and child.posix_proc.returncode is None:
            child.posix_proc.terminate()
            try:
                await asyncio.wait_for(child.posix_proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                child.posix_proc.kill()

    async def stop(self) -> DesktopControllerStatus:
        """Cleanly terminate the desktop controller child process."""
        async with self._lock:
            set_dynamic_pack_available(PACK_DESKTOP, False)
            await self._terminate_child()
            self._status = DesktopControllerStatus(
                status="stopped",
                running=False,
                killed=False,
                pid=None,
                port=self.port,
                dry_run=self.effective_dry_run,
            )
            await self._emit_status()
            return self._status

    async def get_status(self) -> DesktopControllerStatus:
        """Fetch live status from the controller if running."""
        child = self._child
        client = self._client
        if child is None or client is None or not self._is_alive(child):
            if self._status.status not in {"stopped", "error"}:
                set_dynamic_pack_available(PACK_DESKTOP, False)
                self._status = DesktopControllerStatus(
                    status="stopped",
                    running=False,
                    killed=False,
                    pid=None,
                    port=self.port,
                    dry_run=self.effective_dry_run,
                )
            return self._status
        try:
            live = await client.status()
            was_killed = self._status.killed
            is_killed = bool(live.get("killed"))
            self._status = DesktopControllerStatus(
                status="killed" if is_killed else "running",
                running=True,
                killed=is_killed,
                pid=child.pid,
                port=self.port,
                dry_run=bool(live.get("dry_run", self.effective_dry_run)),
                hotkey_active=bool(live.get("hotkey_active")),
            )
            if is_killed and not was_killed:
                await self._emit_status()
        except DesktopClientError as exc:
            self._status = DesktopControllerStatus(
                status="error",
                running=False,
                killed=False,
                pid=child.pid,
                port=self.port,
                dry_run=self.effective_dry_run,
                error=str(exc),
            )
        return self._status

    async def emergency_stop(self) -> DesktopControllerStatus:
        """Trip the kill switch immediately and cancel any active desktop run."""
        client = self.client
        if client is not None:
            try:
                await client.emergency_stop()
            except DesktopClientError as exc:
                logger.warning("Failed to send /emergency-stop to controller: %s", exc)

        if self._orchestrator is not None:
            for run_id in list(self._active_run_ids):
                try:
                    await self._orchestrator.cancel(run_id)
                except Exception:  # noqa: BLE001 - best effort run cancellation
                    pass
                self._active_run_ids.discard(run_id)

        running_now = self._child is not None and self._is_alive(self._child)
        self._status = DesktopControllerStatus(
            status="killed",
            running=running_now,
            killed=True,
            pid=self._child.pid if running_now and self._child else None,
            port=self.port,
            dry_run=self.effective_dry_run,
            hotkey_active=self._status.hotkey_active,
        )
        await self._emit_status()
        return self._status

    async def reset_kill_switch(self) -> DesktopControllerStatus:
        """Explicitly clear the kill switch so desktop actions may resume."""
        client = self.client
        if client is None:
            raise DesktopClientError("Desktop controller is not running")
        live = await client.reset_kill_switch()
        self._status = DesktopControllerStatus(
            status="running",
            running=True,
            killed=bool(live.get("killed", False)),
            pid=self._child.pid if self._child else None,
            port=self.port,
            dry_run=bool(live.get("dry_run", self.effective_dry_run)),
            hotkey_active=bool(live.get("hotkey_active")),
        )
        await self._emit_status()
        return self._status
