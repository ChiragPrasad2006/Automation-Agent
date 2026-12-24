"""The multi-agent specialist profile API (Phase 7).

Routes
------
``GET   /api/agents/profiles``          the configured specialist profiles
``PATCH /api/agents/profiles``          update one specialist profile
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.agents.models import AgentProfile
from backend.agents.registry import get_registry
from backend.api.deps import get_gateway, get_repository
from backend.providers.gateway import ModelGateway
from backend.storage.repository import Repository

router = APIRouter(prefix="/api/agents", tags=["agents"])


class UpdateAgentProfileRequest(BaseModel):
    """The body of ``PATCH /api/agents/profiles``."""

    id: str = Field(min_length=1, description="The id of the specialist profile")
    label: str | None = None
    profile_id: str | None = Field(
        default=None, description="The model profile the specialist runs on"
    )
    allowed_packs: list[str] | None = Field(
        default=None, description="The capability packs the specialist may use"
    )
    system_role_prompt: str | None = None
    enabled: bool | None = None


@router.get("/profiles")
async def list_agent_profiles(
    repository: Repository = Depends(get_repository),
) -> dict[str, Any]:
    """Every configured specialist profile."""
    registry = get_registry()
    registry.set_overrides(await repository.list_agent_profiles())
    profiles = registry.list_profiles()
    return {
        "profiles": [profile.to_dict() for profile in profiles],
        "count": len(profiles),
    }


@router.patch("/profiles")
async def update_agent_profile(
    payload: UpdateAgentProfileRequest,
    repository: Repository = Depends(get_repository),
    gateway: ModelGateway = Depends(get_gateway),
) -> dict[str, Any]:
    """Update one specialist profile and persist the override."""
    if payload.profile_id is not None and payload.profile_id not in gateway.profiles:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown model profile: {payload.profile_id}",
        )
    registry = get_registry()
    registry.set_overrides(await repository.list_agent_profiles())

    existing = registry.get(payload.id)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown specialist profile: {payload.id}",
        )

    updates = payload.model_dump(mode="json", exclude_none=True)
    updates.pop("id", None)
    merged = {**existing.to_dict(), **updates, "id": payload.id}
    profile = AgentProfile.from_dict(merged)

    stored = await repository.upsert_agent_profile(profile.to_dict())
    registry.apply_override(stored)
    return profile.to_dict()


__all__ = [
    "UpdateAgentProfileRequest",
    "router",
]
