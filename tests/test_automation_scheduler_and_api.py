"""Phase 6 — the automation scheduler, its REST API and its tools.

Covered:

* job CRUD through ``/api/automations/jobs`` (create, pause, resume, delete);
* SQLite rehydration — a job survives a simulated scheduler restart;
* ``run-now`` with a mock provider completes end-to-end, writes an artifact
  and emits a notification;
* an unattended job that hits a Tier 2 tool pauses in ``waiting_approval``
  and creates a notification instead of bypassing the policy;
* the ``automation.*`` tools are registered under ``PACK_AUTOMATION`` with the
  right Tier 0 / Tier 2 split.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from backend.automation.models import JobPermissions, TriggerType
from backend.automation.scheduler import AutomationScheduler
from backend.automation.worker import AutomationWorker
from backend.config import ModelProfile, ProfileKind, get_profiles, get_settings
from backend.core.events import EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.core.state import ToolCall
from backend.main import create_app
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.security.policy import TIER_EXECUTE, TIER_READ, PermissionManager
from backend.tools.automation_tools import (
    AUTOMATION_MUTATE_TOOL_NAMES,
    AUTOMATION_READ_TOOL_NAMES,
    register_automation_tools,
)
from backend.tools.packs import PACK_AUTOMATION, classify_prompt, get_pack
from backend.tools.registry import ToolRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]


class ScriptedProvider(ModelProvider):
    """A provider that requests one tool call and then answers."""

    name = "scripted"

    def __init__(self, tool_name: str = "", arguments: dict | None = None) -> None:
        self.tool_name = tool_name
        self.arguments = arguments or {}
        self.turns = 0

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.turns += 1
        if self.tool_name and self.turns == 1:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(
                    id="call_1", name=self.tool_name, arguments=self.arguments
                ),
            )
        else:
            yield ProviderDelta(type=DeltaType.TEXT, text="Background job finished.")
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


# --------------------------------------------------------------------- CRUD
@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "phase6_api.db"))
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
    get_profiles.cache_clear()


def job_payload(**overrides) -> dict:
    """The body of a create-job request."""
    payload = {
        "name": "Nightly tests",
        "project_id": "",
        "prompt": "Run the test suite and report the result.",
        "profile_id": "",
        "trigger_type": "manual",
        "permissions": {
            "read_files": True,
            "write_files": False,
            "execute_commands": False,
            "desktop_control": False,
            "use_worktree": True,
        },
        "timeout_minutes": 5,
        "max_retries": 0,
    }
    payload.update(overrides)
    return payload


def test_a_job_can_be_created_listed_and_deleted(client: TestClient) -> None:
    response = client.post("/api/automations/jobs", json=job_payload())
    assert response.status_code == 200
    job = response.json()
    assert job["name"] == "Nightly tests"
    assert job["status"] == "active"
    assert job["permissions"]["write_files"] is False

    listed = client.get("/api/automations/jobs").json()
    assert listed["count"] == 1
    assert listed["jobs"][0]["id"] == job["id"]

    fetched = client.get(f"/api/automations/jobs/{job['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["job"]["id"] == job["id"]

    deleted = client.delete(f"/api/automations/jobs/{job['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert client.get(f"/api/automations/jobs/{job['id']}").status_code == 404


def test_a_job_can_be_paused_and_resumed(client: TestClient) -> None:
    job_id = client.post("/api/automations/jobs", json=job_payload()).json()["id"]

    paused = client.post(f"/api/automations/jobs/{job_id}/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    resumed = client.post(f"/api/automations/jobs/{job_id}/resume")
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"


def test_a_job_can_be_patched(client: TestClient) -> None:
    job_id = client.post("/api/automations/jobs", json=job_payload()).json()["id"]

    patched = client.patch(
        f"/api/automations/jobs/{job_id}",
        json={"name": "Renamed", "timeout_minutes": 11},
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["name"] == "Renamed"
    assert body["timeout_minutes"] == 11


def test_an_unknown_job_returns_404(client: TestClient) -> None:
    assert client.get("/api/automations/jobs/nope").status_code == 404
    assert client.patch("/api/automations/jobs/nope", json={"name": "x"}).status_code == 404
    assert client.delete("/api/automations/jobs/nope").status_code == 404
    assert client.post("/api/automations/jobs/nope/pause").status_code == 404
    assert client.post("/api/automations/jobs/nope/resume").status_code == 404
    assert client.post("/api/automations/jobs/nope/run-now").status_code == 404


def test_the_scheduler_status_endpoint_reports_the_queue(client: TestClient) -> None:
    response = client.get("/api/automations/scheduler/status")
    assert response.status_code == 200
    body = response.json()
    assert "queue_depth" in body
    assert "active_interactive" in body
    assert "active_background" in body


# -------------------------------------------------------------- rehydration
async def test_a_job_survives_a_scheduler_restart(tmp_path: Path) -> None:
    """The scheduler is hydrated from SQLite, so a restart keeps the jobs."""
    from backend.storage.db import init_db
    from backend.storage.repository import Repository

    db_path = tmp_path / "rehydrate.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    provider = ScriptedProvider()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)
    registry = ToolRegistry()
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
    )
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )

    first = AutomationScheduler(repository=repository, worker=worker)
    job = await first.create_job(
        name="Persisted job",
        prompt="do something",
        trigger_type=TriggerType.CRON,
        trigger_config={"cron": "0 3 * * *"},
    )
    await first.shutdown()

    # A brand new scheduler (a simulated backend restart) hydrates the job.
    second = AutomationScheduler(repository=repository, worker=worker)
    hydrated = await second.hydrate()

    assert len(hydrated) == 1
    assert hydrated[0]["id"] == job["id"]
    assert hydrated[0]["name"] == "Persisted job"
    assert hydrated[0]["trigger_type"] == "cron"
    assert hydrated[0]["trigger_config"]["cron"] == "0 3 * * *"
    await second.shutdown()


# ---------------------------------------------------------------- run-now
async def test_run_now_completes_end_to_end_and_writes_an_artifact(
    tmp_path: Path,
) -> None:
    """A manual job runs, completes, writes its artifact and notifies."""
    from backend.storage.db import init_db
    from backend.storage.repository import Repository

    db_path = tmp_path / "run_now.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    provider = ScriptedProvider()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)
    registry = ToolRegistry()
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
    )
    bus = EventBus()
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(
        repository=repository, worker=worker, event_bus=bus
    )

    job = await scheduler.create_job(
        name="Manual job",
        prompt="Summarise the repository.",
        profile_id="local",
        trigger_type=TriggerType.MANUAL,
    )

    queue = bus.subscribe("automation")
    run = await scheduler.trigger_now(job["id"])
    assert run is not None
    run_id = run["id"]

    # Wait for the background task to finish.
    for _ in range(100):
        await asyncio.sleep(0.02)
        stored = await repository.get_automation_run(run_id)
        if stored and stored["status"] in {"completed", "failed", "cancelled"}:
            break

    stored = await repository.get_automation_run(run_id)
    assert stored is not None
    assert stored["status"] == "completed", stored.get("error")
    assert stored["summary"] == "Background job finished."
    assert stored["session_id"], "the run must use its own background session"

    # The artifact holds the summary and the logs.
    artifact_path = Path(stored["artifact_path"])
    assert artifact_path.exists()
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert artifact["summary"] == "Background job finished."
    assert artifact["run_id"] == run_id

    # A notification was published over the event bus with full payload.
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    run_updates = [e for e in events if e.type is EventType.AUTOMATION_RUN_UPDATE]
    assert run_updates
    assert run_updates[-1].payload.get("run", {}).get("id") == run_id

    await scheduler.shutdown()


async def test_automation_events_reach_active_ui_session_with_payload(
    tmp_path: Path,
) -> None:
    """Typed automation events carry payloads and reach connected UI sessions."""
    from backend.storage.db import init_db
    from backend.storage.repository import Repository

    db_path = tmp_path / "events.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = ScriptedProvider()
    gateway = ModelGateway(profiles, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
    )
    bus = EventBus()
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(
        repository=repository, worker=worker, event_bus=bus
    )

    ui_queue = bus.subscribe("sess_ui_1")
    job = await scheduler.create_job(name="Broadcast job", prompt="ping")
    event = ui_queue.get_nowait()
    assert event.type is EventType.AUTOMATION_JOB_STATUS
    assert event.payload["job"]["id"] == job["id"]
    assert event.payload["job"]["name"] == "Broadcast job"
    await scheduler.shutdown()


async def test_background_run_uses_p3_and_defers_when_vram_guard_trips(
    tmp_path: Path,
) -> None:
    """Low VRAM defers a P3 background run instead of failing or tripping breakers."""
    from backend.providers.resource_scheduler import ResourceScheduler
    from backend.storage.db import init_db
    from backend.storage.repository import Repository

    db_path = tmp_path / "defer.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = ScriptedProvider()
    resource_scheduler = ResourceScheduler(
        local_slots=1,
        vram_threshold_mb=2048,
        free_vram_probe=lambda: 256,
    )
    gateway = ModelGateway(profiles, router, resource_scheduler=resource_scheduler)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
        resource_scheduler=resource_scheduler,
    )
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(repository=repository, worker=worker)
    job = await scheduler.create_job(
        name="Deferred job",
        prompt="check something",
        profile_id="local",
        trigger_type=TriggerType.MANUAL,
    )
    run = await scheduler.trigger_now(job["id"])
    assert run is not None
    run_id = run["id"]

    for _ in range(100):
        await asyncio.sleep(0.02)
        stored = await repository.get_automation_run(run_id)
        if stored and stored["status"] in {"deferred", "completed", "failed"}:
            break

    stored = await repository.get_automation_run(run_id)
    assert stored is not None
    assert stored["status"] == "deferred"
    assert "256" in stored["error"]
    assert gateway.breaker_for("local").failures == 0
    await scheduler.shutdown()


async def test_background_job_without_project_enforces_least_privilege_policy(
    tmp_path: Path,
) -> None:
    """A job with no project_id still enforces JobPermissions (denies edits)."""
    from backend.storage.db import init_db
    from backend.storage.repository import Repository
    from backend.tools.phase2 import register_phase2_tools

    db_path = tmp_path / "policy.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    provider = ScriptedProvider(
        tool_name="filesystem.edit_file",
        arguments={"path": "a.py", "edits": [{"search": "x", "replace": "y"}]},
    )
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)
    registry = ToolRegistry()
    register_phase2_tools(registry)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
    )
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(repository=repository, worker=worker)
    job = await scheduler.create_job(
        name="Read only job",
        project_id="",
        prompt="inspect",
        profile_id="local",
        permissions=JobPermissions(read_files=True, write_files=False),
    )
    run = await scheduler.trigger_now(job["id"])
    assert run is not None
    run_id = run["id"]

    for _ in range(100):
        await asyncio.sleep(0.02)
        stored = await repository.get_automation_run(run_id)
        if stored and stored["status"] in {"completed", "failed", "waiting_approval"}:
            break

    stored = await repository.get_automation_run(run_id)
    assert stored is not None
    # filesystem.edit_file was denied, not paused for approval or executed.
    assert stored["status"] == "completed", stored.get("error")
    logs = await repository.list_tool_logs(
        (await repository.get_agent_state_for_session(stored["session_id"])).run_id
    )
    assert any(
        entry["tool_name"] == "filesystem.edit_file" and entry["status"] == "error"
        for entry in logs
    )
    await scheduler.shutdown()


async def test_file_watch_trigger_ignores_secrets_and_fires_on_normal_file(
    tmp_path: Path,
) -> None:
    """Watchdog events dispatch safely across threads and skip secret files."""
    from backend.storage.db import init_db
    from backend.storage.repository import Repository

    watch_dir = tmp_path / "watched"
    watch_dir.mkdir()
    db_path = tmp_path / "watch.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = ScriptedProvider()
    gateway = ModelGateway(profiles, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
    )
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(
        repository=repository, worker=worker, debounce_seconds=0.15
    )
    await scheduler.start()
    job = await scheduler.create_job(
        name="Watch job",
        prompt="check change",
        profile_id="local",
        trigger_type=TriggerType.FILE_WATCH,
        trigger_config={"path": str(watch_dir)},
    )

    # Secret files must never trigger a run.
    (watch_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    await asyncio.sleep(0.35)
    assert await repository.list_automation_runs(job["id"]) == []

    # Normal file change triggers a run cleanly on the event loop.
    (watch_dir / "notes.txt").write_text("hello\n", encoding="utf-8")
    runs = []
    for _ in range(40):
        await asyncio.sleep(0.05)
        runs = await repository.list_automation_runs(job["id"])
        if runs and runs[0]["status"] == "completed":
            break

    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    await scheduler.shutdown()


async def test_an_unattended_tier_2_tool_pauses_and_notifies(
    tmp_path: Path,
) -> None:
    """A background job never auto-approves a Tier 2 tool."""
    from backend.storage.db import init_db
    from backend.storage.repository import Repository

    db_path = tmp_path / "approval.db"
    await init_db(db_path)
    repository = Repository(str(db_path))

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        )
    }
    provider = ScriptedProvider(
        tool_name="terminal.execute", arguments={"command": "echo hi"}
    )
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)
    registry = ToolRegistry()
    from backend.tools.phase2 import register_phase2_tools

    register_phase2_tools(registry)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        permission_manager=PermissionManager(),
    )
    bus = EventBus()
    worker = AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    scheduler = AutomationScheduler(
        repository=repository, worker=worker, event_bus=bus
    )

    job = await scheduler.create_job(
        name="Unattended job",
        prompt="Run a command.",
        profile_id="local",
        trigger_type=TriggerType.MANUAL,
        permissions=JobPermissions(
            read_files=True,
            write_files=False,
            execute_commands=True,
            desktop_control=False,
        ),
    )

    run = await scheduler.trigger_now(job["id"])
    run_id = run["id"]

    for _ in range(100):
        await asyncio.sleep(0.02)
        stored = await repository.get_automation_run(run_id)
        if stored and stored["status"] in {
            "waiting_approval",
            "completed",
            "failed",
            "cancelled",
        }:
            break

    stored = await repository.get_automation_run(run_id)
    assert stored is not None
    # The run paused instead of executing the command.
    assert stored["status"] == "waiting_approval", stored.get("error")

    # A notification asks the user to review it.
    notifications = await repository.list_notifications()
    assert notifications, "an approval notification must be created"
    approval = next(
        item for item in notifications if item["kind"] == "approval_required"
    )
    assert approval["run_id"] == run_id

    # The tool was never executed — the run paused instead.
    agent_state = await repository.get_agent_state_for_session(stored["session_id"])
    assert agent_state is not None
    assert agent_state.status.value == "WAITING_APPROVAL"
    assert agent_state.pending_approval is not None
    assert agent_state.pending_approval.tool_call.name == "terminal.execute"

    await scheduler.shutdown()


# ------------------------------------------------------------------- tools
def test_the_automation_tools_are_registered_under_their_pack() -> None:
    registry = ToolRegistry()
    register_automation_tools(registry, publish_pack=True)

    pack = get_pack(PACK_AUTOMATION)
    assert pack is not None
    assert pack.available is True
    assert set(AUTOMATION_READ_TOOL_NAMES + AUTOMATION_MUTATE_TOOL_NAMES).issubset(
        set(pack.tools)
    )

    for name in AUTOMATION_READ_TOOL_NAMES:
        spec = registry.require(name)
        assert spec.pack == PACK_AUTOMATION
        assert spec.tier == 0
        assert spec.permission_tier == TIER_READ

    for name in AUTOMATION_MUTATE_TOOL_NAMES:
        spec = registry.require(name)
        assert spec.pack == PACK_AUTOMATION
        assert spec.tier == 2, "a mutating automation tool needs explicit approval"
        assert spec.permission_tier == TIER_EXECUTE

    policy = PermissionManager().resolve()
    assert policy.tier_of("automation.list_jobs") == TIER_READ
    assert not policy.requires_approval("automation.list_jobs")
    assert policy.requires_approval("automation.create_job")
    assert policy.requires_approval("automation.cancel_job")


def test_the_pre_classifier_detects_automation_prompts() -> None:
    register_automation_tools(ToolRegistry(), publish_pack=True)
    assert PACK_AUTOMATION in classify_prompt("schedule a nightly cleanup")
    assert PACK_AUTOMATION in classify_prompt("set up a cron job")
    assert PACK_AUTOMATION in classify_prompt("automate this report")
    assert PACK_AUTOMATION in classify_prompt("watch folder for new files")
    assert PACK_AUTOMATION not in classify_prompt("hello there")


_ = sys
