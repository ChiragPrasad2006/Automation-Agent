"""The multi-agent specialist layer (Phase 7).

The single-agent chat path stays on the fast custom orchestrator.  The
LangGraph workflow is **opt-in**: a run started with
``workflow_mode="multi_agent"`` delegates its subtasks to the configured
specialists instead.
"""

from __future__ import annotations

from backend.agents.models import (
    AgentProfile,
    SpecialistResult,
    SpecialistStatus,
    WorkflowMode,
    WorkflowRunState,
)
from backend.agents.registry import (
    AgentProfileRegistry,
    get_registry,
    load_profiles_from_file,
    set_registry,
)

__all__ = [
    "AgentProfile",
    "AgentProfileRegistry",
    "SpecialistResult",
    "SpecialistStatus",
    "WorkflowMode",
    "WorkflowRunState",
    "get_registry",
    "load_profiles_from_file",
    "set_registry",
]
