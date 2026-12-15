"""The multi-agent specialist schemas (Phase 7).

A *specialist* is a configured agent persona: a model profile, the capability
packs it may use and the role prompt that frames its work.  The profiles live
in ``config/agents.yaml`` and can be overridden at runtime through
``PATCH /api/agents/profiles``.

The workflow state (``WorkflowRunState``) is the LangGraph state object.  It
is a plain Pydantic model — no live objects — so it can be persisted in
``AgentState.workflow_state`` and round-trip through SQLite unchanged.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class WorkflowMode(str, Enum):
    """How a run is executed."""

    SINGLE = "single"
    MULTI_AGENT = "multi_agent"


class SpecialistStatus(str, Enum):
    """The outcome of one specialist delegation."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class AgentProfile(BaseModel):
    """One configurable specialist persona."""

    id: str
    label: str = ""
    #: The model profile the specialist runs on (a ``config/models.yaml`` id).
    profile_id: str = ""
    #: The capability packs the specialist may use.  The packs are resolved
    #: against the *session's* enabled packs, so a specialist never widens the
    #: tool surface the user granted.
    allowed_packs: list[str] = Field(default_factory=list)
    #: The role prompt injected as the specialist's system message.
    system_role_prompt: str = ""
    #: A disabled specialist is skipped by the workflow.
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AgentProfile":
        return cls(
            id=str(payload.get("id") or ""),
            label=str(payload.get("label") or payload.get("id") or ""),
            profile_id=str(payload.get("profile_id") or ""),
            allowed_packs=[str(p) for p in (payload.get("allowed_packs") or [])],
            system_role_prompt=str(payload.get("system_role_prompt") or ""),
            enabled=bool(payload.get("enabled", True)),
        )


class SpecialistResult(BaseModel):
    """What one specialist produced."""

    specialist_id: str
    profile_id: str = ""
    status: SpecialistStatus = SpecialistStatus.PENDING
    output: str = ""
    error: str = ""
    #: The tool calls the specialist made (names only — never arguments that
    #: could carry a secret).
    tool_calls: list[str] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class WorkflowRunState(BaseModel):
    """The LangGraph state of one multi-agent workflow.

    The state is JSON-serializable on purpose: it is stored in
    ``AgentState.workflow_state`` so a paused or failed workflow can be
    inspected after the fact.
    """

    #: The original user request.
    task: str = ""
    #: The plan the planner produced (a list of subtasks).
    plan: list[str] = Field(default_factory=list)
    #: The results of the finished specialists, keyed by specialist id.
    results: dict[str, SpecialistResult] = Field(default_factory=dict)
    #: The final synthesized answer.
    answer: str = ""
    #: The workflow mode the run was started with.
    workflow_mode: WorkflowMode = WorkflowMode.MULTI_AGENT
    #: The ids of the specialists that already ran.
    completed: list[str] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "WorkflowRunState":
        data = dict(payload or {})
        results = {
            str(key): SpecialistResult.model_validate(value)
            for key, value in (data.get("results") or {}).items()
        }
        return cls(
            task=str(data.get("task") or ""),
            plan=[str(item) for item in (data.get("plan") or [])],
            results=results,
            answer=str(data.get("answer") or ""),
            workflow_mode=WorkflowMode(
                str(data.get("workflow_mode") or WorkflowMode.MULTI_AGENT.value)
            ),
            completed=[str(item) for item in (data.get("completed") or [])],
        )


__all__ = [
    "AgentProfile",
    "SpecialistResult",
    "SpecialistStatus",
    "WorkflowMode",
    "WorkflowRunState",
]
