"""The project-memory tool pack (Phase 7).

Two tools are registered:

``memory.list_facts`` (Tier 0 — Auto)
    list the durable facts of the project.  Only the **approved** facts are
    listed by default, because those are the ones the agent may rely on.

``memory.propose_fact`` (Tier 1 — Requires Approval)
    propose a new durable fact.  The proposal is stored with the status
    ``proposed`` and is **not** injected into the context until a human
    approves it through the REST API.  The tool itself is approval-bound, so
    a model can never write a fact into the pinned prompt on its own.

The handlers are deliberately thin: they call the
:class:`~backend.memory.manager.ProjectMemoryManager`, which owns the
persistence and the approval gating.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from backend.memory.manager import ProjectMemoryManager
from backend.memory.models import MemoryCategory, MemoryStatus
from backend.security.policy import TIER_MODIFY, TIER_READ
from backend.tools.packs import PACK_CORE
from backend.tools.registry import TIER_APPROVAL, TIER_AUTO, ToolRegistry

MEMORY_TOOL_NAMES: tuple[str, ...] = (
    "memory.list_facts",
    "memory.propose_fact",
)


class ListFactsArgs(BaseModel):
    """The arguments of ``memory.list_facts``."""

    category: str = Field(
        default="", description="Only list facts of this category"
    )
    status: str = Field(
        default="approved",
        description=(
            "Only list facts with this status. 'approved' (the default) is the "
            "set the agent may rely on; 'proposed' lists the pending ones."
        ),
    )
    limit: int = Field(default=50, ge=1, le=200, description="How many facts to return")


class ProposeFactArgs(BaseModel):
    """The arguments of ``memory.propose_fact``."""

    title: str = Field(min_length=1, description="A short title of the fact")
    content: str = Field(min_length=1, description="The fact itself")
    category: str = Field(
        default="architecture",
        description="architecture | convention | known_issue | decision",
    )
    project_id: str = Field(
        default="", description="The project the fact belongs to (default: the active one)"
    )


def _manager(context: Any) -> ProjectMemoryManager | None:
    """The project-memory manager of the active context."""
    manager = getattr(context, "memory_manager", None)
    if manager is None:
        return None
    if isinstance(manager, ProjectMemoryManager):
        return manager
    return None


def _project_id(context: Any, explicit: str = "") -> str:
    """The project the fact belongs to."""
    if explicit:
        return explicit
    return str(getattr(context, "project_id", "") or "")


def register_memory_tools(
    registry: ToolRegistry,
    *,
    manager: ProjectMemoryManager | None = None,
) -> ToolRegistry:
    """Register the two project-memory tools on ``registry``."""
    fallback_manager = manager

    async def list_facts(
        category: str = "",
        status: str = "approved",
        limit: int = 50,
        context: Any = None,
    ) -> dict[str, Any]:
        """List the durable facts of the project."""
        active = _manager(context) or fallback_manager
        if active is None:
            return {"error": "The project memory is not available"}
        project_id = _project_id(context)
        facts = await active.list_facts(
            project_id,
            status=status,
            category=category,
            limit=limit,
        )
        return {
            "facts": [fact.to_dict() for fact in facts],
            "count": len(facts),
            "project_id": project_id,
        }

    async def propose_fact(
        title: str = "",
        content: str = "",
        category: str = "architecture",
        project_id: str = "",
        context: Any = None,
    ) -> dict[str, Any]:
        """Propose a durable project fact (it needs a human approval)."""
        active = _manager(context) or fallback_manager
        if active is None:
            return {"error": "The project memory is not available"}
        target_project = _project_id(context, project_id)
        fact = await active.propose(
            project_id=target_project,
            title=title,
            content=content,
            category=MemoryCategory(category),
            status=MemoryStatus.PROPOSED,
        )
        return {
            "action": "propose_fact",
            "fact": fact.to_dict(),
            "status": MemoryStatus.PROPOSED.value,
            "note": (
                "The fact is stored as 'proposed'. It is injected into the "
                "context only after a human approves it."
            ),
        }

    registry.register(
        name="memory.list_facts",
        description=(
            "List the durable facts of this project (architecture rules, "
            "conventions, known issues and decisions). Only the approved "
            "facts are listed by default."
        ),
        args_model=ListFactsArgs,
        handler=list_facts,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["memory", "read"],
        pack=PACK_CORE,
    )
    registry.register(
        name="memory.propose_fact",
        description=(
            "Propose a durable fact about this project. The proposal needs a "
            "human approval before it is injected into the context."
        ),
        args_model=ProposeFactArgs,
        handler=propose_fact,
        tier=TIER_APPROVAL,
        permission_tier=TIER_MODIFY,
        tags=["memory", "write"],
        pack=PACK_CORE,
    )
    return registry


__all__ = [
    "MEMORY_TOOL_NAMES",
    "ListFactsArgs",
    "ProposeFactArgs",
    "register_memory_tools",
]
