"""Phase 2 execution helpers: shared Job Objects and the safe command runner."""

from __future__ import annotations

from backend.execution.command_runner import (
    CommandError,
    CommandResult,
    CommandRunner,
    build_child_env,
    read_output_chunk,
    truncate_output,
)
from backend.execution.win_job import IS_WINDOWS, JobObject, WindowsJobObject

__all__ = [
    "IS_WINDOWS",
    "CommandError",
    "CommandResult",
    "CommandRunner",
    "JobObject",
    "WindowsJobObject",
    "build_child_env",
    "read_output_chunk",
    "truncate_output",
]
