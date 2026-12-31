"""Automation run lifecycle regressions using a real SQLite repository."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.automation.models import AutomationJob, JobPermissions
from backend.automation.scheduler import AutomationScheduler
from backend.automation.worker import AutomationWorker
from backend.core.events import EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.core.state import RunStatus, ToolCall
from backend.providers.resource_scheduler import Priority, ResourceDeferred


def make_worker(repository, registry, tmp_path, *turns):
    orchestrator = Orchestrator(
        repository=repository,
        registry=registry,
        gateway=AsyncMock(),
        event_bus=EventBus(),
        default_profile_id="local",
    )
    orchestrator._call_model = AsyncMock(side_effect=turns)
    return AutomationWorker(
        orchestrator=orchestrator, repository=repository, artifact_dir=tmp_path
    )


def echo(call_id):
    return ToolCall(
        id=call_id, name="system.echo_with_approval", arguments={"message": call_id}
    )


async def test_approval_during_pause_and_stale_button(repository, registry, tmp_path):
    worker = make_worker(
        repository, registry, tmp_path, ("", [echo("a"), echo("b")]), ("done", [])
    )
    orchestrator = worker.orchestrator
    decisions = []

    async def on_event(state, event, payload):
        if event == EventType.APPROVAL_REQUIRED and not decisions:
            decisions.append(
                asyncio.create_task(
                    orchestrator.approve(state.run_id, expected_tool_call_id="a")
                )
            )
            await asyncio.sleep(0)

    orchestrator.event_sink = on_event
    run = await worker.execute(AutomationJob(id="job"))
    paused = await asyncio.wait_for(decisions[0], 2)
    assert paused.pending_approval.tool_call.id == "b"
    with pytest.raises(ValueError, match="changed"):
        await orchestrator.reject(paused.run_id, expected_tool_call_id="a")
    row = await repository.get_automation_run(run.id)
    assert row["status"] == "waiting_approval"
    assert not row["finished_at"]
    assert len(await repository.list_notifications()) == 2
    await orchestrator.reject(paused.run_id, expected_tool_call_id="b")
    row = await repository.get_automation_run(run.id)
    artifact = json.loads(Path(row["artifact_path"]).read_text())
    assert row["status"] == artifact["status"] == "completed"
    assert artifact["summary"] == "done"
    assert len(artifact["logs"]) == 2


async def test_restart_keeps_worktree_and_policy_when_deferred(
    repository, registry, tmp_path, monkeypatch
):
    project = await repository.create_project(str(tmp_path))
    worktree = tmp_path / "isolated"
    worktree.mkdir()
    from types import SimpleNamespace

    from backend.projects.git_manager import GitManager

    monkeypatch.setattr(GitManager, "is_repo", lambda self: True)
    monkeypatch.setattr(
        GitManager,
        "create_worktree",
        lambda *args: SimpleNamespace(path=worktree, branch="job"),
    )
    monkeypatch.setattr(GitManager, "get_worktree_diff", lambda *args: "")
    worker = make_worker(repository, registry, tmp_path, ("", [echo("a")]))
    run = await worker.execute(
        AutomationJob(
            id="job",
            project_id=project["id"],
            permissions=JobPermissions(write_files=True),
        )
    )
    state = await repository.get_agent_state_for_session(run.session_id)
    restarted = make_worker(
        repository, registry, tmp_path, ResourceDeferred("low VRAM")
    )
    orchestrator = restarted.orchestrator
    final = await orchestrator.approve(state.run_id)
    assert final.deferred
    context = orchestrator._call_model.await_args.args[1]
    assert Path(context.project_root) == worktree
    assert context.policy.is_denied("terminal.execute")
    assert context.policy.requires_approval("filesystem.edit_file")
    assert orchestrator.run_priority(state.run_id) == Priority.P3_SCHEDULED
    row = await repository.get_automation_run(run.id)
    assert row["status"] == "deferred"
    assert row["error"] == "low VRAM"
    assert json.loads(Path(row["artifact_path"]).read_text())["deferred"]


@pytest.mark.parametrize("resume", [False, True])
async def test_cancel_during_model_call(repository, registry, tmp_path, resume):
    worker = make_worker(repository, registry, tmp_path, ("", [echo("a")]))
    orchestrator = worker.orchestrator
    scheduler = AutomationScheduler(repository=repository, worker=worker)
    job = await scheduler.create_job(name="job")
    if resume:
        run = await worker.execute(AutomationJob.model_validate(job))
        state = await repository.get_agent_state_for_session(run.session_id)
    started = asyncio.Event()

    async def blocked(*args):
        started.set()
        await asyncio.Event().wait()

    orchestrator._call_model = blocked
    if resume:
        task = asyncio.create_task(orchestrator.approve(state.run_id))
        run_id = run.id
    else:
        run_id = (await scheduler.trigger_now(job["id"]))["id"]
        task = scheduler._run_tasks[run_id]
    await asyncio.wait_for(started.wait(), 2)
    assert await asyncio.wait_for(scheduler.cancel_run(run_id), 2)
    assert task.cancelled()
    row = await repository.get_automation_run(run_id)
    state = await repository.get_agent_state_for_session(row["session_id"])
    assert state.status is RunStatus.CANCELLED
    assert row["status"] == "cancelled"
    assert json.loads(Path(row["artifact_path"]).read_text())["status"] == "cancelled"
    assert not await scheduler.cancel_run(run_id)


async def test_project_denials_apply_to_job_and_pending_approval(
    repository, registry, tmp_path
):
    project = await repository.create_project(
        str(tmp_path), permissions={"denied": ["system.get_time"]}
    )
    worker = make_worker(
        repository,
        registry,
        tmp_path,
        ("", [ToolCall(id="clock", name="system.get_time"), echo("a")]),
    )
    run = await worker.execute(AutomationJob(id="job", project_id=project["id"]))
    state = await repository.get_agent_state_for_session(run.session_id)
    assert state.status is RunStatus.WAITING_APPROVAL
    assert "denied" in state.messages[-1].content
    await repository.update_project(
        project["id"], permissions={"denied": ["system.echo_with_approval"]}
    )
    restarted = make_worker(repository, registry, tmp_path)
    context = await restarted.orchestrator.build_execution_context(state)
    assert context.policy.is_denied("system.get_time")
    assert context.policy.is_denied("system.echo_with_approval")
    result = await restarted.orchestrator.approve(state.run_id)
    assert result.status is RunStatus.FAILED
    assert "denied" in result.error
    assert len(await repository.list_tool_logs(state.run_id)) == 1
    assert (await repository.get_automation_run(run.id))["status"] == "failed"
