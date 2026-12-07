"""Project (workspace) registration, scanning, settings and checkpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.api.deps import get_repository
from backend.projects.environment import resolve_interpreter
from backend.projects.git_manager import GitError, GitManager
from backend.projects.scanner import scan_project
from backend.security.policy import PermissionManager
from backend.storage.repository import Repository

router = APIRouter(prefix="/api/projects", tags=["projects"])


class CreateProjectRequest(BaseModel):
    root: str = Field(min_length=1, description="Absolute path of the project folder")
    name: str = Field(default="", description="Display name (defaults to the folder name)")


class UpdateProjectSettingsRequest(BaseModel):
    name: str | None = None
    python_interpreter: str | None = None
    secret_allowlist: list[str] | None = None
    env_overrides: dict[str, str] | None = None
    artifact_dir: str | None = None
    tool_tiers: dict[str, int] | None = Field(
        default=None, description="Per-tool tier overrides (0 read … 3 sensitive)"
    )
    auto_approve: list[str] | None = Field(
        default=None, description="Tools that may run without approval (tier 3 is ignored)"
    )
    denied: list[str] | None = None


def _scan_summary(root: Path) -> dict[str, Any]:
    """Scan a project and return the stored summary payload."""
    scan = scan_project(root)
    payload = scan.to_dict()
    env = resolve_interpreter(root)
    payload["python_env"] = env.summary_for_prompt()
    return payload


def _project_payload(project: dict[str, Any]) -> dict[str, Any]:
    """The API representation of a project row."""
    summary = dict(project.get("summary") or {})
    settings = dict(project.get("settings") or {})
    permissions = dict(project.get("permissions") or {})
    policy = PermissionManager(project_overrides=permissions).resolve()
    return {
        "id": project["id"],
        "name": project.get("name") or "",
        "root": project.get("root") or "",
        "summary": summary,
        "settings": settings,
        "permissions": permissions,
        "languages": summary.get("languages") or [],
        "frameworks": summary.get("frameworks") or [],
        "git_branch": summary.get("git_branch") or "",
        "is_git_repo": bool(summary.get("is_git_repo")),
        "python_env": summary.get("python_env") or {},
        "tiers": {
            tool: {
                "tier": policy.tier_of(tool),
                "label": policy.tier_label(tool),
                "requires_approval": policy.requires_approval(tool),
            }
            for tool in sorted(policy.tool_tiers)
        },
        "created_at": project.get("created_at") or "",
        "updated_at": project.get("updated_at") or "",
    }


@router.get("")
async def list_projects(
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """List every registered workspace."""
    projects = await repository.list_projects()
    return {
        "projects": [_project_payload(project) for project in projects],
        "count": len(projects),
    }


@router.post("")
async def create_project(
    payload: CreateProjectRequest,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Register a project folder and scan it."""
    root = Path(payload.root).expanduser()
    if not root.exists():
        raise HTTPException(status_code=404, detail=f"Folder not found: {payload.root}")
    if not root.is_dir():
        raise HTTPException(status_code=400, detail=f"Not a folder: {payload.root}")
    resolved = str(root.resolve())

    existing = await repository.get_project_by_root(resolved)
    if existing:
        return _project_payload(existing)

    summary = _scan_summary(Path(resolved))
    project = await repository.create_project(
        resolved,
        name=payload.name or Path(resolved).name,
        summary=summary,
        settings={},
        permissions=PermissionManager.default_overrides(),
    )
    return _project_payload(project)


@router.get("/{project_id}")
async def get_project(
    project_id: str,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Return one registered project."""
    project = await repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return _project_payload(project)


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Unregister a project (its checkpoints are removed too)."""
    project = await repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    await repository.delete_project(project_id)
    return {"deleted": True, "project_id": project_id}


@router.post("/{project_id}/rescan")
async def rescan_project(
    project_id: str,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Re-scan the project folder and refresh its stored summary."""
    project = await repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    root = Path(str(project.get("root") or ""))
    if not root.exists():
        raise HTTPException(status_code=404, detail=f"Folder no longer exists: {root}")
    summary = _scan_summary(root)
    await repository.update_project(project_id, summary=summary)
    updated = await repository.get_project(project_id)
    return _project_payload(updated or {})


@router.patch("/{project_id}/settings")
async def update_project_settings(
    project_id: str,
    payload: UpdateProjectSettingsRequest,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Update the interpreter override, env overrides or permission policy."""
    project = await repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    settings = dict(project.get("settings") or {})
    if payload.name is not None:
        await repository.update_project(project_id, name=payload.name)
    if payload.python_interpreter is not None:
        settings["python_interpreter"] = payload.python_interpreter
    if payload.secret_allowlist is not None:
        settings["secret_allowlist"] = list(payload.secret_allowlist)
    if payload.env_overrides is not None:
        settings["env_overrides"] = dict(payload.env_overrides)
    if payload.artifact_dir is not None:
        settings["artifact_dir"] = payload.artifact_dir

    permissions = dict(project.get("permissions") or {})
    if payload.tool_tiers is not None or payload.auto_approve is not None or payload.denied is not None:
        permissions = PermissionManager.merge_overrides(
            permissions,
            {
                "tool_tiers": payload.tool_tiers,
                "auto_approve": payload.auto_approve,
                "denied": payload.denied,
            },
        )

    await repository.update_project(project_id, settings=settings, permissions=permissions)
    updated = await repository.get_project(project_id)
    return _project_payload(updated or {})


@router.get("/{project_id}/checkpoints")
async def list_checkpoints(
    project_id: str,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """List the shadow checkpoints of a project."""
    project = await repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    checkpoints = await repository.list_checkpoints(project_id)
    return {"checkpoints": checkpoints, "count": len(checkpoints)}


@router.post("/{project_id}/checkpoints/{checkpoint_id}/rollback")
async def rollback_checkpoint(
    project_id: str,
    checkpoint_id: str,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Restore the tracked files of a project to a stored checkpoint."""
    project = await repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    checkpoint = await repository.get_checkpoint(checkpoint_id)
    if not checkpoint or checkpoint.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="Checkpoint not found")

    manager = GitManager(str(project.get("root") or ""))
    try:
        restored = manager.restore_checkpoint(str(checkpoint.get("commit_sha") or ""))
    except GitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "rolled_back": True,
        "checkpoint_id": checkpoint_id,
        "project_id": project_id,
        "restored_files": restored,
    }
