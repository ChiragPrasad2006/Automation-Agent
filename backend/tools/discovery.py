"""Discovery tools — the meta layer that makes tool discovery session-sticky.

Four Tier 0 (auto-execute) tools are exposed to the model:

* ``tools.list_packs``  — what capability packs exist and which are enabled
* ``tools.enable_pack`` — pin a pack for the rest of the session
* ``skills.search``     — find a skill by keyword or tag
* ``skills.load``       — pin a skill's instructions into the session

The handlers are **pure**: they compute the new state and return it in the
payload.  The orchestrator is the component that persists the change, emits
the WebSocket event and updates the pinned system prompt.  That keeps the
tool layer free of database access and makes the tools trivially testable.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from backend.skills.manager import SkillError, get_skill_manager
from backend.tools.packs import (
    PACK_META,
    enabled_pack_payload,
    get_pack,
    normalize_enabled_packs,
)
from backend.tools.registry import TIER_AUTO, ToolRegistry

DISCOVERY_TOOL_NAMES: tuple[str, ...] = (
    "tools.list_packs",
    "tools.enable_pack",
    "skills.search",
    "skills.load",
)


class EmptyArgs(BaseModel):
    """No arguments."""


class EnablePackArgs(BaseModel):
    pack_name: str = Field(min_length=1, description="Name of the capability pack to enable")


class SkillSearchArgs(BaseModel):
    query: str = Field(default="", description="Keywords or tags to search for")


class SkillLoadArgs(BaseModel):
    skill_name: str = Field(min_length=1, description="Name of the skill to load")


def _enabled_packs(context: Any) -> list[str]:
    packs = getattr(context, "enabled_packs", None) or []
    return normalize_enabled_packs(packs)


def _loaded_skills(context: Any) -> list[str]:
    skills = getattr(context, "loaded_skills", None) or []
    return sorted({str(skill) for skill in skills})


def _project_root(context: Any) -> str:
    return str(getattr(context, "project_root", "") or "")


def list_packs_payload(context: Any = None) -> dict[str, Any]:
    """The payload of ``tools.list_packs``."""
    enabled = _enabled_packs(context)
    packs = enabled_pack_payload(enabled)
    return {
        "packs": packs,
        "enabled_packs": enabled,
        "always_loaded": [pack["name"] for pack in packs if pack["always_loaded"]],
        "count": len(packs),
    }


def enable_pack_payload(pack_name: str, context: Any = None) -> dict[str, Any]:
    """The payload of ``tools.enable_pack``.

    Raises :class:`ValueError` when the pack is unknown or unavailable (an
    MCP pack whose server is disconnected).
    """
    pack = get_pack(pack_name)
    if pack is None:
        raise ValueError(f"Unknown capability pack: {pack_name!r}")
    if not pack.available:
        raise ValueError(
            f"Capability pack {pack.name!r} is unavailable — its MCP server is "
            "not connected"
        )
    enabled = _enabled_packs(context)
    if pack.name not in enabled:
        enabled = normalize_enabled_packs([*enabled, pack.name])
    return {
        "action": "enable_pack",
        "pack": pack.name,
        "description": pack.description,
        "tools": list(pack.tools),
        "enabled_packs": enabled,
        "already_enabled": pack.name in _enabled_packs(context),
    }


def search_skills_payload(query: str, context: Any = None) -> dict[str, Any]:
    """The payload of ``skills.search``."""
    manager = get_skill_manager()
    results = manager.search(query, _project_root(context))
    return {
        "query": query,
        "results": results,
        "count": len(results),
    }


def load_skill_payload(skill_name: str, context: Any = None) -> dict[str, Any]:
    """The payload of ``skills.load``.

    Raises :class:`ValueError` when the skill is unknown.
    """
    manager = get_skill_manager()
    try:
        document = manager.load(skill_name, _project_root(context))
    except SkillError as exc:
        raise ValueError(str(exc)) from exc
    loaded = _loaded_skills(context)
    already_loaded = document.name in loaded
    if not already_loaded:
        loaded = sorted({*loaded, document.name})
    return {
        "action": "load_skill",
        "skill": document.metadata.to_dict(),
        "summary": document.summary(),
        "instructions": document.instructions,
        "loaded_skills": loaded,
        "already_loaded": already_loaded,
    }


def register_discovery_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register the four discovery tools on ``registry``."""
    registry.register(
        name="tools.list_packs",
        description=(
            "List the available capability packs with their descriptions and "
            "tool names, and show which packs are enabled for this session."
        ),
        args_model=EmptyArgs,
        handler=list_packs_payload,
        tier=TIER_AUTO,
        tags=["meta", "discovery"],
        pack=PACK_META,
    )
    registry.register(
        name="tools.enable_pack",
        description=(
            "Enable a capability pack for the rest of this session. Its tools "
            "are included in the request from the next step onwards."
        ),
        args_model=EnablePackArgs,
        handler=enable_pack_payload,
        tier=TIER_AUTO,
        tags=["meta", "discovery"],
        pack=PACK_META,
    )
    registry.register(
        name="skills.search",
        description=(
            "Search the available global and project skills by keyword, name "
            "or tag."
        ),
        args_model=SkillSearchArgs,
        handler=search_skills_payload,
        tier=TIER_AUTO,
        tags=["meta", "skills"],
        pack=PACK_META,
    )
    registry.register(
        name="skills.load",
        description=(
            "Load a skill's instructions into this session. The instructions "
            "are pinned into the system prompt from the next step onwards."
        ),
        args_model=SkillLoadArgs,
        handler=load_skill_payload,
        tier=TIER_AUTO,
        tags=["meta", "skills"],
        pack=PACK_META,
    )
    return registry


__all__ = [
    "DISCOVERY_TOOL_NAMES",
    "EmptyArgs",
    "EnablePackArgs",
    "SkillLoadArgs",
    "SkillSearchArgs",
    "enable_pack_payload",
    "list_packs_payload",
    "load_skill_payload",
    "register_discovery_tools",
    "search_skills_payload",
]
