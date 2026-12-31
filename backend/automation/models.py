"""Pydantic models of the Phase 6 automation subsystem.

Every model is JSON-serializable so it can be stored in SQLite and sent over
the WebSocket without a custom encoder.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class TriggerType(str, Enum):
    """How an automation job is triggered."""

    CRON = "cron"
    INTERVAL = "interval"
    FILE_WATCH = "file_watch"
    MANUAL = "manual"


class JobStatus(str, Enum):
    """The lifecycle state of an automation job."""

    ACTIVE = "active"
    PAUSED = "paused"
    DISABLED = "disabled"


class AutomationRunStatus(str, Enum):
    """The lifecycle state of one automation run."""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    SILENT = "silent"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEFERRED = "deferred"


class JobPermissions(BaseModel):
    """The least-privilege permissions granted to a background job.

    The defaults are deliberately restrictive: a background job may read
    files but never write, execute or drive the desktop unless the user
    explicitly opted in.
    """

    read_files: bool = True
    write_files: bool = False
    execute_commands: bool = False
    desktop_control: bool = False
    use_worktree: bool = True


class AutomationJob(BaseModel):
    """One persisted automation job."""

    id: str
    name: str = ""
    project_id: str = ""
    prompt: str = ""
    profile_id: str = ""
    trigger_type: TriggerType = TriggerType.MANUAL
    trigger_config: dict[str, Any] = Field(default_factory=dict)
    status: JobStatus = JobStatus.ACTIVE
    permissions: JobPermissions = Field(default_factory=JobPermissions)
    timeout_minutes: int = 30
    max_retries: int = 0
    created_at: str = ""
    updated_at: str = ""
    last_run_at: str = ""
    no_agent: bool = False
    no_agent_gate_script: str = ""
    gate_sha256: str = ""
    allow_memory: bool = False
    expected_interval_minutes: float = Field(default=0, ge=0, allow_inf_nan=False)
    last_heartbeat_at: str = ""
    harness_task_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class AutomationRunRecord(BaseModel):
    """One persisted automation run."""

    id: str
    job_id: str = ""
    status: AutomationRunStatus = AutomationRunStatus.QUEUED
    session_id: str = ""
    project_id: str = ""
    profile_id: str = ""
    attempt: int = 0
    error: str = ""
    summary: str = ""
    artifact_path: str = ""
    worktree_path: str = ""
    worktree_branch: str = ""
    started_at: str = ""
    finished_at: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class NotificationRecord(BaseModel):
    """One persisted notification shown in the Automations panel."""

    id: str
    job_id: str = ""
    run_id: str = ""
    kind: str = "info"
    title: str = ""
    message: str = ""
    severity: str = "info"
    acknowledged: bool = False
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


__all__ = [
    "AutomationJob",
    "AutomationRunRecord",
    "AutomationRunStatus",
    "JobPermissions",
    "JobStatus",
    "NotificationRecord",
    "TriggerType",
]
