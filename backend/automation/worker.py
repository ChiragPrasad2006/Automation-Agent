"""The background automation worker (Phase 6).

A job run is executed in an **isolated session** (its own session row, tagged
as a background session) through the regular :class:`Orchestrator`, but with
a much tighter permission policy:

* only the tool categories the job explicitly granted are allowed;
* ``desktop_control`` is off by default — an unattended job never drives the
  desktop;
* a tool that needs approval **pauses** the run in ``waiting_approval`` and
  raises a notification — it is never auto-approved;
* a job that may write runs inside a **git worktree**, so the user's active
  working tree is never touched.

The run summary, the collected diff and the tool logs are written to
``data/artifacts/auto_<run_id>.json``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from backend.automation.models import (
    AutomationJob,
    AutomationRunRecord,
    AutomationRunStatus,
    JobPermissions,
)
from backend.core.orchestrator import Orchestrator
from backend.core.state import AgentState, RunStatus, new_id, utc_now
from backend.projects.git_manager import GitError, GitManager
from backend.providers.resource_scheduler import Priority, ResourceDeferred
from backend.security.policy import (
    TIER_EXECUTE,
    TIER_MODIFY,
    TIER_READ,
    TIER_SENSITIVE,
    PermissionPolicy,
)
from backend.storage.repository import Repository

logger = logging.getLogger(__name__)

#: The prefix of every background session title.
BACKGROUND_SESSION_PREFIX = "automation"

#: The Tier 1 (modify) tools a job may use when ``write_files`` is granted.
WRITE_TOOL_NAMES: tuple[str, ...] = (
    "filesystem.edit_file",
    "filesystem.create_file",
)

#: The Tier 2 (execute) tools a job may use when ``execute_commands`` is granted.
EXECUTE_TOOL_NAMES: tuple[str, ...] = (
    "terminal.execute",
    "python.run_script",
    "tests.run",
)

#: The Tier 3 (sensitive) tools — never allowed unattended.
SENSITIVE_TOOL_NAMES: tuple[str, ...] = (
    "filesystem.delete_file",
    "filesystem.move_file",
)


def build_job_policy(
    permissions: JobPermissions,
    *,
    base_tiers: dict[str, int] | None = None,
    denied: set[str] | None = None,
) -> PermissionPolicy:
    """Build the permission policy of a background job.

    The policy denies every tool outside the granted categories and keeps
    the Tier 1/2/3 tools *approval-bound* — the worker never auto-approves
    them, it pauses the run instead.
    """
    tiers = dict(base_tiers or {})
    denied_tools = set(denied or set())

    if not permissions.read_files:
        denied_tools.update(
            {
                "filesystem.read_file",
                "filesystem.list_directory",
                "filesystem.search_files",
                "filesystem.search_content",
            }
        )
    if not permissions.write_files:
        denied_tools.update(WRITE_TOOL_NAMES)
    if not permissions.execute_commands:
        denied_tools.update(EXECUTE_TOOL_NAMES)
    if not permissions.desktop_control:
        denied_tools.update(
            name
            for name in tiers
            if name.startswith("desktop.")
        )
    # Tier 3 (sensitive) actions are never allowed unattended.
    denied_tools.update(SENSITIVE_TOOL_NAMES)

    return PermissionPolicy(
        tool_tiers=tiers,
        auto_approve=set(),
        denied=denied_tools,
    )


class AutomationWorker:
    """Executes automation jobs in isolated background sessions."""

    def __init__(
        self,
        *,
        orchestrator: Orchestrator,
        repository: Repository,
        artifact_dir: Path | str = "data/artifacts",
        base_tiers: dict[str, int] | None = None,
        retry_backoff_seconds: float = 5.0,
        on_notification: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.repository = repository
        self.artifact_dir = Path(artifact_dir)
        self.base_tiers = dict(base_tiers or {})
        self.retry_backoff_seconds = float(retry_backoff_seconds)
        # Called with every notification the worker raises, so the
        # scheduler can publish it over the WebSocket.
        self.on_notification = on_notification

    # ------------------------------------------------------------------ helpers
    def _policy_for(self, job: AutomationJob) -> PermissionPolicy:
        """The permission policy of one job."""
        tiers = dict(
            self.base_tiers or self.orchestrator.permission_manager.resolve().tool_tiers
        )
        for name in self.orchestrator.registry.names():
            if name.startswith("desktop.") and name not in tiers:
                tiers[name] = TIER_EXECUTE
        return build_job_policy(job.permissions, base_tiers=tiers)

    async def _background_session(self, job: AutomationJob) -> dict[str, Any]:
        """Create (or reuse) the isolated session of a job."""
        title = f"{BACKGROUND_SESSION_PREFIX}:{job.name or job.id}"
        session = await self.repository.create_session(
            title=title,
            profile_id=job.profile_id,
            project_id=job.project_id,
        )
        return session

    def _artifact_path(self, run_id: str) -> Path:
        """The artifact file of one run."""
        return self.artifact_dir / f"auto_{run_id}.json"

    async def _write_artifact(
        self,
        run: AutomationRunRecord,
        *,
        summary: str,
        diff: str,
        logs: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> str:
        """Persist the execution summary, the diff and the tool logs."""
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        path = self._artifact_path(run.id)
        payload: dict[str, Any] = {
            "run_id": run.id,
            "job_id": run.job_id,
            "status": run.status.value,
            "summary": summary,
            "diff": diff,
            "logs": logs,
            "worktree_path": run.worktree_path,
            "worktree_branch": run.worktree_branch,
            "error": run.error,
            "created_at": utc_now(),
        }
        payload.update(extra or {})
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        return str(path)

    # ---------------------------------------------------------------- execution
    async def execute(
        self,
        job: AutomationJob,
        *,
        run_id: str = "",
        attempt: int = 0,
    ) -> AutomationRunRecord:
        """Execute one run of a job and return its final record."""
        run_id = run_id or new_id("arun")
        # The scheduler may already have created the run row — reuse it.
        existing = await self.repository.get_automation_run(run_id)
        if existing is None:
            await self.repository.create_automation_run(
                {
                    "id": run_id,
                    "job_id": job.id,
                    "status": AutomationRunStatus.QUEUED.value,
                    "project_id": job.project_id,
                    "profile_id": job.profile_id,
                    "attempt": attempt,
                    "started_at": utc_now(),
                }
            )
        else:
            await self.repository.update_automation_run(
                run_id,
                {
                    "status": AutomationRunStatus.QUEUED.value,
                    "job_id": job.id,
                    "attempt": attempt,
                    "started_at": utc_now(),
                },
            )
        await self.repository.update_automation_job(job.id, {"last_run_at": utc_now()})

        session = await self._background_session(job)
        policy = self._policy_for(job)

        project = (
            await self.repository.get_project(job.project_id)
            if job.project_id
            else None
        )
        project_root = str((project or {}).get("root") or "")

        worktree_path = ""
        worktree_branch = ""
        git_manager: GitManager | None = None
        use_worktree = (
            job.permissions.write_files
            and job.permissions.use_worktree
            and bool(project_root)
        )
        if use_worktree and project_root:
            git_manager = GitManager(project_root)
            if git_manager.is_repo():
                try:
                    info = git_manager.create_worktree(job.id, run_id)
                    worktree_path = str(info.path)
                    worktree_branch = info.branch
                except GitError as exc:
                    return await self._finish_terminal(
                        run_id,
                        status=AutomationRunStatus.FAILED,
                        session_id=session["id"],
                        worktree_path="",
                        worktree_branch="",
                        error=f"Could not create isolated worktree: {exc}",
                    )

        effective_root = worktree_path or project_root

        try:
            # Apply the job's least-privilege policy and worktree root before starting.
            self.orchestrator.set_session_policy(session["id"], policy)
            if effective_root:
                self.orchestrator.set_session_root(session["id"], effective_root)

            state = await self.orchestrator.start_run(
                session_id=session["id"],
                user_message=job.prompt,
                profile_id=job.profile_id,
                priority=Priority.P3_SCHEDULED,
            )

            await self.repository.update_automation_run(
                run_id,
                {
                    "status": AutomationRunStatus.RUNNING.value,
                    "session_id": session["id"],
                    "worktree_path": worktree_path,
                    "worktree_branch": worktree_branch,
                },
            )

            try:
                final = await asyncio.wait_for(
                    self.orchestrator.run(state),
                    timeout=max(1, int(job.timeout_minutes)) * 60,
                )
            except ResourceDeferred as exc:
                return await self._finish_terminal(
                    run_id,
                    status=AutomationRunStatus.DEFERRED,
                    session_id=session["id"],
                    worktree_path=worktree_path,
                    worktree_branch=worktree_branch,
                    error=exc.reason,
                )
            except asyncio.TimeoutError:
                await self.orchestrator.cancel(state.run_id)
                return await self._finish_terminal(
                    run_id,
                    status=AutomationRunStatus.FAILED,
                    session_id=session["id"],
                    worktree_path=worktree_path,
                    worktree_branch=worktree_branch,
                    error=(
                        f"the job exceeded its {job.timeout_minutes} minute timeout"
                    ),
                )

            return await self._finish_run(
                run_id,
                job,
                state=final,
                session_id=session["id"],
                worktree_path=worktree_path,
                worktree_branch=worktree_branch,
                git_manager=git_manager,
            )
        except Exception as exc:  # noqa: BLE001 - a failed job must not kill the scheduler
            logger.exception("Automation run %s failed", run_id)
            return await self._finish_terminal(
                run_id,
                status=AutomationRunStatus.FAILED,
                session_id=session["id"],
                worktree_path=worktree_path,
                worktree_branch=worktree_branch,
                error=str(exc),
            )

    # ---------------------------------------------------------------- outcomes
    async def sync_resumed_run(self, state: AgentState) -> None:
        """Sync the parent ``automation_runs`` row after a paused run resumed.

        A background run that paused for approval leaves its parent row in
        ``waiting_approval``.  When the user approves or rejects the pending
        tool call in Chat, the run continues in the *same* background session
        — the worker that created the row is long gone, so nobody would ever
        move the row out of ``waiting_approval``.

        This hook is the post-resume counterpart: it reads the final agent
        state and writes the matching terminal status onto the parent row.
        """
        session_id = str(state.session_id or "")
        if not session_id:
            return
        run = await self.repository.find_automation_run_by_session(
            session_id, status=AutomationRunStatus.WAITING_APPROVAL.value
        )
        if run is None:
            return

        if state.status is RunStatus.WAITING_APPROVAL:
            # Another tool call in the same run paused for approval — keep the
            # parent row in ``waiting_approval`` instead of marking it failed.
            return
        if state.status is RunStatus.COMPLETED:
            status = AutomationRunStatus.COMPLETED
        elif state.status is RunStatus.CANCELLED:
            status = AutomationRunStatus.CANCELLED
        else:
            status = AutomationRunStatus.FAILED

        summary = self._summarize(state)
        await self.repository.update_automation_run(
            run["id"],
            {
                "status": status.value,
                "summary": summary,
                "error": state.error or "",
                "finished_at": utc_now(),
            },
        )
        # Keep the artifact in step with the row — the run row is the contract
        # the UI reads, so the artifact must not claim the old status.
        artifact_path = str(run.get("artifact_path") or "")
        if artifact_path:
            try:
                path = Path(artifact_path)
                if path.exists():
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(payload, dict):
                        payload["status"] = status.value
                        payload["summary"] = summary
                        payload["waiting_approval"] = False
                        path.write_text(
                            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                            encoding="utf-8",
                        )
            except (OSError, json.JSONDecodeError) as exc:  # noqa: BLE001
                logger.warning("Could not refresh the artifact of run %s: %s", run["id"], exc)

    async def _finish_run(
        self,
        run_id: str,
        job: AutomationJob,
        *,
        state: AgentState,
        session_id: str,
        worktree_path: str,
        worktree_branch: str,
        git_manager: GitManager | None,
    ) -> AutomationRunRecord:
        """Persist the outcome of a finished run."""
        logs = await self.repository.list_tool_logs(state.run_id)
        diff = ""
        if git_manager is not None and worktree_path:
            try:
                diff = git_manager.get_worktree_diff(worktree_path)
            except GitError as exc:
                logger.warning("Could not collect the worktree diff: %s", exc)

        summary = self._summarize(state)
        waiting = state.status is RunStatus.WAITING_APPROVAL

        if waiting:
            status = AutomationRunStatus.WAITING_APPROVAL
            error = ""
        elif state.status is RunStatus.COMPLETED:
            status = AutomationRunStatus.COMPLETED
            error = ""
        elif state.status is RunStatus.CANCELLED:
            status = AutomationRunStatus.CANCELLED
            error = state.error or ""
        else:
            status = AutomationRunStatus.FAILED
            error = state.error or "the run failed"

        record = await self.repository.update_automation_run(
            run_id,
            {
                "session_id": session_id,
                "error": error,
                "summary": summary,
                "worktree_path": worktree_path,
                "worktree_branch": worktree_branch,
            },
        ) or {}

        # The artifact is written *before* the run reaches its terminal
        # status, so a finished run always has its artifact on disk.
        artifact_path = await self._write_artifact(
            AutomationRunRecord.model_validate(record) if record else AutomationRunRecord(id=run_id),
            summary=summary,
            diff=diff,
            logs=logs,
            extra={"agent_run_id": state.run_id, "waiting_approval": waiting},
        )

        # An unattended run that needs an approval raises the notification
        # *before* it reaches its terminal status — the user is never left
        # guessing why a run stopped.
        if waiting:
            await self._raise_approval_notification(job, run_id, state)

        record = await self.repository.update_automation_run(
            run_id,
            {
                "status": status.value,
                "artifact_path": artifact_path,
                "finished_at": utc_now(),
            },
        ) or {}
        return AutomationRunRecord.model_validate(record)

    async def _raise_approval_notification(
        self, job: AutomationJob, run_id: str, state: AgentState
    ) -> None:
        """Persist and publish the notification of a paused run."""
        tool_name = ""
        if state.pending_approval is not None:
            tool_name = state.pending_approval.tool_call.name
        notification = await self.repository.create_notification(
            {
                "id": new_id("note"),
                "job_id": job.id,
                "run_id": run_id,
                "kind": "approval_required",
                "severity": "warning",
                "title": f"Approval needed: {job.name or job.id}",
                "message": (
                    f"The job '{job.name or job.id}' paused for approval"
                    + (f" ({tool_name})." if tool_name else ".")
                    + " Review the pending tool call before it continues."
                ),
                "created_at": utc_now(),
            }
        )
        if self.on_notification is not None:
            await self.on_notification(notification)

    async def _finish_terminal(
        self,
        run_id: str,
        *,
        status: AutomationRunStatus,
        session_id: str,
        worktree_path: str,
        worktree_branch: str,
        error: str,
    ) -> AutomationRunRecord:
        """Persist a failed or deferred run with its artifact."""
        record = await self.repository.update_automation_run(
            run_id,
            {
                "session_id": session_id,
                "error": error,
                "worktree_path": worktree_path,
                "worktree_branch": worktree_branch,
            },
        ) or {}
        artifact_path = await self._write_artifact(
            AutomationRunRecord.model_validate(record) if record else AutomationRunRecord(id=run_id),
            summary="",
            diff="",
            logs=[],
            extra={"error": error, "deferred": status is AutomationRunStatus.DEFERRED},
        )
        record = await self.repository.update_automation_run(
            run_id,
            {
                "status": status.value,
                "artifact_path": artifact_path,
                "finished_at": utc_now(),
            },
        ) or {}
        return AutomationRunRecord.model_validate(record)

    @staticmethod
    def _summarize(state: AgentState) -> str:
        """The last assistant text of the run (its summary)."""
        for message in reversed(state.messages):
            if message.role == "assistant" and message.content.strip():
                return message.content.strip()
        return ""


__all__ = [
    "AutomationWorker",
    "BACKGROUND_SESSION_PREFIX",
    "EXECUTE_TOOL_NAMES",
    "SENSITIVE_TOOL_NAMES",
    "WRITE_TOOL_NAMES",
    "build_job_policy",
]

_ = (TIER_EXECUTE, TIER_MODIFY, TIER_READ, TIER_SENSITIVE)
