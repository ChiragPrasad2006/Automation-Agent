"""The project-memory schemas (Phase 7).

A *fact* is a durable statement about a codebase: an architectural rule, a
convention, a known issue or a decision.  Facts are **proposed** first and
only become *approved* after a human accepted them — a model can never
write a fact straight into the prompt.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel


class MemoryCategory(str, Enum):
    """The kind of fact."""

    ARCHITECTURE = "architecture"
    CONVENTION = "convention"
    KNOWN_ISSUE = "known_issue"
    DECISION = "decision"


class MemoryStatus(str, Enum):
    """The approval state of a fact."""

    APPROVED = "approved"
    PROPOSED = "proposed"


class MemoryFact(BaseModel):
    """One durable project fact."""

    id: str = ""
    project_id: str = ""
    category: MemoryCategory = MemoryCategory.ARCHITECTURE
    title: str = ""
    content: str = ""
    status: MemoryStatus = MemoryStatus.PROPOSED
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_row(cls, row: dict[str, Any] | None) -> "MemoryFact":
        """Build a fact from a database row."""
        data = dict(row or {})
        return cls(
            id=str(data.get("id") or ""),
            project_id=str(data.get("project_id") or ""),
            category=MemoryCategory(
                str(data.get("category") or MemoryCategory.ARCHITECTURE.value)
            ),
            title=str(data.get("title") or ""),
            content=str(data.get("content") or ""),
            status=MemoryStatus(str(data.get("status") or MemoryStatus.PROPOSED.value)),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )

    def to_pinned_block(self) -> dict[str, Any]:
        """The compact representation injected into the pinned context.

        Only the title and the content travel — the identifiers and the
        timestamps stay out of the prompt, because a timestamp in the
        pinned prefix would change it on every write.
        """
        return {
            "category": self.category.value,
            "title": self.title,
            "content": self.content,
        }


__all__ = [
    "MemoryCategory",
    "MemoryFact",
    "MemoryStatus",
]
