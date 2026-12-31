"""Safe child-process execution for the Phase 2 coding agent.

Every command runs inside a dedicated Windows Job Object so that the whole
process tree (child + grandchildren) dies on timeout, cancellation or normal
completion.  The child environment is rebuilt from an allowlist instead of
inheriting ``os.environ`` so backend secrets never leak into a subprocess.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import tempfile
import threading
from contextvars import ContextVar
from functools import wraps
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from backend.execution.win_job import (
    IS_WINDOWS,
    WindowsJobObject,
    default_child_env,
    resume,
    spawn_suspended,
    terminate_process,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_INLINE_BYTES = 12 * 1024
DEFAULT_ARTIFACT_DIR = Path("data") / "artifacts"

# Environment variables that are forwarded to child processes.
ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "TEMP",
    "TMP",
    "PATHEXT",
    "USERNAME",
    "USERPROFILE",
    "GIT_CEILING_DIRECTORIES",
)

# Any override whose name looks secret is dropped unless explicitly allowed.
SECRET_NAME_PATTERN = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API|AUTH|SESSION|COOKIE)",
    re.IGNORECASE,
)


class CommandError(RuntimeError):
    """Raised when a command could not be started at all."""


@dataclass
class CommandResult:
    """The outcome of one command execution."""

    command: list[str]
    cwd: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    truncated: bool = False
    log_id: str = ""
    log_path: str = ""
    env_keys: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "cwd": self.cwd,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "truncated": self.truncated,
            "log_id": self.log_id,
            "log_path": self.log_path,
            "ok": self.ok,
        }


def build_child_env(
    overrides: Mapping[str, str] | None = None,
    *,
    allow_secrets: bool = False,
) -> dict[str, str]:
    """Build a minimal environment for a child process.

    The raw ``os.environ`` is never inherited: only allowlisted variables
    plus non-secret project overrides are forwarded.
    """
    env = default_child_env()
    for key in ENV_ALLOWLIST:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    env["PYTHONIOENCODING"] = "utf-8"

    for key, value in (overrides or {}).items():
        name = str(key)
        if not allow_secrets and SECRET_NAME_PATTERN.search(name):
            logger.warning("Refusing to forward secret-looking env var %s", name)
            continue
        env[name] = str(value)
    return env


def truncate_output(
    text: str,
    max_bytes: int = DEFAULT_MAX_INLINE_BYTES,
) -> tuple[str, bool]:
    """Keep the head and tail of ``text`` within ``max_bytes``.

    Returns the possibly truncated text and whether anything was dropped.
    """
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False

    lines = text.splitlines(keepends=True)
    head_budget = int(max_bytes * 0.6)
    tail_budget = max_bytes - head_budget

    head: list[str] = []
    used = 0
    for line in lines:
        size = len(line.encode("utf-8", errors="replace"))
        if used + size > head_budget:
            break
        head.append(line)
        used += size

    tail: list[str] = []
    used_tail = 0
    for line in reversed(lines):
        size = len(line.encode("utf-8", errors="replace"))
        if used_tail + size > tail_budget:
            break
        tail.insert(0, line)
        used_tail += size

    dropped = len(lines) - len(head) - len(tail)
    notice = (
        f"\n... [output truncated: {dropped} of {len(lines)} lines omitted, "
        f"{len(encoded)} bytes total] ...\n"
    )
    return "".join(head) + notice + "".join(tail), True


_cancel_event: ContextVar[threading.Event | None] = ContextVar("command_cancel", default=None)


def cancellable_command(handler):
    """Offload a synchronous command handler and signal its Job Object on cancellation."""
    @wraps(handler)
    async def invoke(*args, **kwargs):
        stop = threading.Event()
        token = _cancel_event.set(stop)
        try:
            task = asyncio.create_task(asyncio.to_thread(handler, *args, **kwargs))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                stop.set()
                await asyncio.gather(task, return_exceptions=True)
                raise
        finally:
            _cancel_event.reset(token)

    return invoke


class CommandRunner:
    """Runs commands in the project working directory with hard safety limits."""

    def __init__(
        self,
        artifact_dir: Path | str = DEFAULT_ARTIFACT_DIR,
        *,
        default_timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_inline_bytes: int = DEFAULT_MAX_INLINE_BYTES,
    ) -> None:
        self.artifact_dir = Path(artifact_dir)
        self.default_timeout = default_timeout
        self.max_inline_bytes = max_inline_bytes

    # ------------------------------------------------------------------ helpers
    def _log_path(self, log_id: str) -> Path:
        return self.artifact_dir / f"{log_id}.log"

    @staticmethod
    def _split_command(command: Sequence[str] | str) -> list[str]:
        if isinstance(command, str):
            import shlex

            return shlex.split(command, posix=False)
        return [str(part) for part in command]

    # ---------------------------------------------------------------- execution
    def run(
        self,
        command: Sequence[str] | str,
        *,
        cwd: Path | str,
        timeout: float | None = None,
        env_overrides: Mapping[str, str] | None = None,
        stdin_text: str = "",
        allow_secrets: bool = False,
    ) -> CommandResult:
        """Run a command synchronously and return its (possibly truncated) output."""
        argv = self._split_command(command)
        if not argv:
            raise CommandError("Empty command")
        limit = self.default_timeout if timeout is None else float(timeout)
        workdir = Path(cwd).resolve()
        if not workdir.exists():
            raise CommandError(f"Working directory does not exist: {workdir}")

        env = build_child_env(env_overrides, allow_secrets=allow_secrets)
        log_id = f"cmd_{uuid.uuid4().hex[:12]}"
        log_path = self._log_path(log_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)

        started = time.monotonic()
        if IS_WINDOWS:
            stdout, stderr, exit_code, timed_out = self._run_windows(
                argv, workdir, env, log_path, limit, stdin_text
            )
        else:  # pragma: no cover - non-Windows fallback
            stdout, stderr, exit_code, timed_out = self._run_posix(
                argv, workdir, env, limit, stdin_text
            )
        duration_ms = int((time.monotonic() - started) * 1000)

        raw = (
            f"$ {' '.join(argv)}\n"
            f"# cwd: {workdir}\n"
            f"# exit_code: {exit_code} timed_out: {timed_out}\n"
            f"--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}\n"
        )
        log_path.write_text(raw, encoding="utf-8", errors="replace")

        inline_out, out_trunc = truncate_output(stdout, self.max_inline_bytes)
        inline_err, err_trunc = truncate_output(stderr, self.max_inline_bytes // 2)

        return CommandResult(
            command=argv,
            cwd=str(workdir),
            exit_code=exit_code,
            stdout=inline_out,
            stderr=inline_err,
            duration_ms=duration_ms,
            timed_out=timed_out,
            truncated=out_trunc or err_trunc,
            log_id=log_id,
            log_path=str(log_path),
            env_keys=sorted(env),
        )

    async def run_async(
        self,
        command: Sequence[str] | str,
        *,
        cwd: Path | str,
        timeout: float | None = None,
        env_overrides: Mapping[str, str] | None = None,
        stdin_text: str = "",
        allow_secrets: bool = False,
    ) -> CommandResult:
        """Async wrapper — the blocking work runs in a worker thread."""
        return await cancellable_command(self.run)(
            command,
            cwd=cwd,
            timeout=timeout,
            env_overrides=env_overrides,
            stdin_text=stdin_text,
            allow_secrets=allow_secrets,
        )

    # -------------------------------------------------------------- win backend
    def _run_windows(
        self,
        argv: list[str],
        workdir: Path,
        env: Mapping[str, str],
        log_path: Path,
        limit: float,
        stdin_text: str,
    ) -> tuple[str, str, int, bool]:
        stdout_path = log_path.with_suffix(".stdout")
        stderr_path = log_path.with_suffix(".stderr")
        cancel = _cancel_event.get()
        if cancel and cancel.is_set():
            raise asyncio.CancelledError
        job = WindowsJobObject()
        stdin_path = log_path.with_suffix(".stdin") if stdin_text else None
        spawned = None
        try:
            if stdin_path:
                stdin_path.write_bytes(stdin_text.encode("utf-8"))
            spawned = spawn_suspended(
                argv,
                cwd=workdir,
                env=env,
                stdin_path=stdin_path,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
            )
            try:
                job.assign(spawned.process_handle)
            except OSError:
                terminate_process(spawned)
                raise
            resume(spawned)
            spawned.close_thread()

            deadline = time.monotonic() + limit
            while True:
                remaining = max(1, int((deadline - time.monotonic()) * 1000))
                if spawned.wait(min(remaining, 100) if cancel else remaining):
                    timed_out = False
                    break
                if (cancel and cancel.is_set()) or time.monotonic() >= deadline:
                    timed_out = True
                    break
            if timed_out:
                job.terminate()
                spawned.wait(2000)
            exit_code = spawned.exit_code()
            if exit_code == -1:
                exit_code = 124 if timed_out else 1
        finally:
            if spawned is not None:
                spawned.close_thread()
                spawned.close_process()
            # Closing the job handle kills any surviving descendants.
            job.close()
            if stdin_path:
                _remove_quietly(stdin_path)

        stdout = _read_text(stdout_path)
        stderr = _read_text(stderr_path)
        _remove_quietly(stdout_path)
        _remove_quietly(stderr_path)
        return stdout, stderr, exit_code, timed_out

    # ------------------------------------------------------------- posix backend
    def _run_posix(  # pragma: no cover - non-Windows fallback
        self,
        argv: list[str],
        workdir: Path,
        env: Mapping[str, str],
        limit: float,
        stdin_text: str,
    ) -> tuple[str, str, int, bool]:
        try:
            completed = subprocess.run(  # noqa: S603
                argv,
                cwd=str(workdir),
                env=dict(env),
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=limit,
                check=False,
            )
            return completed.stdout, completed.stderr, completed.returncode, False
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or ""
            stderr = exc.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            return stdout, stderr, 124, True


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _remove_quietly(path: Path, *, attempts: int = 5) -> None:
    """Delete a temporary file, tolerating a still-open handle.

    On Windows a killed child can keep its inherited file handle open for a
    moment; the temporary capture files are best-effort cleanups, so a
    failure must never break the command result.
    """
    for attempt in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError:
            if attempt == attempts - 1:
                logger.debug("Could not remove temporary capture file %s", path)
                return
            time.sleep(0.05 * (attempt + 1))


def read_output_chunk(
    log_path: Path | str,
    *,
    offset: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    """Read a slice of a saved command log (line based)."""
    path = Path(log_path)
    if not path.exists():
        raise FileNotFoundError(f"No command log at {path}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(0, int(offset))
    size = max(1, int(limit))
    chunk = lines[start : start + size]
    return {
        "log_path": str(path),
        "offset": start,
        "limit": size,
        "total_lines": len(lines),
        "lines": chunk,
        "has_more": start + len(chunk) < len(lines),
    }


def kill_process_tree(pid: int) -> bool:  # pragma: no cover - helper
    """Best-effort termination of a process tree on Windows."""
    if not IS_WINDOWS:
        return False
    try:
        return capture_command(
            ["taskkill", "/F", "/T", "/PID", str(pid)], timeout=10
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


__all__ = [
    "CommandError",
    "CommandResult",
    "CommandRunner",
    "DEFAULT_MAX_INLINE_BYTES",
    "DEFAULT_TIMEOUT_SECONDS",
    "ENV_ALLOWLIST",
    "build_child_env",
    "kill_process_tree",
    "read_output_chunk",
    "truncate_output",
]


def capture_command(argv: Sequence[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    """Run a short internal probe without retaining project contents in command logs."""
    runner = CommandRunner()
    args = list(argv)
    cwd = Path.cwd()
    env = build_child_env()
    if IS_WINDOWS:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            out, err, code, timed_out = runner._run_windows(
                args, cwd, env, Path(directory) / "probe", timeout, ""
            )
    else:
        out, err, code, timed_out = runner._run_posix(args, cwd, env, timeout, "")
    if timed_out:
        raise subprocess.TimeoutExpired(args, timeout, out, err)
    return subprocess.CompletedProcess(args, code, out, err)
