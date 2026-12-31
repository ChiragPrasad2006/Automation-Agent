"""Serializable agent state contract (Phase 1).

This module is the state contract a future LangGraph graph will wrap: every
field is JSON-serializable and the whole object round-trips through SQLite.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class RunStatus(str, Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class ToolCall(BaseModel):
    """A normalized tool call requested by the model."""

    id: str = ""
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ChatMessage(BaseModel):
    """Normalized chat message (OpenAI-style roles)."""

    role: str
    content: str = ""
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)


class StepRecord(BaseModel):
    """One orchestration step (model turn or tool execution)."""

    index: int
    kind: str  # "model" | "tool"
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    result: Any | None = None
    status: str = "ok"
    started_at: str = Field(default_factory=utc_now)
    finished_at: str | None = None


class PendingApproval(BaseModel):
    """Tool call awaiting user approval.

    ``preview`` carries the pre-approval payload (e.g. the unified diff of a
    pending edit or the exact command of a pending execution).  It is plain
    JSON so the whole state round-trips through SQLite and the UI can
    restore a pending approval after a reload.

    Phase 4: ``server_id`` and ``mcp_tool_name`` identify the MCP server
    that provides the tool, so the approval card can label the request.
    """

    tool_call: ToolCall
    tier: int
    requested_at: str = Field(default_factory=utc_now)
    preview: dict[str, Any] | None = None
    server_id: str | None = None
    mcp_tool_name: str | None = None


class AutomationContext(BaseModel):
    """Execution restrictions captured before a scheduled run starts."""

    policy: dict[str, Any]
    root: str
    priority: int
    harness_task_id: str = ""
    harness_run_all: bool = False
    allowed_tools: list[str] | None = None


class AgentState(BaseModel):
    """Serializable, SQLite-persisted state machine."""

    run_id: str = Field(default_factory=lambda: new_id("run"))
    session_id: str = ""
    profile_id: str = ""
    status: RunStatus = RunStatus.IDLE
    step: int = 0
    max_steps: int = 10
    context_limit: int = Field(default=0, ge=0)
    messages: list[ChatMessage] = Field(default_factory=list)
    steps: list[StepRecord] = Field(default_factory=list)
    pending_approval: PendingApproval | None = None
    pending_tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_counts: dict[str, int] = Field(default_factory=dict)
    error: str | None = None
    automation: AutomationContext | None = None
    deferred: bool = False
    # Phase 3 additions ------------------------------------------------
    # Session-sticky tool discovery.  Both lists are plain JSON arrays so
    # the whole state keeps round-tripping through SQLite unchanged.
    enabled_packs: list[str] = Field(default_factory=list)
    loaded_skills: list[str] = Field(default_factory=list)
    # When disabled, every registered tool is exposed (the Phase 1/2
    # behaviour) instead of only the enabled capability packs.
    dynamic_discovery_enabled: bool = True
    # Phase 7 — the workflow mode of the run.  ``single`` is the fast custom
    # orchestrator loop; ``multi_agent`` runs the LangGraph specialist graph.
    workflow_mode: str = "single"
    # Phase 7 — the persisted state of the LangGraph workflow (the plan and
    # the finished specialist results).  It is a plain JSON dict so the state
    # keeps round-tripping through SQLite unchanged.
    workflow_state: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)

    def touch(self) -> None:
        self.updated_at = utc_now()

    def record_tool_call(self, name: str, arguments: dict[str, Any]) -> int:
        """Count a (tool, args) pair for the loop detector."""
        serialized = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
        key = f"{name}:{serialized}"
        count = self.tool_call_counts.get(key, 0) + 1
        self.tool_call_counts[key] = count
        return count
