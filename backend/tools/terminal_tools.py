"""Terminal, Python and test-runner tools for the Phase 2 coding agent.

All commands run through the safe :class:`CommandRunner`: a dedicated Windows
Job Object kills the whole process tree, the environment is rebuilt from an
allowlist (so backend secrets never reach the child) and the complete raw
output is stored as an artifact the model can page through with
``terminal.read_output_chunk``.
"""

from __future__ import annotations

import re
import subprocess

from backend.execution.command_runner import capture_command
from pathlib import Path
from typing import Any, Sequence

from pydantic import BaseModel, Field

from backend.execution.command_runner import CommandRunner
from backend.projects.environment import resolve_interpreter
from backend.tools.context import ExecutionContext
from backend.tools.filesystem import ToolInputError, guard_for

PYTEST_SUMMARY = re.compile(
    r"(?P<passed>\d+) passed|(?P<failed>\d+) failed|(?P<errors>\d+) error"
    r"|(?P<skipped>\d+) skipped|(?P<xfailed>\d+) xfailed|(?P<xpassed>\d+) xpassed"
)


class ExecuteArgs(BaseModel):
    command: str = Field(min_length=1, description="The command line to run")
    timeout: int = Field(default=60, ge=1, le=1800, description="Timeout in seconds")
    cwd: str = Field(default="", description="Directory relative to the project root")


class RunScriptArgs(BaseModel):
    script: str = Field(default="", description="Path to a .py file inside the workspace")
    module: str = Field(default="", description="Module to run with -m")
    args: list[str] = Field(default_factory=list)
    timeout: int = Field(default=60, ge=1, le=1800)


class RunTestsArgs(BaseModel):
    target: str = Field(default="", description="Test path or file to run")
    args: list[str] = Field(default_factory=list)
    timeout: int = Field(default=300, ge=1, le=3600)


class ReadOutputChunkArgs(BaseModel):
    log_id: str = Field(min_length=1, description="Artifact id, e.g. cmd_ab12cd34ef56")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=200, ge=1, le=2000)


def _runner(context: ExecutionContext | None) -> CommandRunner:
    artifact_dir = "data/artifacts"
    if context is not None:
        artifact_dir = str(context.settings.get("artifact_dir") or artifact_dir)
    return CommandRunner(artifact_dir)


def _working_dir(context: ExecutionContext | None, cwd: str = "") -> Path:
    guard = guard_for(context)
    if cwd:
        return guard.resolve(cwd)
    return guard.root


def _interpreter(context: ExecutionContext | None) -> str:
    guard = guard_for(context)
    configured = (context.settings.get("python_interpreter") if context else "") or ""
    if not configured and context is not None:
        configured = context.resolved_python
    env = resolve_interpreter(guard.root, configured=configured)
    return env.interpreter


def execute_command(
    command: str,
    timeout: int = 60,
    cwd: str = "",
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Run a shell command inside the project working directory."""
    runner = _runner(context)
    workdir = _working_dir(context, cwd)
    env_overrides = context.env_overrides if context else {}
    result = runner.run(
        command,
        cwd=workdir,
        timeout=timeout,
        env_overrides=env_overrides,
    )
    return {**result.to_dict(), "untrusted_external_data": True}


def preview_execute_command(
    command: str,
    timeout: int = 60,
    cwd: str = "",
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Describe the command that will run (shown before approval)."""
    workdir = _working_dir(context, cwd)
    return {
        "kind": "command",
        "command": command,
        "cwd": str(workdir),
        "timeout": timeout,
        "interpreter": _interpreter(context) if context else "",
    }


def run_script(
    script: str = "",
    module: str = "",
    args: list[str] | None = None,
    timeout: int = 60,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Run a Python script (or ``-m module``) with the resolved interpreter."""
    if bool(script) == bool(module):
        raise ToolInputError("Provide exactly one of 'script' or 'module'")

    interpreter = _interpreter(context)
    if not interpreter:
        raise ToolInputError("No Python interpreter could be resolved for this project")

    guard = guard_for(context)
    extra_args = list(args or [])
    if script:
        target = guard.resolve(script)
        if not target.exists():
            raise ToolInputError(f"Script not found: {script}")
        argv = [interpreter, str(target), *extra_args]
    else:
        argv = [interpreter, "-m", module, *extra_args]

    runner = _runner(context)
    result = runner.run(
        argv,
        cwd=guard.root,
        timeout=timeout,
        env_overrides=context.env_overrides if context else {},
    )
    payload = {**result.to_dict(), "untrusted_external_data": True}
    payload["interpreter"] = interpreter
    return payload


def preview_run_script(
    script: str = "",
    module: str = "",
    args: list[str] | None = None,
    timeout: int = 60,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Describe the Python invocation that will run (shown before approval)."""
    interpreter = _interpreter(context) if context else ""
    guard = guard_for(context)
    if script:
        command = f"{interpreter} {script} {' '.join(args or [])}".strip()
    else:
        command = f"{interpreter} -m {module} {' '.join(args or [])}".strip()
    return {
        "kind": "command",
        "command": command,
        "cwd": str(guard.root),
        "timeout": timeout,
        "interpreter": interpreter,
    }


def _summarize_pytest(output: str) -> dict[str, Any]:
    summary = {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "xfailed": 0,
        "xpassed": 0,
    }
    for match in PYTEST_SUMMARY.finditer(output):
        for key, value in match.groupdict().items():
            if value:
                summary[key] = int(value)
    return summary


def _detect_test_runner(interpreter: str) -> str:
    """Return the test runner available in an interpreter.

    ``pytest`` is preferred; when it is missing the project falls back to
    the standard library ``unittest`` runner.
    """
    if not interpreter:
        return ""
    try:
        completed = capture_command([interpreter, "-c", "import pytest"], timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return "pytest" if completed.returncode == 0 else "unittest"


def run_tests(
    target: str = "",
    args: list[str] | None = None,
    timeout: int = 300,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Run the project's test suite with the resolved interpreter."""
    interpreter = _interpreter(context)
    if not interpreter:
        raise ToolInputError("No Python interpreter could be resolved for this project")

    guard = guard_for(context)
    extra_args = list(args or [])
    runner_name = _detect_test_runner(interpreter)
    if not runner_name:
        raise ToolInputError(
            f"The resolved interpreter ({interpreter}) cannot run the test suite: "
            "neither pytest nor unittest is available."
        )

    argv: list[str] = [interpreter, "-m", "pytest"]
    if runner_name == "unittest":
        argv = [interpreter, "-m", "unittest"]
        if target:
            module = target.replace("\\", "/").removesuffix(".py").replace("/", ".")
            argv.append(module)
        argv.extend(extra_args)
    else:
        if target:
            resolved = guard.resolve(target)
            argv.append(str(resolved))
        argv.extend(extra_args)

    runner = _runner(context)
    result = runner.run(
        argv,
        cwd=guard.root,
        timeout=timeout,
        env_overrides=context.env_overrides if context else {},
    )
    payload = {**result.to_dict(), "untrusted_external_data": True}
    payload["interpreter"] = interpreter
    payload["runner"] = runner_name
    payload["summary"] = _summarize_pytest(result.stdout + result.stderr)
    payload["passed"] = result.ok and payload["summary"]["failed"] == 0 and payload["summary"]["errors"] == 0
    return payload


def preview_run_tests(
    target: str = "",
    args: list[str] | None = None,
    timeout: int = 300,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Describe the test command that will run (shown before approval)."""
    interpreter = _interpreter(context) if context else ""
    guard = guard_for(context)
    runner_name = _detect_test_runner(interpreter) or "pytest"
    if runner_name == "unittest":
        module = target.replace("\\", "/").removesuffix(".py").replace("/", ".") if target else ""
        command = f"{interpreter} -m unittest {module} {' '.join(args or [])}".strip()
    else:
        command = f"{interpreter} -m pytest {target} {' '.join(args or [])}".strip()
    return {
        "kind": "command",
        "command": command,
        "cwd": str(guard.root),
        "timeout": timeout,
        "interpreter": interpreter,
    }


def read_output_chunk(
    log_id: str,
    offset: int = 0,
    limit: int = 200,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Read a slice of a saved command log."""
    import os
    from backend.execution.command_runner import read_output_chunk as _read_chunk

    artifact_dir = "data/artifacts"
    if context is not None:
        artifact_dir = str(context.settings.get("artifact_dir") or artifact_dir)
    base_dir = Path(artifact_dir).resolve()
    raw_id = log_id.strip()
    if not raw_id or "/" in raw_id or "\\" in raw_id or ".." in raw_id or ":" in raw_id:
        raise ToolInputError(f"Invalid log_id: {log_id!r}")
    name = raw_id if raw_id.endswith(".log") else f"{raw_id}.log"
    path = (base_dir / name).resolve(strict=False)
    try:
        common = os.path.commonpath([str(base_dir), str(path)])
    except ValueError as exc:
        raise ToolInputError(f"Invalid log_id: {log_id!r}") from exc
    if os.path.normcase(common) != os.path.normcase(str(base_dir)) or path.parent != base_dir:
        raise ToolInputError(f"Invalid log_id: {log_id!r}")
    try:
        return {**_read_chunk(path, offset=offset, limit=limit), "untrusted_external_data": True}
    except FileNotFoundError as exc:
        raise ToolInputError(str(exc)) from exc


__all__ = [
    "ExecuteArgs",
    "ReadOutputChunkArgs",
    "RunScriptArgs",
    "RunTestsArgs",
    "execute_command",
    "preview_execute_command",
    "preview_run_script",
    "preview_run_tests",
    "read_output_chunk",
    "run_script",
    "run_tests",
]

_ = Sequence
