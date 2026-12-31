"""The automation REST API (Phase 6).

Routes
------
``GET    /api/automations/jobs``                     list every job
``POST   /api/automations/jobs``                     create a job
``GET    /api/automations/jobs/{job_id}``            one job
``PATCH  /api/automations/jobs/{job_id}``            update a job
``DELETE /api/automations/jobs/{job_id}``            delete a job
``POST   /api/automations/jobs/{job_id}/pause``      pause a job
``POST   /api/automations/jobs/{job_id}/resume``     resume a job
``POST   /api/automations/jobs/{job_id}/run-now``    run a job immediately
``GET    /api/automations/jobs/{job_id}/runs``       the run history of a job
``GET    /api/automations/runs/{run_id}``            one run
``POST   /api/automations/runs/{run_id}/cancel``     cancel a run
``GET    /api/automations/runs/{run_id}/artifacts``  the artifact of a run
``GET    /api/automations/notifications``            the notifications
``POST   /api/automations/notifications/{id}/ack``   acknowledge one
``GET    /api/automations/scheduler/status``         the scheduler status
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from backend.automation.models import JobPermissions, JobStatus, TriggerType
from backend.automation.scheduler import AutomationScheduler
from backend.api.deps import get_automation_scheduler
from backend.projects.git_manager import GitError, GitManager

router = APIRouter(prefix="/api/automations", tags=["automations"])


class CleanupWorktreeRequest(BaseModel):
    """The body of ``POST /api/automations/runs/{run_id}/cleanup-worktree``."""

    delete_branch: bool = Field(
        default=False,
        description="Also delete the agent/auto/<job>/<run> branch",
    )


class CreateJobRequest(BaseModel):
    """The body of ``POST /api/automations/jobs``."""

    name: str = Field(min_length=1, description="A human-readable job name")
    status: JobStatus = JobStatus.ACTIVE
    project_id: str = Field(default="", description="The workspace the job runs in")
    prompt: str = ""
    no_agent: StrictBool = False
    no_agent_gate_script: str = ""
    allow_memory: StrictBool = False
    expected_interval_minutes: float = Field(default=0, ge=0, allow_inf_nan=False)
    harness_task_id: str = ""
    profile_id: str = Field(default="", description="The model profile to use")
    trigger_type: TriggerType = Field(
        default=TriggerType.MANUAL, description="How the job is triggered"
    )
    trigger_config: dict[str, Any] = Field(
        default_factory=dict,
        description="Trigger settings: cron / seconds / path",
    )
    permissions: JobPermissions = Field(
        default_factory=JobPermissions, description="The least-privilege grants"
    )
    timeout_minutes: int = Field(default=30, ge=1, le=1440)
    max_retries: int = Field(default=0, ge=0, le=10)


class UpdateJobRequest(BaseModel):
    """The body of ``PATCH /api/automations/jobs/{job_id}``."""

    name: str | None = None
    project_id: str | None = None
    prompt: str | None = None
    no_agent: StrictBool | None = None
    no_agent_gate_script: str | None = None
    allow_memory: StrictBool | None = None
    expected_interval_minutes: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    harness_task_id: str | None = None
    profile_id: str | None = None
    trigger_type: TriggerType | None = None
    trigger_config: dict[str, Any] | None = None
    permissions: JobPermissions | None = None
    timeout_minutes: int | None = Field(default=None, ge=1, le=1440)
    max_retries: int | None = Field(default=None, ge=0, le=10)


@router.get("/jobs")
async def list_jobs(
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Every automation job."""
    jobs = await scheduler.list_jobs()
    return {"jobs": jobs, "count": len(jobs)}


@router.post("/jobs")
async def create_job(
    payload: CreateJobRequest,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Create an automation job."""
    if not (payload.prompt.strip() or payload.no_agent_gate_script or payload.harness_task_id):
        raise HTTPException(status_code=422, detail="A prompt, probe script or harness task is required")
    try:
        job = await scheduler.create_job(**payload.model_dump(mode="json"))
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return job


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """One automation job with its run history."""
    job = await scheduler.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Automation job not found")
    runs = await scheduler.repository.list_automation_runs(job_id, limit=20)
    return {"job": job, "runs": runs}


@router.patch("/jobs/{job_id}")
async def update_job(
    job_id: str,
    payload: UpdateJobRequest,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Update an automation job."""
    updates = payload.model_dump(mode="json", exclude_none=True)
    try:
        job = await scheduler.update_job(job_id, updates)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=404, detail="Automation job not found")
    return job


@router.delete("/jobs/{job_id}")
async def delete_job(
    job_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Delete an automation job."""
    deleted = await scheduler.delete_job(job_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Automation job not found")
    return {"deleted": True, "job_id": job_id}


@router.post("/jobs/{job_id}/pause")
async def pause_job(
    job_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Pause an automation job."""
    job = await scheduler.pause_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Automation job not found")
    return job


@router.post("/jobs/{job_id}/resume")
async def resume_job(
    job_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Resume a paused automation job."""
    if scheduler.emergency_stopped:
        raise HTTPException(status_code=409, detail="Automation scheduler is stopped")
    job = await scheduler.resume_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Automation job not found")
    return job


@router.post("/jobs/{job_id}/run-now")
async def run_job_now(
    job_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Run an automation job immediately."""
    if scheduler.emergency_stopped:
        raise HTTPException(status_code=409, detail="Automation scheduler is stopped")
    run = await scheduler.trigger_now(job_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Automation job not found")
    return run


@router.get("/jobs/{job_id}/runs")
async def list_job_runs(
    job_id: str,
    limit: int = 50,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """The run history of one automation job."""
    job = await scheduler.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Automation job not found")
    runs = await scheduler.repository.list_automation_runs(job_id, limit=limit)
    return {"job_id": job_id, "runs": runs, "count": len(runs)}


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """One automation run."""
    run = await scheduler.repository.get_automation_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    return run


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Cancel an in-flight automation run."""
    run = await scheduler.repository.get_automation_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    cancelled = await scheduler.cancel_run(run_id)
    updated = await scheduler.repository.get_automation_run(run_id)
    return {"cancelled": cancelled, "run": updated}


@router.get("/runs/{run_id}/artifacts")
async def get_run_artifacts(
    run_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """The execution artifact (summary, diff, logs) of one run."""
    run = await scheduler.repository.get_automation_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    artifact_path = str(run.get("artifact_path") or "")
    artifact: Any = None
    if artifact_path:
        path = Path(artifact_path)
        if path.exists():
            try:
                artifact = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise HTTPException(
                    status_code=500, detail=f"Could not read the artifact: {exc}"
                ) from exc
    return {
        "run_id": run_id,
        "artifact_path": artifact_path,
        "artifact": artifact,
        "summary": run.get("summary") or "",
        "diff": (artifact or {}).get("diff", "") if isinstance(artifact, dict) else "",
        "error": run.get("error") or "",
    }


@router.post("/runs/{run_id}/cleanup-worktree")
async def cleanup_worktree(
    run_id: str,
    payload: CleanupWorktreeRequest | None = None,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Remove the preserved worktree of a finished run (and optionally its branch).

    A write job keeps its worktree around so the user can inspect the diff.
    This endpoint removes it on request — the worktree directory *and* the
    ``agent/auto/<job>/<run>`` branch, when ``delete_branch`` is set.
    """
    run = await scheduler.repository.get_automation_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Automation run not found")

    worktree_path = str(run.get("worktree_path") or "")
    if not worktree_path:
        raise HTTPException(
            status_code=409,
            detail="This run has no worktree (read-only jobs and non-git projects do not use one)",
        )

    job_id = str(run.get("job_id") or "")
    job = await scheduler.repository.get_automation_job(job_id) if job_id else None
    project_id = str(run.get("project_id") or (job or {}).get("project_id") or "")
    project = await scheduler.repository.get_project(project_id) if project_id else None
    root = str((project or {}).get("root") or "")
    if not root:
        raise HTTPException(
            status_code=409,
            detail="The project of this run is not registered any more",
        )

    delete_branch = bool(payload.delete_branch) if payload else False
    branch = str(run.get("worktree_branch") or "")
    manager = GitManager(root)
    try:
        removed = manager.remove_worktree(worktree_path, delete_branch=delete_branch)
    except GitError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # ``remove_worktree`` returns False when the directory was already gone —
    # the cleanup still succeeds (the user asked for it to be gone).
    updated = await scheduler.repository.update_automation_run(
        run_id, {"worktree_path": "", "worktree_branch": ""}
    )
    if updated:
        await scheduler._emit_run_update(updated)
    return {
        "run_id": run_id,
        "removed": removed,
        "worktree_path": worktree_path,
        "branch": branch,
        "branch_deleted": delete_branch,
        "run": updated,
    }


@router.get("/notifications")
async def list_notifications(
    unread_only: bool = False,
    limit: int = 50,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """The notifications of the automation subsystem."""
    notifications = await scheduler.repository.list_notifications(
        unread_only=unread_only, limit=limit
    )
    unread = await scheduler.repository.list_notifications(unread_only=True, limit=200)
    return {
        "notifications": notifications,
        "count": len(notifications),
        "unread_count": len(unread),
    }


@router.post("/notifications/{notification_id}/ack")
async def acknowledge_notification(
    notification_id: str,
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """Acknowledge one notification."""
    notification = await scheduler.repository.get_notification(notification_id)
    if notification is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    await scheduler.repository.acknowledge_notification(notification_id)
    updated = await scheduler.repository.get_notification(notification_id)
    return {"acknowledged": True, "notification": updated}


@router.get("/scheduler/status")
async def scheduler_status(
    scheduler: AutomationScheduler = Depends(get_automation_scheduler),
) -> dict[str, Any]:
    """The scheduler status: queue depth and the active slots."""
    return await scheduler.status()


__all__ = [
    "CreateJobRequest",
    "UpdateJobRequest",
    "router",
]
