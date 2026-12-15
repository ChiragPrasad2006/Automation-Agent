"""Run lifecycle: start, approve, reject, cancel."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import get_orchestrator, get_repository
from backend.agents.models import WorkflowMode
from backend.core.orchestrator import Orchestrator
from backend.storage.repository import Repository

router = APIRouter(prefix="/api/runs", tags=["runs"])


class StartRunRequest(BaseModel):
    session_id: str
    message: str
    profile_id: str = ""
    #: ``single`` runs the fast custom orchestrator loop; ``multi_agent``
    #: runs the Phase 7 LangGraph specialist workflow.
    workflow_mode: WorkflowMode = WorkflowMode.SINGLE


class RejectRequest(BaseModel):
    reason: str = ""


@router.post("")
async def start_run(
    payload: StartRunRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    session = await repository.get_session(payload.session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    state = await orchestrator.start_run(
        session_id=payload.session_id,
        user_message=payload.message,
        profile_id=payload.profile_id,
        workflow_mode=payload.workflow_mode.value,
    )
    orchestrator.start_background(state)
    return {
        "run_id": state.run_id,
        "session_id": state.session_id,
        "status": state.status.value,
        "profile_id": state.profile_id,
        "workflow_mode": state.workflow_mode,
    }


@router.get("/{run_id}")
async def get_run(
    run_id: str, repository: Repository = Depends(get_repository)
) -> dict[str, Any]:
    run = await repository.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    state = await repository.load_agent_state(run_id)
    return {
        "run": run,
        "state": state.model_dump(mode="json") if state else None,
    }


@router.post("/{run_id}/approve")
async def approve_run(
    run_id: str, orchestrator: Orchestrator = Depends(get_orchestrator)
) -> dict[str, Any]:
    try:
        state = await orchestrator.approve(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": state.run_id, "status": state.status.value}


@router.post("/{run_id}/reject")
async def reject_run(
    run_id: str,
    payload: RejectRequest | None = None,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    reason = payload.reason if payload else ""
    try:
        state = await orchestrator.reject(run_id, reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": state.run_id, "status": state.status.value}


@router.post("/{run_id}/cancel")
async def cancel_run(
    run_id: str, orchestrator: Orchestrator = Depends(get_orchestrator)
) -> dict[str, Any]:
    try:
        state = await orchestrator.cancel(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"run_id": state.run_id, "status": state.status.value}
