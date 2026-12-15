"""The project-memory manager (Phase 7).

The manager owns the durable facts of a project:

* a fact is **proposed** first (``memory.propose_fact`` is a Tier 1 tool,
  so the run pauses for the user before the proposal is even written);
* only an **approved** fact is injected into the pinned context section;
* the injected block is sorted by ``(category, id)``, so the same set of
  approved facts always renders the same bytes and the KV-cache prefix
  stays reusable.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Sequence

from backend.core.state import new_id, utc_now
from backend.memory.models import MemoryCategory, MemoryFact, MemoryStatus
from backend.storage.repository import Repository

logger = logging.getLogger(__name__)


def _category_value(category: MemoryCategory | str) -> str:
    """The string value of a category (an enum member or a plain string)."""
    if isinstance(category, MemoryCategory):
        return category.value
    return MemoryCategory(str(category)).value


def _status_value(status: MemoryStatus | str) -> str:
    """The string value of a status (an enum member or a plain string)."""
    if isinstance(status, MemoryStatus):
        return status.value
    return MemoryStatus(str(status)).value


class ProjectMemoryManager:
    """CRUD + approval over the ``project_memory`` table."""

    def __init__(self, repository: Repository) -> None:
        self.repository = repository

    # ------------------------------------------------------------------ write
    async def propose(
        self,
        *,
        project_id: str,
        title: str,
        content: str,
        category: MemoryCategory | str = MemoryCategory.ARCHITECTURE,
        status: MemoryStatus | str = MemoryStatus.PROPOSED,
    ) -> MemoryFact:
        """Store one fact (proposed by default)."""
        fact = await self.repository.create_memory_fact(
            {
                "id": new_id("mem"),
                "project_id": str(project_id or ""),
                "category": _category_value(category),
                "title": str(title or ""),
                "content": str(content or ""),
                "status": _status_value(status),
            }
        )
        return MemoryFact.from_row(fact)

    async def update(
        self, fact_id: str, updates: dict[str, Any]
    ) -> MemoryFact | None:
        """Patch one fact."""
        payload = dict(updates or {})
        if "category" in payload and payload["category"] is not None:
            payload["category"] = _category_value(payload["category"])
        if "status" in payload and payload["status"] is not None:
            payload["status"] = _status_value(payload["status"])
        row = await self.repository.update_memory_fact(fact_id, payload)
        return MemoryFact.from_row(row) if row else None

    async def delete(self, fact_id: str) -> bool:
        """Delete one fact."""
        return await self.repository.delete_memory_fact(fact_id)

    # ------------------------------------------------------------------- read
    async def list_facts(
        self,
        project_id: str = "",
        *,
        status: MemoryStatus | str = "",
        category: MemoryCategory | str = "",
        limit: int = 200,
    ) -> list[MemoryFact]:
        """The facts of a project, sorted by ``(category, id)``."""
        rows = await self.repository.list_memory_facts(
            project_id,
            status=_status_value(status) if status else "",
            category=_category_value(category) if category else "",
            limit=limit,
        )
        return [MemoryFact.from_row(row) for row in rows]

    async def get(self, fact_id: str) -> MemoryFact | None:
        """One fact."""
        row = await self.repository.get_memory_fact(fact_id)
        return MemoryFact.from_row(row) if row else None

    async def approved(self, project_id: str) -> list[MemoryFact]:
        """The approved facts of a project (the injected set)."""
        return await self.list_facts(
            project_id, status=MemoryStatus.APPROVED, limit=1000
        )

    # ---------------------------------------------------------------- approval
    async def approve(self, fact_id: str) -> MemoryFact | None:
        """Approve one proposed fact."""
        return await self.update(fact_id, {"status": MemoryStatus.APPROVED.value})

    async def reject(self, fact_id: str) -> MemoryFact | None:
        """Reject one proposed fact (it leaves the injected set)."""
        return await self.update(fact_id, {"status": MemoryStatus.PROPOSED.value})

    # ----------------------------------------------------------------- pinning
    @staticmethod
    def pinned_block(facts: Iterable[MemoryFact]) -> list[dict[str, Any]]:
        """The deterministic pinned block of the approved facts.

        The facts are sorted by ``(category, id)`` — the same set always
        renders the same block, so the prefix never jitters.
        """
        ordered: Sequence[MemoryFact] = sorted(
            facts, key=lambda fact: (fact.category.value, fact.id)
        )
        return [fact.to_pinned_block() for fact in ordered]


#: The process-wide manager used by the tool layer.
_manager: ProjectMemoryManager | None = None


def get_memory_manager(repository: Repository) -> ProjectMemoryManager:
    """The project-memory manager of a repository."""
    global _manager
    if _manager is None:
        _manager = ProjectMemoryManager(repository)
    return _manager


def set_memory_manager(manager: ProjectMemoryManager | None) -> None:
    """Replace the process-wide manager (used by the tests)."""
    global _manager
    _manager = manager


__all__ = [
    "ProjectMemoryManager",
    "get_memory_manager",
    "set_memory_manager",
]

_ = utc_now
