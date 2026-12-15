"""The execution context handed to every Phase 2 tool.

A tool receives the project it operates on, the identifiers of the current
run, the resolved Python interpreter and the permission policy in force.
The context is created by the orchestrator and is never persisted in
``AgentState`` (it holds live objects), but every field it carries is
JSON-serialisable so it can be logged safely.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.security.policy import PermissionPolicy, PermissionManager

@dataclass
class ExecutionContext:
    """Everything a Phase 2 tool needs to know about its environment."""

    project_root: str = ""
    project_id: str = ""
    session_id: str = ""
    run_id: str = ""
    resolved_python: str = ""
    policy: PermissionPolicy = field(default_factory=PermissionPolicy)
    project_name: str = ""
    project_summary: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    env_overrides: dict[str, str] = field(default_factory=dict)
    # Phase 3 additions ------------------------------------------------
    # The session-sticky discovery state.  Both are plain lists of strings
    # so the context stays JSON-serialisable.
    enabled_packs: list[str] = field(default_factory=list)
    loaded_skills: list[str] = field(default_factory=list)
    # Phase 6 — the automation scheduler of the running backend.  It is a
    # live object (never persisted), so it is excluded from ``to_dict``.
    automation_scheduler: Any = field(default=None, repr=False)
    # Phase 7 — the project-memory manager of the running backend.  It is a
    # live object too, so it is excluded from ``to_dict``.
    memory_manager: Any = field(default=None, repr=False)

    @property
    def root_path(self) -> Path:
        """The project root as a :class:`Path` (empty when unbound)."""
        return Path(self.project_root) if self.project_root else Path()

    @property
    def has_project(self) -> bool:
        return bool(self.project_root)

    def tier_of(self, tool_name: str) -> int:
        return self.policy.tier_of(tool_name)

    def requires_approval(self, tool_name: str) -> bool:
        return self.policy.requires_approval(tool_name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_root": self.project_root,
            "project_id": self.project_id,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "resolved_python": self.resolved_python,
            "policy": self.policy.to_dict(),
        }


def build_context(
    *,
    project_root: str = "",
    project_id: str = "",
    session_id: str = "",
    run_id: str = "",
    resolved_python: str = "",
    policy: PermissionPolicy | None = None,
    project_name: str = "",
    project_summary: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    env_overrides: dict[str, str] | None = None,
    enabled_packs: list[str] | None = None,
    loaded_skills: list[str] | None = None,
    automation_scheduler: Any = None,
    memory_manager: Any = None,
) -> ExecutionContext:
    """Create an :class:`ExecutionContext` with sane defaults."""
    return ExecutionContext(
        project_root=project_root,
        project_id=project_id,
        session_id=session_id,
        run_id=run_id,
        resolved_python=resolved_python,
        policy=policy or PermissionPolicy(),
        project_name=project_name,
        project_summary=dict(project_summary or {}),
        settings=dict(settings or {}),
        env_overrides=dict(env_overrides or {}),
        enabled_packs=list(enabled_packs or []),
        loaded_skills=list(loaded_skills or []),
        automation_scheduler=automation_scheduler,
        memory_manager=memory_manager,
    )


def context_from_project(
    project: dict[str, Any] | None,
    *,
    session_id: str = "",
    run_id: str = "",
    resolved_python: str = "",
    manager: PermissionManager | None = None,
) -> ExecutionContext:
    """Build a context from a persisted project row."""
    project = project or {}
    settings = dict(project.get("settings") or {})
    overrides = dict(project.get("permissions") or {})
    policy = (manager or PermissionManager(project_overrides=overrides)).resolve()
    return ExecutionContext(
        project_root=str(project.get("root") or ""),
        project_id=str(project.get("id") or ""),
        session_id=session_id,
        run_id=run_id,
        resolved_python=resolved_python
        or str(settings.get("python_interpreter") or ""),
        policy=policy,
        project_name=str(project.get("name") or ""),
        project_summary=dict(project.get("summary") or {}),
        settings=settings,
        env_overrides={
            str(k): str(v) for k, v in (settings.get("env_overrides") or {}).items()
        },
    )
