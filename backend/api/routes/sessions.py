"""Session CRUD and history endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.api.deps import get_gateway, get_orchestrator, get_repository
from backend.core.orchestrator import Orchestrator
from backend.core.state import ChatMessage
from backend.memory.compaction import extractive_summary, model_summary
from backend.providers.gateway import ModelGateway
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


class CompactSessionRequest(BaseModel):
    """The body of ``POST /api/sessions/{session_id}/compact``."""

    keep_recent: int = Field(
        default=8,
        ge=0,
        le=200,
        description="How many of the most recent turns are kept verbatim",
    )
    use_model: bool = Field(
        default=False,
        description=(
            "Summarize with the model instead of the deterministic extractive "
            "fallback. A model failure falls back to the extractive summary."
        ),
    )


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


@router.post("/{session_id}/compact")
async def compact_session(
    session_id: str,
    payload: CompactSessionRequest | None = None,
    repository: Repository = Depends(get_repository),
    gateway: ModelGateway = Depends(get_gateway),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Compact the older turns of a session into a stored summary.

    The last ``keep_recent`` turns are kept verbatim; everything before them
    is summarized and the original rows are dropped, so the context budget is
    reclaimed.  The summary itself is injected into the next run as a system
    message, so the thread of the conversation survives.
    """
    session = await repository.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    options = payload or CompactSessionRequest()
    raw = await repository.list_messages(session_id)
    if len(raw) <= options.keep_recent:
        return {
            "session_id": session_id,
            "compacted": False,
            "reason": "The session is already short enough",
            "message_count": len(raw),
            "summary": "",
        }

    compacted = raw[: len(raw) - options.keep_recent]
    kept = raw[len(raw) - options.keep_recent :]
    last_seq = int(compacted[-1].get("seq") or 0)

    messages = [
        ChatMessage(
            role=str(item.get("role") or "user"),
            content=str(item.get("content") or ""),
            name=item.get("name") or None,
            tool_call_id=item.get("tool_call_id") or None,
            tool_calls=item.get("tool_calls") or [],
        )
        for item in compacted
    ]

    summary = ""
    source = "extractive"
    if options.use_model:
        profile_id = str(session.get("profile_id") or orchestrator.default_profile_id or "")
        summary = await model_summary(gateway, profile_id, messages)
        if summary:
            source = "model"
    if not summary:
        summary = extractive_summary(messages)
    if not summary:
        return {
            "session_id": session_id,
            "compacted": False,
            "reason": "There was nothing to summarize",
            "message_count": len(raw),
            "summary": "",
        }

    prior_summary = str(session.get("compacted_summary") or "").strip()
    if prior_summary and prior_summary not in summary:
        summary = f"{prior_summary}\n{summary}"[-4000:]

    await repository.update_session(session_id, compacted_summary=summary)
    deleted = await repository.delete_messages_before(session_id, last_seq)

    # The summary replaces the compacted turns in the context of the next run.
    await repository.add_message(
        session_id=session_id,
        role="system",
        content=f"Summary of the earlier conversation:\n{summary}",
    )

    return {
        "session_id": session_id,
        "compacted": True,
        "source": source,
        "summary": summary,
        "compacted_messages": len(compacted),
        "deleted_messages": deleted,
        "kept_messages": len(kept),
        "message_count": len(raw),
    }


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
