"""Capability packs and the effective-context preview.

Routes
------
``GET  /api/tools/packs``                  list the capability packs
``POST /api/sessions/{id}/packs``          enable a pack for a session
``POST /api/sessions/{id}/skills``         load a skill into a session
``GET  /api/sessions/{id}/context-preview``  the redacted effective context
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.api.deps import get_orchestrator, get_registry, get_repository
from backend.core.orchestrator import Orchestrator
from backend.skills.manager import SkillError
from backend.storage.repository import Repository
from backend.tools.packs import enabled_pack_payload, list_packs, normalize_enabled_packs
from backend.tools.registry import ToolRegistry

router = APIRouter(tags=["context"])


class EnablePackRequest(BaseModel):
    pack_name: str = Field(min_length=1, description="Name of the capability pack")


class LoadSkillRequest(BaseModel):
    skill_name: str = Field(min_length=1, description="Name of the skill to load")


@router.get("/api/tools/packs")
async def list_capability_packs(
    session_id: str = "",
    registry: ToolRegistry = Depends(get_registry),
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Every capability pack with its tools and its enabled state."""
    enabled: list[str] = []
    loaded_skills: list[str] = []
    dynamic = True
    if session_id:
        session = await repository.get_session(session_id)
        if session:
            enabled = normalize_enabled_packs(session.get("enabled_packs") or [])
            loaded_skills = sorted(
                {str(skill) for skill in (session.get("loaded_skills") or []) if skill}
            )
            dynamic = bool(session.get("dynamic_discovery_enabled", True))
    packs = enabled_pack_payload(enabled, dynamic_discovery_enabled=dynamic)
    known = {spec.name for spec in registry.all()}
    for pack in packs:
        pack["tools"] = [tool for tool in pack["tools"] if tool in known]
        pack["tool_count"] = len(pack["tools"])
    return {
        "packs": packs,
        "count": len(packs),
        "enabled_packs": enabled,
        "loaded_skills": loaded_skills,
        "all_packs": [pack.name for pack in list_packs()],
    }


@router.post("/api/sessions/{session_id}/packs")
async def enable_session_pack(
    session_id: str,
    payload: EnablePackRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Enable a capability pack for a session."""
    try:
        result = await orchestrator.enable_pack(session_id, payload.pack_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"session_id": session_id, **result}


@router.post("/api/sessions/{session_id}/skills")
async def load_session_skill(
    session_id: str,
    payload: LoadSkillRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Load a skill into a session."""
    try:
        result = await orchestrator.load_skill(session_id, payload.skill_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SkillError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"session_id": session_id, **result}


@router.get("/api/sessions/{session_id}/context-preview")
async def session_context_preview(
    session_id: str,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """The effective context of a session (secret-redacted)."""
    try:
        return await orchestrator.context_preview(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
