"""The automation tool pack (Phase 6).

Eight tools are registered under the capability pack ``PACK_AUTOMATION``:

* Tier 0 (Read / Auto): ``automation.list_jobs``,
  ``automation.get_job_status``, ``automation.get_execution_history`` and
  ``automation.get_artifacts``;
* Tier 2 (Mutate / Approval): ``automation.create_job``,
  ``automation.pause_job``, ``automation.resume_job`` and
  ``automation.cancel_job``.

The mutate tools are **approval-bound**: creating, pausing, resuming or
cancelling a background job always asks the user first, because a job runs
unattended.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.automation.models import JobPermissions, TriggerType
from backend.security.policy import TIER_EXECUTE, TIER_READ
from backend.tools.packs import (
    AUTOMATION_MUTATE_TOOL_NAMES,
    AUTOMATION_READ_TOOL_NAMES,
    PACK_AUTOMATION,
    register_automation_pack,
)
from backend.tools.registry import TIER_APPROVAL, TIER_AUTO, ToolRegistry


class EmptyArgs(BaseModel):
    """No arguments."""


class ListJobsArgs(BaseModel):
    """The arguments of ``automation.list_jobs``."""

    status: str = Field(default="", description="Only list jobs in this status")


class GetJobStatusArgs(BaseModel):
    """The arguments of ``automation.get_job_status``."""

    job_id: str = Field(min_length=1, description="The id of the automation job")


class GetExecutionHistoryArgs(BaseModel):
    """The arguments of ``automation.get_execution_history``."""

    job_id: str = Field(min_length=1, description="The id of the automation job")
    limit: int = Field(default=10, ge=1, le=100, description="How many runs to return")


class GetArtifactsArgs(BaseModel):
    """The arguments of ``automation.get_artifacts``."""

    run_id: str = Field(min_length=1, description="The id of the automation run")


class CreateJobArgs(BaseModel):
    """The arguments of ``automation.create_job``."""

    name: str = Field(min_length=1, description="A human-readable job name")
    project_id: str = Field(default="", description="The workspace the job runs in")
    prompt: str = Field(min_length=1, description="What the job should do")
    profile_id: str = Field(default="", description="The model profile to use")
    trigger_type: TriggerType = Field(
        default=TriggerType.MANUAL, description="How the job is triggered"
    )
    cron: str = Field(default="", description="A cron expression (trigger_type=cron)")
    interval_seconds: int = Field(
        default=0, ge=0, description="The interval in seconds (trigger_type=interval)"
    )
    watch_path: str = Field(
        default="", description="The folder to watch (trigger_type=file_watch)"
    )
    read_files: bool = Field(default=True, description="Allow the job to read files")
    write_files: bool = Field(
        default=False, description="Allow the job to write files (inside a worktree)"
    )
    execute_commands: bool = Field(
        default=False, description="Allow the job to run commands"
    )
    desktop_control: bool = Field(
        default=False, description="Allow the job to control the desktop"
    )
    use_worktree: bool = Field(
        default=True, description="Run write jobs inside an isolated git worktree"
    )
    timeout_minutes: int = Field(default=30, ge=1, le=1440)
    max_retries: int = Field(default=0, ge=0, le=10)


class PauseJobArgs(BaseModel):
    """The arguments of ``automation.pause_job``."""

    job_id: str = Field(min_length=1)


class ResumeJobArgs(BaseModel):
    """The arguments of ``automation.resume_job``."""

    job_id: str = Field(min_length=1)


class CancelJobArgs(BaseModel):
    """The arguments of ``automation.cancel_job``."""

    job_id: str = Field(min_length=1, description="The job whose run is cancelled")
    run_id: str = Field(default="", description="A specific run (default: the latest)")


def _scheduler(context: Any) -> Any:
    """The automation scheduler of the active context (or ``None``)."""
    scheduler = getattr(context, "automation_scheduler", None)
    if scheduler is not None:
        return scheduler
    return getattr(context, "scheduler", None)


def _trigger_config(args: CreateJobArgs) -> dict[str, Any]:
    """Build the trigger configuration of a new job."""
    config: dict[str, Any] = {}
    if args.trigger_type is TriggerType.CRON:
        config["cron"] = args.cron
    elif args.trigger_type is TriggerType.INTERVAL:
        config["seconds"] = int(args.interval_seconds)
    elif args.trigger_type is TriggerType.FILE_WATCH:
        config["path"] = args.watch_path
    return config


def register_automation_tools(
    registry: ToolRegistry,
    *,
    publish_pack: bool = False,
) -> ToolRegistry:
    """Register the eight automation tools under ``PACK_AUTOMATION``."""
    if publish_pack:
        register_automation_pack(available=True)

    # ------------------------------------------------------- Tier 0: read only
    async def list_jobs(
        status: str = "", context: Any = None
    ) -> dict[str, Any]:
        """List the automation jobs."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        jobs = await scheduler.list_jobs()
        if status:
            jobs = [job for job in jobs if job.get("status") == status]
        return {"jobs": jobs, "count": len(jobs)}

    async def get_job_status(job_id: str, context: Any = None) -> dict[str, Any]:
        """Return one automation job with its latest runs."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        job = await scheduler.get_job(job_id)
        if job is None:
            return {"error": f"Unknown automation job: {job_id}"}
        runs = await scheduler.repository.list_automation_runs(job_id, limit=10)
        return {"job": job, "runs": runs, "run_count": len(runs)}

    async def get_execution_history(
        job_id: str, limit: int = 10, context: Any = None
    ) -> dict[str, Any]:
        """Return the execution history of one automation job."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        runs = await scheduler.repository.list_automation_runs(job_id, limit=limit)
        return {"job_id": job_id, "runs": runs, "count": len(runs)}

    async def get_artifacts(run_id: str, context: Any = None) -> dict[str, Any]:
        """Return the artifact of one automation run."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        run = await scheduler.repository.get_automation_run(run_id)
        if run is None:
            return {"error": f"Unknown automation run: {run_id}"}
        artifact_path = str(run.get("artifact_path") or "")
        artifact: Any = None
        if artifact_path:
            path = Path(artifact_path)
            if path.exists():
                try:
                    artifact = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    artifact = {"error": f"Could not read the artifact: {exc}"}
        return {
            "run": run,
            "artifact_path": artifact_path,
            "artifact": artifact,
        }

    # ----------------------------------------------- Tier 2: mutate (approval)
    async def create_job(
        name: str = "",
        project_id: str = "",
        prompt: str = "",
        profile_id: str = "",
        trigger_type: TriggerType = TriggerType.MANUAL,
        cron: str = "",
        interval_seconds: int = 0,
        watch_path: str = "",
        read_files: bool = True,
        write_files: bool = False,
        execute_commands: bool = False,
        desktop_control: bool = False,
        use_worktree: bool = True,
        timeout_minutes: int = 30,
        max_retries: int = 0,
        context: Any = None,
    ) -> dict[str, Any]:
        """Create a background automation job."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        args = CreateJobArgs(
            name=name,
            project_id=project_id,
            prompt=prompt,
            profile_id=profile_id,
            trigger_type=trigger_type,
            cron=cron,
            interval_seconds=interval_seconds,
            watch_path=watch_path,
            read_files=read_files,
            write_files=write_files,
            execute_commands=execute_commands,
            desktop_control=desktop_control,
            use_worktree=use_worktree,
            timeout_minutes=timeout_minutes,
            max_retries=max_retries,
        )
        job = await scheduler.create_job(
            name=args.name,
            project_id=args.project_id,
            prompt=args.prompt,
            profile_id=args.profile_id,
            trigger_type=args.trigger_type,
            trigger_config=_trigger_config(args),
            permissions=JobPermissions(
                read_files=args.read_files,
                write_files=args.write_files,
                execute_commands=args.execute_commands,
                desktop_control=args.desktop_control,
                use_worktree=args.use_worktree,
            ),
            timeout_minutes=args.timeout_minutes,
            max_retries=args.max_retries,
        )
        return {"job": job, "created": True}

    async def pause_job(job_id: str, context: Any = None) -> dict[str, Any]:
        """Pause a background automation job."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        job = await scheduler.pause_job(job_id)
        if job is None:
            return {"error": f"Unknown automation job: {job_id}"}
        return {"job": job, "paused": True}

    async def resume_job(job_id: str, context: Any = None) -> dict[str, Any]:
        """Resume a paused background automation job."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        job = await scheduler.resume_job(job_id)
        if job is None:
            return {"error": f"Unknown automation job: {job_id}"}
        return {"job": job, "resumed": True}

    async def cancel_job(
        job_id: str, run_id: str = "", context: Any = None
    ) -> dict[str, Any]:
        """Cancel the in-flight run of a background automation job."""
        scheduler = _scheduler(context)
        if scheduler is None:
            return {"error": "The automation subsystem is not available"}
        target = run_id
        if not target:
            runs = await scheduler.repository.list_automation_runs(job_id, limit=1)
            if runs:
                target = str(runs[0].get("id") or "")
        if not target:
            return {"error": f"No run to cancel for job {job_id}"}
        cancelled = await scheduler.cancel_run(target)
        return {"job_id": job_id, "run_id": target, "cancelled": cancelled}

    # Registrations -------------------------------------------------------
    read_specs = [
        (
            "automation.list_jobs",
            "List the background automation jobs with their trigger, status and permissions.",
            ListJobsArgs,
            list_jobs,
        ),
        (
            "automation.get_job_status",
            "Return one automation job with its latest runs.",
            GetJobStatusArgs,
            get_job_status,
        ),
        (
            "automation.get_execution_history",
            "Return the execution history (runs) of one automation job.",
            GetExecutionHistoryArgs,
            get_execution_history,
        ),
        (
            "automation.get_artifacts",
            "Return the execution artifact (summary, diff and tool logs) of one run.",
            GetArtifactsArgs,
            get_artifacts,
        ),
    ]
    for name, desc, model, handler in read_specs:
        registry.register(
            name=name,
            description=desc,
            args_model=model,
            handler=handler,
            tier=TIER_AUTO,
            permission_tier=TIER_READ,
            tags=["automation", "read"],
            pack=PACK_AUTOMATION,
        )

    mutate_specs = [
        (
            "automation.create_job",
            (
                "Create a background automation job (cron, interval, file watch or "
                "manual). The job runs unattended with least-privilege permissions."
            ),
            CreateJobArgs,
            create_job,
        ),
        (
            "automation.pause_job",
            "Pause a background automation job so its trigger no longer fires.",
            PauseJobArgs,
            pause_job,
        ),
        (
            "automation.resume_job",
            "Resume a paused background automation job.",
            ResumeJobArgs,
            resume_job,
        ),
        (
            "automation.cancel_job",
            "Cancel the in-flight run of a background automation job.",
            CancelJobArgs,
            cancel_job,
        ),
    ]
    for name, desc, model, handler in mutate_specs:
        registry.register(
            name=name,
            description=desc,
            args_model=model,
            handler=handler,
            tier=TIER_APPROVAL,
            permission_tier=TIER_EXECUTE,
            tags=["automation", "mutate"],
            pack=PACK_AUTOMATION,
        )

    return registry


__all__ = [
    "AUTOMATION_MUTATE_TOOL_NAMES",
    "AUTOMATION_READ_TOOL_NAMES",
    "CancelJobArgs",
    "CreateJobArgs",
    "EmptyArgs",
    "GetArtifactsArgs",
    "GetExecutionHistoryArgs",
    "GetJobStatusArgs",
    "ListJobsArgs",
    "PauseJobArgs",
    "ResumeJobArgs",
    "register_automation_tools",
]
