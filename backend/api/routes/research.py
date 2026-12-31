"""REST endpoints for EvidenceLens research verification and persisted reports."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from backend.tools.research_tools import DeepBrief, VerifyClaim

router = APIRouter(prefix="/api/research", tags=["research"])


@router.post("/verify")
async def verify_claim(payload: VerifyClaim, request: Request) -> dict[str, Any]:
    tools = request.app.state.research_tools
    return await tools.verify_claim(
        payload.claim,
        max_sources=payload.max_sources,
        depth=payload.depth,
    )


@router.post("/brief")
async def deep_brief(payload: DeepBrief, request: Request) -> dict[str, Any]:
    tools = request.app.state.research_tools
    return await tools.deep_brief(payload.topic, depth=payload.depth)


@router.get("/reports")
async def list_reports(request: Request, limit: int = 50) -> dict[str, Any]:
    tools = request.app.state.research_tools
    reports = tools.list_reports(limit=limit)
    return {"reports": reports, "count": len(reports)}


@router.get("/reports/{artifact_id}")
async def get_report(artifact_id: str, request: Request) -> dict[str, Any]:
    tools = request.app.state.research_tools
    try:
        return tools.get_report(artifact_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
