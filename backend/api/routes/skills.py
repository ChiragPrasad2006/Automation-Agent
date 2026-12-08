"""Discovery and inspection of the available skills.

Routes
------
``GET /api/skills``       list the global skills and the active project skills
``GET /api/skills/{name}`` inspect one skill (metadata + instructions)
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.api.deps import get_repository, get_skill_manager
from backend.skills.manager import SkillError, SkillManager
from backend.storage.repository import Repository

router = APIRouter(prefix="/api/skills", tags=["skills"])


async def _project_root(
    repository: Repository,
    project_id: str = "",
) -> str:
    """The root of the requested project (the newest one when unspecified)."""
    if project_id:
        project = await repository.get_project(project_id)
        return str((project or {}).get("root") or "")
    projects = await repository.list_projects()
    if not projects:
        return ""
    newest = max(projects, key=lambda item: str(item.get("updated_at") or ""))
    return str(newest.get("root") or "")


@router.get("")
async def list_skills(
    project_id: str = Query(default="", description="Restrict the project skills to one project"),
    repository: Repository = Depends(get_repository),
    manager: SkillManager = Depends(get_skill_manager),
) -> dict[str, Any]:
    """Every discoverable skill: the global ones and the project ones."""
    project_root = await _project_root(repository, project_id)
    skills = [metadata.to_dict() for metadata in manager.discover(project_root)]
    return {
        "skills": skills,
        "count": len(skills),
        "project_root": project_root,
        "global": [skill for skill in skills if skill["scope"] == "global"],
        "project": [skill for skill in skills if skill["scope"] == "project"],
    }


@router.get("/{name}")
async def get_skill(
    name: str,
    project_id: str = Query(default="", description="Restrict the project skills to one project"),
    repository: Repository = Depends(get_repository),
    manager: SkillManager = Depends(get_skill_manager),
) -> dict[str, Any]:
    """One skill with its full instructions."""
    project_root = await _project_root(repository, project_id)
    try:
        document = manager.load(name, project_root)
    except SkillError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return document.to_dict(include_instructions=True)
