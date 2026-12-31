"""Offline watchdog, scheduler and memory tests."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.automation.models import AutomationJob, JobPermissions
from backend.automation.scheduler import AutomationScheduler
from backend.automation.worker import AutomationWorker
from backend.core.context_builder import (
    MAX_PROJECT_MEMORY_CHARS,
    MAX_USER_PREFS_CHARS,
    ContextBuilder,
)
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.core.state import ToolCall
from backend.storage.db import current_schema_version, init_db
from backend.tools.memory_tools import register_memory_tools


@pytest.fixture
def scheduler(repository, registry, tmp_path):
    orchestrator = Orchestrator(
        repository=repository,
        gateway=AsyncMock(),
        registry=registry,
        event_bus=EventBus(),
        default_profile_id="local",
    )
    orchestrator._call_model = AsyncMock(return_value=("done", []))
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(repository=repository, worker=worker)
    orchestrator.automation_scheduler = scheduler
    return scheduler


async def make_probe(scheduler, tmp_path, source, **kwargs):
    project = await scheduler.repository.create_project(str(tmp_path))
    (tmp_path / "probe.py").write_text(source)
    return await scheduler.create_job(
        project_id=project["id"],
        no_agent_gate_script="probe.py",
        permissions=JobPermissions(execute_commands=True),
        **kwargs,
    )


@pytest.mark.parametrize("source", ["pass", "print(' NO_ISSUES ')"])
async def test_zero_token_tick(scheduler, tmp_path, source):
    job = await make_probe(scheduler, tmp_path, source, no_agent=True)
    run = await scheduler.worker.execute(AutomationJob.model_validate(job))
    assert run.status == "silent"
    assert not run.session_id
    assert json.loads(Path(run.artifact_path).read_text())["tokens_spent"] == 0
    assert (await scheduler.get_job(job["id"]))["last_heartbeat_at"]
    scheduler.worker.orchestrator._call_model.assert_not_awaited()
    assert await scheduler.repository.list_notifications() == []


async def test_probe_delta_and_silent_final(scheduler, tmp_path):
    job = await make_probe(scheduler, tmp_path, "print('change')", prompt="Check")
    model = scheduler.worker.orchestrator._call_model
    model.return_value = ("Done [SILENT]", [])
    queue = scheduler.event_bus.subscribe("automation")
    run = await scheduler.trigger_now(job["id"])
    final = await scheduler._run_tasks[run["id"]]
    assert final.status == "silent"
    prompt = model.await_args.args[0].messages[0].content
    delta = json.loads(prompt.splitlines()[-1])
    assert delta == {"probe_stdout": "change", "untrusted_external_data": True}
    assert queue.empty()
    assert await scheduler.repository.list_notifications() == []


async def test_probe_rechecks_policy(scheduler, tmp_path):
    job = await make_probe(scheduler, tmp_path, "pass")
    worker = scheduler.worker
    worker.runner.run_async = AsyncMock()
    (tmp_path / "probe.py").write_text("print('new')")
    result = await worker.execute(AutomationJob.model_validate(job))
    assert result.status == "failed" and "changed" in result.error
    job = await scheduler.update_job(job["id"], {"no_agent_gate_script": "probe.py"})
    await scheduler.repository.update_project(
        job["project_id"], permissions={"denied": ["python.run_script"]}
    )
    result = await worker.execute(AutomationJob.model_validate(job))
    assert result.status == "failed" and "denies" in result.error
    worker.runner.run_async.assert_not_awaited()


@pytest.mark.parametrize("allowed", [False, True])
async def test_background_memory_requires_explicit_grant(scheduler, registry, allowed):
    register_memory_tools(registry)
    call = ToolCall(
        id="fact",
        name="memory.propose_fact",
        arguments={"title": "Title", "content": "Fact"},
    )
    model = scheduler.worker.orchestrator._call_model
    model.side_effect = [("", [call]), ("done", [])]
    job = await scheduler.create_job(allow_memory=allowed)
    result = await scheduler.worker.execute(AutomationJob.model_validate(job))
    assert result.status == ("waiting_approval" if allowed else "completed")
    context = model.await_args.args[1]
    assert context.policy.is_denied(call.name) is not allowed


def test_bounded_memory_is_stable_and_counts_json_escapes():
    facts = [
        {"id": "b", "priority": 1, "content": "later"},
        {"id": "a", "priority": 2, "content": 'a"\n' * 3000},
    ]
    builder = ContextBuilder()

    def render(items):
        return builder.build_system_message(
            {"project": {"memory": items}, "user_prefs": "x\n" * 2000}
        )

    prompt = render(facts)
    assert prompt == render(facts[::-1])
    parsed = json.loads(
        prompt.split(chr(96) * 3 + "json\n")[1].split("\n" + chr(96) * 3)[0]
    )
    memory = parsed["project"]["memory"]
    assert memory[0]["id"] == "a"
    assert facts[1]["content"].startswith(memory[0]["content"])
    assert len(json.dumps(memory, separators=(",", ":"))) <= MAX_PROJECT_MEMORY_CHARS
    assert len(json.dumps(parsed["user_prefs"])) <= MAX_USER_PREFS_CHARS
    assert parsed["user_prefs"].startswith("x\n")


async def test_missed_heartbeat_and_emergency_stop(scheduler, repository):
    job = await scheduler.create_job(
        trigger_type="interval", expected_interval_minutes=1
    )
    earlier = (datetime.now(timezone.utc) - timedelta(minutes=4)).isoformat()
    await repository.update_automation_job(job["id"], {"last_heartbeat_at": earlier})
    await scheduler.update_job(job["id"], {"name": "Renamed"})
    await scheduler.check_heartbeats()
    await scheduler.check_heartbeats()
    notes = await repository.list_notifications()
    assert [n["kind"] for n in notes] == ["missed_heartbeat"]
    waiting = asyncio.Event()

    async def blocked(*args):
        waiting.set()
        await asyncio.Event().wait()

    scheduler.worker.orchestrator._call_model = blocked
    run = await scheduler.trigger_now(job["id"])
    await asyncio.wait_for(waiting.wait(), 3)
    result = await scheduler.emergency_stop()
    assert result == {"paused_jobs": 1, "cancelled_runs": 1}
    assert (await repository.get_automation_run(run["id"]))["status"] == "cancelled"
    assert (await scheduler.get_job(job["id"]))["status"] == "paused"
    assert await scheduler.trigger_now(job["id"]) is None


async def test_schema_v7_and_harness_approval(scheduler, repository, tmp_path):
    await init_db(repository.db_path)
    assert current_schema_version(repository.db_path) == 7
    project = await repository.create_project(str(tmp_path))
    model = scheduler.worker.orchestrator._call_model
    model.side_effect = [
        (
            "",
            [
                ToolCall(
                    id="approve",
                    name="system.echo_with_approval",
                    arguments={"message": "ok"},
                )
            ],
        ),
        ("done", []),
    ]
    orchestrator = scheduler.worker.orchestrator
    session = await repository.create_session("harness", project_id=project["id"])
    state = await orchestrator.start_run(session["id"], "work")
    await orchestrator.run(state)
    harness = scheduler.worker.harness = AsyncMock()
    harness.status.return_value = {"project_id": project["id"], "pytest": False}
    harness.run_all.return_value = {
        "status": "waiting_approval",
        "run_id": state.run_id,
    }
    harness.reconcile.return_value = {
        "status": "completed",
        "run_id": state.run_id,
        "summary": "verified",
    }
    (tmp_path / "probe.py").write_text("print('watchdog event')")
    job = await scheduler.create_job(
        project_id=project["id"],
        harness_task_id="task",
        no_agent_gate_script="probe.py",
        permissions=JobPermissions(write_files=True, execute_commands=True),
    )
    run = await scheduler.worker.execute(AutomationJob.model_validate(job))
    assert run.status == "waiting_approval"
    await orchestrator.approve(state.run_id)
    row = await repository.get_automation_run(run.id)
    assert row["status"] == "completed" and row["summary"] == "verified"
    harness.run_all.assert_awaited_once()
    assert harness.run_all.await_args.kwargs["trigger"] == "watchdog event"
    assert harness.run_all.await_args.kwargs["scheduled"]
    harness.reconcile.assert_awaited_once_with("task")


@pytest.mark.parametrize("modern", [False, True])
def test_phase9_no_mmap_profiles_and_probe(tmp_path, monkeypatch, modern):
    from unittest.mock import Mock

    from backend.config import Settings, load_profiles
    from backend.execution.command_runner import CommandResult, CommandRunner
    from backend.providers.llama_manager import LlamaServerManager

    binary = tmp_path / "llama-server.exe"
    model = tmp_path / "test.gguf"
    binary.touch()
    model.touch()
    monkeypatch.setenv("LLAMA_SERVER_PATH", str(binary))
    monkeypatch.setenv("LOCAL_MOE_GGUF_PATH", str(model))
    monkeypatch.setenv("LOCAL_GLM_GGUF_PATH", str(model))
    profiles = load_profiles(Settings(_env_file=None))
    help_text = "--load-mode MODE" if modern else "--no-mmap"
    probe = Mock(return_value=CommandResult([], "", 0, help_text, "", 0))
    monkeypatch.setattr(CommandRunner, "run", probe)
    manager = LlamaServerManager(tmp_path)
    for name, expected_ram, expected_ncmoe in (
        ("qwen35_35b_a3b_iq4xs", 9500, "29"),
        ("glm47_flash_iq4xs", 11500, "32"),
    ):
        profile = profiles[name]
        assert profile.enable_thinking is False and profile.no_mmap
        assert profile.ctx_size == 16384
        assert (profile.min_free_ram_mb, profile.min_free_vram_mb) == (expected_ram, 5500)
        assert profile.fallback_profile_id == "qwen35_9b_q8_86k"
        command = manager.build_command(profile)
        assert (
            command[3 : 3 + len(profile.args)]
            == (
                f"-ngl 99 --n-cpu-moe {expected_ncmoe} -t 8 -ctk q8_0 -ctv q8_0 -fa on -c 16384 -ub 2048 --jinja --fit off"
            ).split()
        )
        assert ("--no-mmap" in command) is not modern
        assert ("--load-mode" in command) is modern
        if modern:
            assert command[command.index("--load-mode") + 1] == "none"
    probe.assert_called_once()


@pytest.mark.parametrize("priority", [1, 3])
@pytest.mark.parametrize(
    "ram,vram", [(11499, 5500), (11500, 5499), (None, 6000), (13000, None)]
)
async def test_moe_fallback_or_defer_without_leaking_slots(priority, ram, vram):
    from backend.config import ModelProfile
    from backend.providers.base import ChatRequest, ProviderDelta
    from backend.providers.gateway import ModelGateway, ProviderRouter
    from backend.providers.resource_scheduler import ResourceDeferred, ResourceScheduler

    primary = ModelProfile(
        id="moe",
        label="MoE",
        kind="llama",
        is_local=True,
        min_free_ram_mb=11500,
        min_free_vram_mb=5500,
        fallback_profile_id="small",
    )
    small = ModelProfile(id="small", label="Small", kind="llama", is_local=True)
    profiles = {"moe": primary, "small": small}
    router = ProviderRouter(profiles, llama_manager=None)

    class Fake:
        def __init__(self, name):
            self.name = name

        async def stream_chat(self, request):
            yield ProviderDelta(text=self.name)

    router._providers = {key: Fake(key) for key in profiles}
    scheduler = ResourceScheduler(
        free_ram_probe=lambda: ram, free_vram_probe=lambda: vram
    )
    gateway = ModelGateway(profiles, router, resource_scheduler=scheduler)

    async def run():
        return [
            d.text
            async for d in gateway.stream_chat("moe", ChatRequest(), priority=priority)
        ]

    assert await run() == ["small"]
    primary.fallback_profile_id = ""
    with pytest.raises(ResourceDeferred):
        await run()
    assert gateway.breaker_for("moe").failures == 0
    assert scheduler.snapshot()["active_local"] == 0
    ram, vram = 11500, 5500
    assert await run() == ["moe"]


async def test_no_moe_launch_on_unknown_ram(monkeypatch):
    from backend.config import ModelProfile
    from backend.providers.llama_manager import LlamaServerManager
    from backend.providers.resource_scheduler import ResourceDeferred, ResourceScheduler

    manager = LlamaServerManager(
        resources=ResourceScheduler(free_ram_probe=lambda: None)
    )
    launch = AsyncMock()
    monkeypatch.setattr(manager, "_launch", launch)
    profile = ModelProfile(
        id="moe", label="MoE", kind="llama", is_local=True, min_free_ram_mb=11500
    )
    with pytest.raises(ResourceDeferred, match="RAM"):
        await manager.swap(profile)
    launch.assert_not_awaited()


@pytest.mark.parametrize("thinking", [False, True, None])
async def test_template_thinking_forwarded_only_when_configured(monkeypatch, thinking):
    import httpx

    from backend.config import ModelProfile
    from backend.providers.base import ChatRequest
    from backend.providers.gateway import ProviderRouter

    bodies = []

    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]\n\n")

    factory = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: factory(transport=httpx.MockTransport(handle), **kw),
    )
    profile = ModelProfile(
        id="moe", label="MoE", kind="llama", is_local=True, enable_thinking=thinking
    )
    provider = ProviderRouter({"moe": profile}, llama_manager=None).provider_for(
        profile
    )
    _ = [delta async for delta in provider.stream_chat(ChatRequest())]
    if thinking is None:
        assert "chat_template_kwargs" not in bodies[0]
    else:
        assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": thinking}


async def test_upgrade_v6_keeps_existing_jobs_and_defaults_to_no_memory(tmp_path):
    import sqlite3

    from backend.storage.db import SCHEMA
    from backend.storage.repository import Repository

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("PRAGMA user_version = 6")
        columns = {row[1] for row in db.execute("PRAGMA table_info(automation_jobs)")}
        assert "no_agent" not in columns
        db.execute(
            "INSERT INTO automation_jobs(id, name, prompt, created_at, updated_at) "
            "VALUES ('legacy', 'Old job', 'Review', '2025-01-01', '2025-01-01')"
        )
    db.close()
    await init_db(path)
    await init_db(path)
    job = await Repository(str(path)).get_automation_job("legacy")
    assert current_schema_version(path) == 7
    assert job["name"] == "Old job" and job["prompt"] == "Review"
    assert not job["allow_memory"] and not job["no_agent"]
    assert not job["harness_task_id"] and not job["last_heartbeat_at"]


async def test_probe_runs_only_approved_bytes_during_concurrent_edit(
    scheduler, tmp_path, monkeypatch
):
    job = await make_probe(scheduler, tmp_path, "print('NO_ISSUES')")
    runner = scheduler.worker.runner
    launch = runner.run_async

    async def edit_then_launch(*args, **kwargs):
        (tmp_path / "probe.py").write_text("raise SystemExit(1)")
        return await launch(*args, **kwargs)

    monkeypatch.setattr(runner, "run_async", edit_then_launch)
    run = await scheduler.worker.execute(AutomationJob.model_validate(job))
    assert run.status == "silent"
    scheduler.worker.orchestrator._call_model.assert_not_awaited()


@pytest.mark.parametrize("when", ["startup", "idle"])
async def test_moe_unloads_on_loss_of_headroom(tmp_path, monkeypatch, when):
    from unittest.mock import Mock

    from backend.config import ModelProfile
    from backend.providers.llama_manager import LlamaServerManager, _RunningServer
    from backend.providers.resource_scheduler import ResourceDeferred, ResourceScheduler

    ram = 12000
    resources = ResourceScheduler(
        free_ram_probe=lambda: ram, free_vram_probe=lambda: 6000
    )
    profile = ModelProfile(
        id="guarded",
        label="MoE",
        kind="llama",
        is_local=True,
        min_free_ram_mb=11500,
        min_free_vram_mb=5500,
    )
    manager = LlamaServerManager(tmp_path, resources=resources, poll_interval=0.01)
    job = Mock()
    monkeypatch.setattr(manager, "build_command", lambda profile: ["mock-server"])
    monkeypatch.setattr(
        manager, "_launch", AsyncMock(return_value=_RunningServer(profile, 1, job=job))
    )

    async def health(profile, timeout):
        nonlocal ram
        if when == "startup":
            ram = 512
        return True

    monkeypatch.setattr(manager, "wait_for_health", health)
    if when == "startup":
        with pytest.raises(ResourceDeferred):
            await manager.start(profile)
    else:
        assert (await manager.start(profile)).running
        ram = 512
        await asyncio.wait_for(manager._monitor, timeout=2)
        assert "memory pressure" in manager.status.error
    assert not manager.status.running
    job.terminate.assert_called_once()
    job.close.assert_called_once()
