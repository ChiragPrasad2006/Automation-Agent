"""The persistent project-memory layer (Phase 7)."""

from __future__ import annotations

from backend.memory.manager import (
    ProjectMemoryManager,
    get_memory_manager,
    set_memory_manager,
)
from backend.memory.models import MemoryCategory, MemoryFact, MemoryStatus

__all__ = [
    "MemoryCategory",
    "MemoryFact",
    "MemoryStatus",
    "ProjectMemoryManager",
    "get_memory_manager",
    "set_memory_manager",
]
