"""The project-memory REST API (Phase 7).

Routes
------
``GET    /api/projects/{project_id}/memory``          list the facts
``POST   /api/projects/{project_id}/memory``          create a proposed fact
``GET    /api/projects/{project_id}/memory/{fact_id}``  one fact
``PATCH  /api/projects/{project_id}/memory/{fact_id}``  edit a fact
``DELETE /api/projects/{project_id}/memory/{fact_id}``  delete a fact
``POST   /api/projects/{project_id}/memory/{fact_id}/approve``  approve a fact
``POST   /api/projects/{project_id}/memory/{fact_id}/reject``   reject a fact

The approval is the whole point: only the **approved** facts are injected
into the pinned context section, so a model can never write a fact into its
own prompt.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from backend.api.deps import get_memory_manager, get_orchestrator
from backend.core.orchestrator import Orchestrator
from backend.memory.manager import ProjectMemoryManager
from backend.memory.models import MemoryCategory, MemoryStatus

router = APIRouter(prefix="/api/projects", tags=["memory"])


class CreateFactRequest(BaseModel):
    """The body of ``POST /api/projects/{project_id}/memory``."""

    title: str = Field(min_length=1, description="A short title of the fact")
    content: str = Field(min_length=1, description="The fact itself")
    category: MemoryCategory = Field(
        default=MemoryCategory.ARCHITECTURE,
        description="architecture | convention | known_issue | decision",
    )
    status: MemoryStatus = Field(
        default=MemoryStatus.PROPOSED,
        description="Only 'approved' facts are injected into the context",
    )


class UpdateFactRequest(BaseModel):
    """The body of ``PATCH /api/projects/{project_id}/memory/{fact_id}``."""

    title: str | None = None
    content: str | None = None
    category: MemoryCategory | None = None
    status: MemoryStatus | None = None


@router.get("/{project_id}/memory")
async def list_facts(
    project_id: str,
    status: str = Query(default="", description="Filter by status"),
    category: str = Query(default="", description="Filter by category"),
    limit: int = Query(default=200, ge=1, le=1000),
    manager: ProjectMemoryManager = Depends(get_memory_manager),
) -> dict[str, Any]:
    """Every fact of a project, sorted by ``(category, id)``."""
    facts = await manager.list_facts(
        project_id, status=status, category=category, limit=limit
    )
    return {
        "facts": [fact.to_dict() for fact in facts],
        "count": len(facts),
        "project_id": project_id,
    }


@router.post("/{project_id}/memory")
async def create_fact(
    project_id: str,
    payload: CreateFactRequest,
    manager: ProjectMemoryManager = Depends(get_memory_manager),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Create a fact (proposed by default)."""
    fact = await manager.propose(
        project_id=project_id,
        title=payload.title,
        content=payload.content,
        category=payload.category,
        status=payload.status,
    )
    if fact.status is MemoryStatus.APPROVED:
        await _refresh_pinned_memory(orchestrator, project_id)
    return fact.to_dict()


@router.get("/{project_id}/memory/{fact_id}")
async def get_fact(
    project_id: str,
    fact_id: str,
    manager: ProjectMemoryManager = Depends(get_memory_manager),
) -> dict[str, Any]:
    """One fact."""
    fact = await manager.get(fact_id)
    if fact is None or fact.project_id != project_id:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    return fact.to_dict()


@router.patch("/{project_id}/memory/{fact_id}")
async def update_fact(
    project_id: str,
    fact_id: str,
    payload: UpdateFactRequest,
    manager: ProjectMemoryManager = Depends(get_memory_manager),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Edit a fact."""
    fact = await manager.get(fact_id)
    if fact is None or fact.project_id != project_id:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    updates = payload.model_dump(mode="json", exclude_none=True)
    updated = await manager.update(fact_id, updates)
    if updated is None:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    await _refresh_pinned_memory(orchestrator, project_id)
    return updated.to_dict()


@router.delete("/{project_id}/memory/{fact_id}")
async def delete_fact(
    project_id: str,
    fact_id: str,
    manager: ProjectMemoryManager = Depends(get_memory_manager),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Delete a fact."""
    fact = await manager.get(fact_id)
    if fact is None or fact.project_id != project_id:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    deleted = await manager.delete(fact_id)
    await _refresh_pinned_memory(orchestrator, project_id)
    return {"deleted": deleted, "fact_id": fact_id}


@router.post("/{project_id}/memory/{fact_id}/approve")
async def approve_fact(
    project_id: str,
    fact_id: str,
    manager: ProjectMemoryManager = Depends(get_memory_manager),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Approve a fact — it becomes part of the pinned context."""
    fact = await manager.get(fact_id)
    if fact is None or fact.project_id != project_id:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    approved = await manager.approve(fact_id)
    if approved is None:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    await _refresh_pinned_memory(orchestrator, project_id)
    return approved.to_dict()


@router.post("/{project_id}/memory/{fact_id}/reject")
async def reject_fact(
    project_id: str,
    fact_id: str,
    manager: ProjectMemoryManager = Depends(get_memory_manager),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Reject a fact — it leaves the pinned context."""
    fact = await manager.get(fact_id)
    if fact is None or fact.project_id != project_id:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    rejected = await manager.reject(fact_id)
    if rejected is None:
        raise HTTPException(status_code=404, detail="Memory fact not found")
    await _refresh_pinned_memory(orchestrator, project_id)
    return rejected.to_dict()


async def _refresh_pinned_memory(
    orchestrator: Orchestrator, project_id: str
) -> None:
    """Re-pin the approved facts of every session of the project.

    An approval changes the pinned context, so the sessions that already
    pinned the old block must pick up the new one.
    """
    for session in await orchestrator.repository.list_sessions(
        project_id=project_id
    ):
        await orchestrator.refresh_pinned_memory(str(session.get("id") or ""))


__all__ = [
    "CreateFactRequest",
    "UpdateFactRequest",
    "router",
]
