"""Git and Python environment tools for the Phase 2 coding agent."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from backend.projects.environment import inspect_packages, resolve_interpreter
from backend.projects.git_manager import GitError, GitManager
from backend.tools.context import ExecutionContext
from backend.tools.filesystem import ToolInputError, guard_for


class EmptyArgs(BaseModel):
    pass


class GetDiffArgs(BaseModel):
    path: str = Field(default="", description="Limit the diff to this path")
    staged: bool = Field(default=False)


class CreateCheckpointArgs(BaseModel):
    label: str = Field(default="manual checkpoint")


def _manager(context: ExecutionContext | None) -> GitManager:
    guard = guard_for(context)
    return GitManager(guard.root)


def get_status(context: ExecutionContext | None = None) -> dict[str, Any]:
    """Return the git status of the active project."""
    manager = _manager(context)
    status = manager.get_status()
    payload = status.to_dict()
    payload["root"] = str(manager.root)
    return payload


def get_diff(
    path: str = "",
    staged: bool = False,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Return the unified diff of the active project."""
    manager = _manager(context)
    diff = manager.get_diff(path or None, staged=staged)
    return {
        "path": path,
        "staged": staged,
        "diff": diff,
        "changed_files": manager.list_changed_files(),
        "has_changes": bool(diff.strip()),
    }


def create_checkpoint(
    label: str = "manual checkpoint",
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Create a manual shadow checkpoint of the working tree."""
    manager = _manager(context)
    if not manager.is_repo():
        raise ToolInputError(f"{manager.root} is not a git repository")
    checkpoint = manager.create_shadow_checkpoint(label=label)
    return checkpoint.to_dict()


def detect_environment(context: ExecutionContext | None = None) -> dict[str, Any]:
    """Return the resolved Python interpreter, its version and the source."""
    guard = guard_for(context)
    configured = (context.settings.get("python_interpreter") if context else "") or ""
    if not configured and context is not None:
        configured = context.resolved_python
    env = resolve_interpreter(guard.root, configured=configured)
    return {
        "interpreter": env.interpreter,
        "version": env.version,
        "source": env.source,
        "valid": env.valid,
        "error": env.error,
        "root": guard.root_str,
    }


def inspect_environment_packages(
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Return the packages installed in the resolved interpreter."""
    guard = guard_for(context)
    configured = (context.settings.get("python_interpreter") if context else "") or ""
    if not configured and context is not None:
        configured = context.resolved_python
    env = resolve_interpreter(guard.root, configured=configured)
    packages = inspect_packages(env.interpreter) if env.interpreter else []
    return {
        "interpreter": env.interpreter,
        "version": env.version,
        "count": len(packages),
        "packages": packages,
    }


__all__ = [
    "CreateCheckpointArgs",
    "EmptyArgs",
    "GetDiffArgs",
    "GitError",
    "create_checkpoint",
    "detect_environment",
    "get_diff",
    "get_status",
    "inspect_environment_packages",
]
