"""Session CRUD and history endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import get_orchestrator, get_repository
from backend.core.orchestrator import Orchestrator
from backend.storage.repository import Repository

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class CreateSessionRequest(BaseModel):
    title: str = ""
    profile_id: str = ""
    project_id: str = ""


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    profile_id: str | None = None
    project_id: str | None = None


@router.get("")
async def list_sessions(
    project_id: str | None = None,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    sessions = await repository.list_sessions(project_id=project_id)
    return {"sessions": sessions, "count": len(sessions)}


@router.post("")
async def create_session(
    payload: CreateSessionRequest,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    return await repository.create_session(
        payload.title, payload.profile_id, payload.project_id
    )


@router.get("/{session_id}")
async def get_session(
    session_id: str, repository: Repository = Depends(get_repository)
) -> dict[str, Any]:
    session = await repository.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@router.patch("/{session_id}")
async def update_session(
    session_id: str,
    payload: UpdateSessionRequest,
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    session = await repository.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    fields: dict[str, Any] = {}
    if payload.title is not None:
        fields["title"] = payload.title
    if payload.profile_id is not None:
        fields["profile_id"] = payload.profile_id
    if payload.project_id is not None:
        fields["project_id"] = payload.project_id
    await repository.update_session(session_id, **fields)
    updated = await repository.get_session(session_id)
    return updated or {}


@router.delete("/{session_id}")
async def delete_session(
    session_id: str,
    repository: Repository = Depends(get_repository),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    session = await repository.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    for run in await repository.list_runs(session_id):
        if run["status"] in {"RUNNING", "WAITING_APPROVAL"}:
            await orchestrator.cancel(run["id"])
    await repository.delete_session(session_id)
    return {"deleted": True, "session_id": session_id}


@router.get("/{session_id}/messages")
async def list_messages(
    session_id: str, repository: Repository = Depends(get_repository)
) -> dict[str, Any]:
    session = await repository.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    messages = await repository.list_messages(session_id)
    return {"messages": messages, "count": len(messages)}


@router.get("/{session_id}/state")
async def get_session_state(
    session_id: str, repository: Repository = Depends(get_repository)
) -> dict[str, Any]:
    state = await repository.get_agent_state_for_session(session_id)
    if not state:
        raise HTTPException(status_code=404, detail="No run state for session")
    return state.model_dump(mode="json")
