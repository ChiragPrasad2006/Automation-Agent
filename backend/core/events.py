"""Typed WebSocket event schemas.

Every message on the wire is ``{"type", "run_id", "timestamp", "payload"}``.
"""

from __future__ import annotations

import asyncio
import logging
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from backend.core.state import utc_now

logger = logging.getLogger(__name__)


class EventType(str, Enum):
    RUN_STARTED = "run.started"
    STEP_STARTED = "step.started"
    REASONING_DELTA = "reasoning.delta"
    TOKEN_DELTA = "token.delta"
    TOOL_PROPOSED = "tool.proposed"
    APPROVAL_REQUIRED = "approval.required"
    TOOL_EXECUTED = "tool.executed"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    VRAM_UPDATE = "vram.update"
    RUN_CANCELLED = "run.cancelled"
    RUN_RESUMED = "run.resumed"
    CHECKPOINT_CREATED = "checkpoint.created"
    PACK_ENABLED = "pack.enabled"
    SKILL_LOADED = "skill.loaded"
    # Phase 4 — the lifecycle of an MCP server (connect / disconnect / error).
    MCP_SERVER_STATUS = "mcp.server_status"
    # Phase 5 — isolated desktop controller lifecycle (stopped/starting/running/killed/error).
    DESKTOP_STATUS = "desktop.status"
    # Phase 6 — the automation subsystem.
    AUTOMATION_JOB_STATUS = "automation.job_status"
    AUTOMATION_RUN_UPDATE = "automation.run_update"
    AUTOMATION_NOTIFICATION = "automation.notification"
    # Phase 7 — the multi-agent specialist workflow.
    AGENT_WORKFLOW_STARTED = "agent.workflow_started"
    AGENT_SPECIALIST_STARTED = "agent.specialist_started"
    AGENT_SPECIALIST_COMPLETED = "agent.specialist_completed"
    AGENT_WORKFLOW_COMPLETED = "agent.workflow_completed"


class AgentEvent(BaseModel):
    """A single structured event pushed to the frontend."""

    type: EventType
    run_id: str
    timestamp: str = Field(default_factory=utc_now)
    payload: dict[str, Any] = Field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.type.value,
            "run_id": self.run_id,
            "timestamp": self.timestamp,
            "payload": self.payload,
        }


def make_event(event_type: EventType, run_id: str, **payload: Any) -> AgentEvent:
    return AgentEvent(type=event_type, run_id=run_id, payload=payload)


class EventBus:
    """In-process fan-out of events to the WebSocket subscribers of a session.

    Each subscriber owns a bounded queue; slow clients are dropped rather than
    allowed to block the orchestrator.
    """

    def __init__(self, max_queue: int = 1000) -> None:
        self.max_queue = max_queue
        self._subscribers: dict[str, list[asyncio.Queue[AgentEvent]]] = {}

    def subscribe(self, session_id: str) -> asyncio.Queue[AgentEvent]:
        queue: asyncio.Queue[AgentEvent] = asyncio.Queue(maxsize=self.max_queue)
        self._subscribers.setdefault(session_id, []).append(queue)
        return queue

    def unsubscribe(self, session_id: str, queue: asyncio.Queue[AgentEvent]) -> None:
        queues = self._subscribers.get(session_id)
        if not queues:
            return
        if queue in queues:
            queues.remove(queue)
        if not queues:
            self._subscribers.pop(session_id, None)

    def session_ids(self) -> list[str]:
        """Sessions that currently have at least one subscriber."""
        return list(self._subscribers)

    async def publish(self, session_id: str, event: AgentEvent) -> None:
        for queue in list(self._subscribers.get(session_id, [])):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning("Dropping event for slow subscriber on session %s", session_id)
