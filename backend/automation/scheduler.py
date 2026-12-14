"""The persistent automation scheduler (Phase 6).

The scheduler is backed by :class:`apscheduler.AsyncIOScheduler` and hydrated
from SQLite when the backend boots, so a restart never loses a job.  It
supports four trigger types:

``cron``
    a five-field cron expression (``minute hour day month weekday``);
``interval``
    a fixed number of seconds;
``manual``
    the job only runs when the user presses *Run Now*;
``file_watch``
    a debounced ``watchdog`` observer on a folder (the workspace guard's
    ignore and secret rules are honoured).

Every lifecycle change emits a typed WebSocket event:
``automation.job_status``, ``automation.run_update`` and
``automation.notification``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Callable

from backend.automation.models import (
    AutomationJob,
    AutomationRunRecord,
    AutomationRunStatus,
    JobPermissions,
    JobStatus,
    NotificationRecord,
    TriggerType,
)
from backend.automation.worker import AutomationWorker
from backend.core.events import AgentEvent, EventBus, EventType
from backend.core.state import new_id, utc_now
from backend.storage.repository import Repository

logger = logging.getLogger(__name__)

#: The session id the automation events are published to.
AUTOMATION_SESSION_ID = "automation"


class AutomationScheduler:
    """Owns the automation jobs, their triggers and their runs."""

    def __init__(
        self,
        *,
        repository: Repository,
        worker: AutomationWorker,
        event_bus: EventBus | None = None,
        scheduler: Any = None,
        debounce_seconds: float = 2.0,
    ) -> None:
        self.repository = repository
        self.worker = worker
        self.event_bus = event_bus or EventBus()
        self.debounce_seconds = float(debounce_seconds)
        self._scheduler = scheduler
        self._started = False
        self._jobs: dict[str, dict[str, Any]] = {}
        self._run_tasks: dict[str, asyncio.Task[AutomationRunRecord]] = {}
        self._watchers: dict[str, Any] = {}
        self._watch_events: dict[str, float] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        # The worker raises the notifications — the scheduler publishes them.
        if getattr(worker, "on_notification", None) is None:
            worker.on_notification = self.publish_notification

    # ------------------------------------------------------------------ events
    async def _publish(self, event_type: EventType, payload: dict[str, Any]) -> None:
        """Publish one typed automation event."""
        event = AgentEvent(
            type=event_type,
            run_id=str(payload.get("run_id") or ""),
            payload=dict(payload),
        )
        targets = set(self.event_bus.session_ids()) | {AUTOMATION_SESSION_ID}
        for session_id in targets:
            await self.event_bus.publish(session_id, event)

    async def _emit_job_status(self, job: dict[str, Any]) -> None:
        await self._publish(
            EventType.AUTOMATION_JOB_STATUS, {"job": job, "job_id": job.get("id", "")}
        )

    async def _emit_run_update(self, run: dict[str, Any]) -> None:
        await self._publish(
            EventType.AUTOMATION_RUN_UPDATE, {"run": run, "run_id": run.get("id", "")}
        )

    async def _emit_notification(self, notification: dict[str, Any]) -> None:
        await self._publish(
            EventType.AUTOMATION_NOTIFICATION,
            {"notification": notification, "notification_id": notification.get("id", "")},
        )

    # -------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        """Start the scheduler and hydrate the jobs from SQLite."""
        self._loop = asyncio.get_running_loop()
        if self._started:
            return
        if self._scheduler is None:
            from apscheduler.schedulers.asyncio import AsyncIOScheduler

            self._scheduler = AsyncIOScheduler(timezone="UTC")
        if not getattr(self._scheduler, "running", False):
            self._scheduler.start()
        self._started = True
        await self.hydrate()
        logger.info("Automation scheduler started")

    async def shutdown(self) -> None:
        """Stop the scheduler, the watchers and the in-flight runs."""
        self._started = False
        for task in list(self._run_tasks.values()):
            if not task.done():
                task.cancel()
        self._run_tasks.clear()
        for watcher in list(self._watchers.values()):
            try:
                watcher.stop()
                watcher.join(timeout=2.0)
            except Exception as exc:  # noqa: BLE001 - shutdown must never fail
                logger.debug("Could not stop a file watcher: %s", exc)
        self._watchers.clear()
        if self._scheduler is not None and getattr(self._scheduler, "running", False):
            try:
                self._scheduler.shutdown(wait=False)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not shut down the APScheduler: %s", exc)

    async def hydrate(self) -> list[dict[str, Any]]:
        """Load every persisted job and (re)arm its trigger."""
        jobs = await self.repository.list_automation_jobs()
        self._jobs = {job["id"]: job for job in jobs}
        for job in jobs:
            await self._arm(job)
        return jobs

    # ------------------------------------------------------------------- CRUD
    async def create_job(
        self,
        *,
        name: str = "",
        project_id: str = "",
        prompt: str = "",
        profile_id: str = "",
        trigger_type: TriggerType | str = TriggerType.MANUAL,
        trigger_config: dict[str, Any] | None = None,
        permissions: JobPermissions | dict[str, Any] | None = None,
        timeout_minutes: int = 30,
        max_retries: int = 0,
        status: JobStatus | str = JobStatus.ACTIVE,
    ) -> dict[str, Any]:
        """Create a job and arm its trigger."""
        if isinstance(permissions, JobPermissions):
            permission_payload = permissions.model_dump(mode="json")
        else:
            permission_payload = dict(permissions or {})

        job = await self.repository.create_automation_job(
            {
                "id": new_id("job"),
                "name": name,
                "project_id": project_id,
                "prompt": prompt,
                "profile_id": profile_id,
                "trigger_type": TriggerType(trigger_type).value,
                "trigger_config": dict(trigger_config or {}),
                "status": JobStatus(status).value,
                "permissions": permission_payload,
                "timeout_minutes": int(timeout_minutes),
                "max_retries": int(max_retries),
            }
        )
        self._jobs[job["id"]] = job
        await self._arm(job)
        await self._emit_job_status(job)
        return job

    async def update_job(
        self, job_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Patch a job and re-arm its trigger."""
        payload = dict(updates or {})
        if "permissions" in payload and payload["permissions"] is not None:
            permissions = payload["permissions"]
            if isinstance(permissions, JobPermissions):
                payload["permissions"] = permissions.model_dump(mode="json")
        if "trigger_type" in payload and payload["trigger_type"] is not None:
            payload["trigger_type"] = TriggerType(payload["trigger_type"]).value
        if "status" in payload and payload["status"] is not None:
            payload["status"] = JobStatus(payload["status"]).value

        job = await self.repository.update_automation_job(job_id, payload)
        if job is None:
            return None
        self._jobs[job["id"]] = job
        await self._disarm(job_id)
        await self._arm(job)
        await self._emit_job_status(job)
        return job

    async def delete_job(self, job_id: str) -> bool:
        """Delete a job and disarm its trigger."""
        await self._disarm(job_id)
        self._jobs.pop(job_id, None)
        deleted = await self.repository.delete_automation_job(job_id)
        await self._publish(
            EventType.AUTOMATION_JOB_STATUS,
            {"job": {"id": job_id, "status": "deleted"}, "job_id": job_id},
        )
        return deleted

    async def pause_job(self, job_id: str) -> dict[str, Any] | None:
        """Pause a job (its trigger is disarmed)."""
        job = await self.repository.update_automation_job(
            job_id, {"status": JobStatus.PAUSED.value}
        )
        if job is None:
            return None
        self._jobs[job_id] = job
        await self._disarm(job_id)
        await self._emit_job_status(job)
        return job

    async def resume_job(self, job_id: str) -> dict[str, Any] | None:
        """Resume a paused job (its trigger is armed again)."""
        job = await self.repository.update_automation_job(
            job_id, {"status": JobStatus.ACTIVE.value}
        )
        if job is None:
            return None
        self._jobs[job_id] = job
        await self._arm(job)
        await self._emit_job_status(job)
        return job

    async def list_jobs(self) -> list[dict[str, Any]]:
        """Every persisted job."""
        return await self.repository.list_automation_jobs()

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        """One persisted job."""
        return await self.repository.get_automation_job(job_id)

    # ------------------------------------------------------------------ runs
    async def trigger_now(self, job_id: str) -> dict[str, Any] | None:
        """Run a job immediately, whatever its trigger is."""
        job = await self.repository.get_automation_job(job_id)
        if job is None:
            return None
        return await self._start_run(job)

    async def cancel_run(self, run_id: str) -> bool:
        """Cancel an in-flight run."""
        task = self._run_tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._run_tasks.pop(run_id, None)
            await self.repository.update_automation_run(
                run_id,
                {
                    "status": AutomationRunStatus.CANCELLED.value,
                    "finished_at": utc_now(),
                },
            )
            run = await self.repository.get_automation_run(run_id)
            if run:
                await self._emit_run_update(run)
            return True

        run = await self.repository.get_automation_run(run_id)
        if run is None:
            return False
        if run.get("status") in {
            AutomationRunStatus.QUEUED.value,
            AutomationRunStatus.RUNNING.value,
            AutomationRunStatus.WAITING_APPROVAL.value,
        }:
            session_id = str(run.get("session_id") or "")
            if session_id:
                agent_state = await self.repository.get_agent_state_for_session(session_id)
                if agent_state is not None:
                    try:
                        await self.worker.orchestrator.cancel(agent_state.run_id)
                    except KeyError:
                        pass
            await self.repository.update_automation_run(
                run_id,
                {
                    "status": AutomationRunStatus.CANCELLED.value,
                    "finished_at": utc_now(),
                },
            )
            updated = await self.repository.get_automation_run(run_id)
            if updated:
                await self._emit_run_update(updated)
            return True
        return False

    async def _start_run(
        self, job: dict[str, Any], *, attempt: int = 0
    ) -> dict[str, Any]:
        """Start one run of a job in the background."""
        model = AutomationJob.model_validate(job)
        run_id = new_id("arun")
        run = await self.repository.create_automation_run(
            {
                "id": run_id,
                "job_id": model.id,
                "status": AutomationRunStatus.QUEUED.value,
                "project_id": model.project_id,
                "profile_id": model.profile_id,
                "attempt": attempt,
                "started_at": utc_now(),
            }
        )
        await self._emit_run_update(run)
        task = asyncio.create_task(self._execute(model, run_id, attempt))
        self._run_tasks[run_id] = task
        task.add_done_callback(lambda _t: self._run_tasks.pop(run_id, None))
        return run

    async def _execute(
        self, job: AutomationJob, run_id: str, attempt: int
    ) -> AutomationRunRecord:
        """Execute one run and emit its updates (with retries)."""
        try:
            record = await self.worker.execute(job, run_id=run_id, attempt=attempt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed job must not kill the scheduler
            logger.exception("Automation run %s failed", run_id)
            failed = await self.repository.update_automation_run(
                run_id,
                {
                    "status": AutomationRunStatus.FAILED.value,
                    "error": str(exc),
                    "finished_at": utc_now(),
                },
            )
            record = AutomationRunRecord.model_validate(
                failed or {"id": run_id, "job_id": job.id}
            )

        if record.status is AutomationRunStatus.FAILED and attempt < job.max_retries:
            failed_payload = await self.repository.get_automation_run(record.id)
            if failed_payload:
                await self._emit_run_update(failed_payload)
            await asyncio.sleep(self.worker.retry_backoff_seconds * (attempt + 1))
            return await self._execute(job, new_id("arun"), attempt + 1)

        payload = await self.repository.get_automation_run(record.id)
        if payload:
            await self._emit_run_update(payload)
        return record

    async def publish_notification(self, notification: dict[str, Any]) -> None:
        """Publish a notification raised by the worker."""
        await self._emit_notification(notification)

    async def create_notification(
        self,
        *,
        job_id: str = "",
        run_id: str = "",
        kind: str = "info",
        severity: str = "info",
        title: str = "",
        message: str = "",
    ) -> dict[str, Any]:
        """Persist and publish one notification."""
        notification = await self.repository.create_notification(
            {
                "id": new_id("note"),
                "job_id": job_id,
                "run_id": run_id,
                "kind": kind,
                "severity": severity,
                "title": title,
                "message": message,
                "created_at": utc_now(),
            }
        )
        await self._emit_notification(notification)
        return notification

    # ---------------------------------------------------------------- triggers
    def _scheduler_id(self, job_id: str) -> str:
        return f"automation:{job_id}"

    async def _arm(self, job: dict[str, Any]) -> None:
        """Arm the trigger of a job."""
        if job.get("status") != JobStatus.ACTIVE.value:
            return
        trigger_type = str(job.get("trigger_type") or TriggerType.MANUAL.value)
        config = dict(job.get("trigger_config") or {})

        if trigger_type == TriggerType.CRON.value:
            expression = str(config.get("cron") or config.get("expression") or "").strip()
            if not expression:
                return
            from apscheduler.triggers.cron import CronTrigger

            try:
                trigger = CronTrigger.from_crontab(expression)
            except ValueError as exc:
                logger.warning("Invalid cron expression %r for job %s: %s", expression, job.get("id"), exc)
                return
            self._add_job(job, trigger)
        elif trigger_type == TriggerType.INTERVAL.value:
            seconds = int(config.get("seconds") or config.get("interval_seconds") or 0)
            if seconds <= 0:
                return
            from apscheduler.triggers.interval import IntervalTrigger

            trigger = IntervalTrigger(seconds=seconds)
            self._add_job(job, trigger)
        elif trigger_type == TriggerType.FILE_WATCH.value:
            path = str(config.get("path") or "").strip()
            if not path:
                return
            self._start_watcher(job, Path(path))

    def _add_job(self, job: dict[str, Any], trigger: Any) -> None:
        """Register one APScheduler job."""
        if self._scheduler is None:
            return
        job_id = str(job.get("id") or "")
        self._scheduler.add_job(
            self._scheduled_trigger,
            trigger=trigger,
            id=self._scheduler_id(job_id),
            args=[job_id],
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )

    async def _disarm(self, job_id: str) -> None:
        """Remove the trigger of a job."""
        if self._scheduler is not None:
            try:
                self._scheduler.remove_job(self._scheduler_id(job_id))
            except Exception as exc:  # noqa: BLE001 - the job may not exist
                logger.debug("Could not remove the trigger of %s: %s", job_id, exc)
        watcher = self._watchers.pop(job_id, None)
        if watcher is not None:
            try:
                watcher.stop()
                watcher.join(timeout=2.0)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not stop the watcher of %s: %s", job_id, exc)
        self._watch_events.pop(job_id, None)

    async def _scheduled_trigger(self, job_id: str) -> None:
        """The APScheduler callback of a cron/interval job."""
        job = await self.repository.get_automation_job(job_id)
        if job is None:
            return
        if job.get("status") != JobStatus.ACTIVE.value:
            return
        await self._start_run(job)

    # ------------------------------------------------------------- file watch
    def _start_watcher(self, job: dict[str, Any], path: Path) -> None:
        """Watch a folder and trigger the job on a debounced change."""
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError as exc:  # pragma: no cover - watchdog is a hard dependency
            logger.warning("watchdog is not available: %s", exc)
            return

        job_id = str(job.get("id") or "")
        target = path if path.exists() else None
        if target is None:
            logger.warning("The watched path does not exist: %s", path)
            return

        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                self._loop = None

        scheduler = self

        class _Handler(FileSystemEventHandler):
            def on_any_event(self, event: Any) -> None:  # noqa: D401
                if getattr(event, "is_directory", False):
                    return
                if not scheduler._is_watchable(event.src_path, watch_root=target):
                    return
                scheduler._on_watch_event(job_id)

        observer = Observer()
        observer.schedule(_Handler(), str(target), recursive=True)
        observer.start()
        self._watchers[job_id] = observer

    def _is_watchable(self, path: str, watch_root: Path | None = None) -> bool:
        """Honour the workspace guard's ignore and secret rules."""
        candidate = Path(path)
        if ".agent_worktrees" in candidate.parts:
            return False
        try:
            from backend.security.workspace import build_guard

            guard = build_guard(watch_root or candidate.parent)
            if guard.is_ignored(candidate) or guard.is_secret(candidate):
                return False
        except Exception as exc:  # noqa: BLE001 - never break the observer
            logger.debug("Could not evaluate the watch rules for %s: %s", path, exc)
        return True

    def _on_watch_event(self, job_id: str) -> None:
        """Debounce a filesystem event on the watchdog thread and dispatch safely."""
        now = time.monotonic()
        last = self._watch_events.get(job_id, 0.0)
        if now - last < self.debounce_seconds:
            return
        self._watch_events[job_id] = now
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._schedule_watch_trigger, job_id)

    def _schedule_watch_trigger(self, job_id: str) -> None:
        """Schedule the debounced watch trigger on the event loop."""
        asyncio.create_task(self._watch_trigger(job_id))

    async def _watch_trigger(self, job_id: str) -> None:
        """Run the job after a debounced filesystem event."""
        await asyncio.sleep(self.debounce_seconds)
        job = await self.repository.get_automation_job(job_id)
        if job is None or job.get("status") != JobStatus.ACTIVE.value:
            return
        await self._start_run(job)

    # ------------------------------------------------------------------ status
    async def status(self) -> dict[str, Any]:
        """The status payload of ``GET /api/automations/scheduler/status``."""
        scheduler = getattr(self.worker.orchestrator, "resource_scheduler", None)
        scheduler_status = scheduler.snapshot() if scheduler is not None else {}
        return {
            "running": self._started,
            "jobs": len(self._jobs),
            "active_runs": len(
                [task for task in self._run_tasks.values() if not task.done()]
            ),
            "watchers": len(self._watchers),
            "resource_scheduler": scheduler_status,
            "queue_depth": scheduler_status.get("queue_depth", 0),
            "active_interactive": scheduler_status.get("active_interactive", 0),
            "active_background": scheduler_status.get("active_background", 0),
        }


__all__ = [
    "AUTOMATION_SESSION_ID",
    "AutomationScheduler",
    "NotificationRecord",
]

_ = Callable
