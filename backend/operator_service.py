"""Shared operator controls for the loopback daemon and private Discord adapter."""

from __future__ import annotations

import asyncio
from typing import Any

from backend.core.state import RunStatus


class OperatorService:
    def __init__(self, state: Any) -> None:
        self.state = state

    async def approvals(self) -> dict[str, Any]:
        pending = await self.state.repository.active_agents(RunStatus.WAITING_APPROVAL)
        return {"approvals": self.state.redactor.redact_value(pending)}

    async def status(self) -> dict[str, Any]:
        state = self.state
        model = state.llama_manager.status
        return {
            "active_model": model.profile_id if model.running else None,
            "model_error": model.error,
            "default_profile": state.settings.default_profile,
            "free_ram_mb": state.resource_scheduler.free_ram_mb(),
            "free_vram_mb": state.resource_scheduler.free_vram_mb(),
            "scheduler": await state.automation_scheduler.status(),
            "running_jobs": [
                {key: job[key] for key in ("id", "job_id", "status")}
                for job in await state.repository.list_active_automation_runs()
            ],
            "pending_approvals": len(
                await state.repository.active_agents(RunStatus.WAITING_APPROVAL)
            ),
        }

    async def _project(self, project: str, *, required: bool) -> str:
        """Remote operators can select registered projects only."""
        repo = self.state.repository
        if project:
            row = await repo.get_project(project)
            if row:
                return row["id"]
            raise ValueError("Unknown project ID")
        if not required:
            return ""
        projects = await repo.list_projects()
        if len(projects) != 1:
            raise ValueError("Specify a registered project ID")
        return projects[0]["id"]

    async def run(self, prompt: str, project: str = "") -> dict[str, str]:
        session = await self.state.repository.create_session(
            title="Discord", project_id=await self._project(project, required=False)
        )
        orchestrator = self.state.orchestrator
        run = await orchestrator.start_run(session["id"], prompt)
        orchestrator.start_background(run)
        return {"run_id": run.run_id, "session_id": run.session_id}

    async def task(self, goal: str, project: str = "") -> dict[str, Any]:
        project_id = await self._project(project, required=True)
        harness = self.state.harness
        task = await harness.init_goal(goal, project_id)
        result = await harness.run_all(task["task_id"])
        return {key: result[key] for key in ("task_id", "status", "summary", "run_id")}

    async def research(
        self, query: str, mode: str = "verify", depth: str = "fast"
    ) -> dict[str, Any]:
        tools = getattr(self.state, "research_tools", None)
        if tools is None:
            return {"untrusted_external_data": True, "error": "EvidenceLens is not configured."}
        selected_mode = str(mode or "verify").strip().lower()
        selected_depth = str(depth or "fast").strip().lower()
        if selected_mode == "brief":
            return await tools.deep_brief(query, depth=selected_depth)
        return await tools.verify_claim(query, depth=selected_depth)

    async def cron(self, action: str, job_id: str = "") -> dict[str, Any]:
        scheduler = self.state.automation_scheduler
        if action == "list":
            return {
                "jobs": [
                    {key: job[key] for key in ("id", "name", "status", "last_run_at")}
                    for job in await scheduler.list_jobs()
                ]
            }
        operations = {
            "pause": scheduler.pause_job,
            "resume": scheduler.resume_job,
            "run": scheduler.trigger_now,
        }
        if action not in operations or not job_id:
            raise ValueError("Choose list or provide a job ID for pause, resume or run")
        result = await operations[action](job_id)
        if not result:
            raise KeyError("Unknown automation job")
        return {"id": result["id"], "status": result["status"]}

    async def kill(self) -> dict[str, Any]:
        state = self.state
        # Stop dispatch and desktop input even if a worker takes time to exit.
        scheduler, desktop, harness = await asyncio.gather(
            state.automation_scheduler.emergency_stop(),
            state.desktop_manager.emergency_stop(),
            state.harness.cancel_active(),
            return_exceptions=True,
        )
        active = await state.repository.active_agents()
        results = await asyncio.gather(
            *(state.orchestrator.cancel(row["run_id"]) for row in active),
            return_exceptions=True,
        )
        failures = sum(
            isinstance(item, BaseException)
            for item in (scheduler, desktop, harness, *results)
        )
        return {
            "scheduler": scheduler if isinstance(scheduler, dict) else "stop failed",
            "desktop_killed": bool(getattr(desktop, "killed", False)),
            "harness_cancelled": harness if isinstance(harness, int) else None,
            "agent_runs_cancelled": sum(
                getattr(r, "status", None) == RunStatus.CANCELLED for r in results
            ),
            "errors": failures,
        }
