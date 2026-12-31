"""Cookbook checks use a temporary project, SQLite and scripted providers only."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.api.routes.harness import _call
from backend.automation.harness import DEFAULT_REVIEWER, CookbookHarness
from backend.automation.harness_workspace import HarnessWorkspace
from backend.config import ModelProfile
from backend.core.orchestrator import Orchestrator
from backend.core.state import RunStatus, ToolCall
from backend.providers.base import DeltaType, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.providers.resource_scheduler import ResourceDeferred
from backend.storage.db import init_db
from backend.storage.repository import Repository
from backend.tools.phase2 import register_phase2_tools
from backend.tools.registry import ToolRegistry


class Scripted:
    def __init__(self):
        self.requests = []
        self.responses = []

    async def close(self):
        pass

    async def stream_chat(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, ToolCall):
            yield ProviderDelta(type=DeltaType.TOOL_CALL, tool_call=response)
        else:
            yield ProviderDelta(text=response)


@pytest.fixture
async def setup(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "old.txt").write_text("original")
    repo = Repository(str(tmp_path / "db.sqlite"))
    await init_db(repo.db_path)
    project = await repo.create_project(str(root))
    profiles = {
        name: ModelProfile(
            id=name, label=name, kind="openai_compat", is_local=name == "local"
        )
        for name in ("local", DEFAULT_REVIEWER)
    }
    router = ProviderRouter(profiles, llama_manager=None)
    worker, reviewer = Scripted(), Scripted()
    router._providers.update({"local": worker, DEFAULT_REVIEWER: reviewer})
    worker.responses.append(
        '[{"title":"Add answer","acceptance_criteria":["Answer exists"]}]'
    )
    gateway = ModelGateway(profiles, router)
    gateway.redactor.register_secret("sample-vault-value")
    orchestration = Orchestrator(
        gateway, register_phase2_tools(ToolRegistry()), repo, default_profile_id="local"
    )
    harness = CookbookHarness(
        orchestrator=orchestration,
        repository=repo,
        scheduler=AsyncMock(),
        artifact_dir=tmp_path / "artifacts",
    )
    result = await harness.init_goal(
        "Add answer", project["id"], expected_files=["answer.txt"]
    )
    return harness, worker, reviewer, result["task_id"], root


def write_answer(content):
    return ToolCall(
        name="filesystem.create_file",
        arguments={"path": "answer.txt", "content": content, "overwrite": True},
    )


async def test_fail_then_pass_after_fresh_worker_and_restart(setup):
    harness, worker, reviewer, task_id, root = setup
    worker.responses.extend(
        [
            write_answer("sample-vault-value"),
            "First result",
            write_answer("repaired"),
            "Done",
        ]
    )
    reviewer.responses.extend(
        [
            '{"verdict":"FAIL","summary":"Needs work","defects":["Fix the answer"]}',
            '{"verdict":"PASS","summary":"Good","defects":[]}',
        ]
    )
    first = await harness.run_all(task_id)
    assert first["status"] == "waiting_approval"
    assert not reviewer.requests
    assert await harness.run_next_task(task_id) == first
    state = await harness.orchestrator.approve(first["run_id"])
    assert state.status == RunStatus.COMPLETED
    assert state.context_limit == 16384 and state.max_steps == 12
    assert "memory.propose_fact" in state.automation.policy["denied"]
    restarted = CookbookHarness(
        orchestrator=harness.orchestrator,
        repository=harness.repository,
        scheduler=harness.scheduler,
        artifact_dir=harness.directory.parent,
    )
    result = await restarted.reconcile(task_id)
    assert result["status"] == "pending"
    assert "sample-vault-value" not in reviewer.requests[0].model_dump_json()
    assert "answer.txt" in reviewer.requests[0].model_dump_json()
    second = await restarted.run_all(task_id)
    assert second["status"] == "waiting_approval"
    assert second["run_id"] != first["run_id"]
    assert "Fix the answer" in worker.requests[3].messages[-1].content
    assert "First result" not in worker.requests[3].model_dump_json()
    assert "sample-vault-value" not in worker.requests[3].model_dump_json()
    await harness.orchestrator.approve(second["run_id"])
    final = await restarted.run_all(task_id)
    assert final["status"] == "completed"
    assert final["tasks"][0]["passing"] and final["tasks"][0]["attempts"] == 2
    ws = Path(final["worktree"])
    folder = ws / ".agent_harness" / task_id
    assert json.loads((folder / "tasks.json").read_bytes()) == final["tasks"]
    assert (folder / "rubric.json").is_file()
    assert "Fix the answer" in (folder / "progress.md").read_text()
    assert not (root / "answer.txt").exists()
    assert (ws / "answer.txt").read_text() == "repaired"
    assert "answer.txt" in harness._workspace(task_id).git("show", "--stat", "HEAD")


async def test_hard_checks_and_invalid_review_escalate(setup):
    harness, worker, reviewer, task_id, root = setup
    worker.responses.extend(["No edit", "No edit"])
    reviewer.responses.extend(
        [
            '{"verdict":"PASS","summary":"Good","defects":[]}',
            '{"verdict":"PASS","summary":"Good","defects":[],"extra":true}',
        ]
    )
    result = await harness.run_all(task_id)
    assert result["status"] == "escalated"
    assert result["tasks"][0]["attempts"] == 2
    assert "Missing expected file" in result["summary"]
    assert "Invalid reviewer JSON" in result["summary"]
    assert "Missing expected file" in reviewer.requests[0].model_dump_json()
    assert await harness.run_all(task_id) == result
    harness.scheduler.create_notification.assert_awaited_once()


async def test_denial_and_unsafe_paths(setup):
    harness, worker, reviewer, task_id, root = setup
    with pytest.raises(KeyError):
        await harness.status("../outside")
    ws = harness._workspace(task_id)
    with pytest.raises(ValueError):
        ws.expected_path("../outside")
    with pytest.raises(PermissionError):
        ws.expected_path(".agent_harness/" + task_id + "/tasks.json")
    await harness.repository.update_project(
        (await harness.status(task_id))["project_id"],
        permissions={"denied": ["filesystem.create_file", "filesystem.edit_file"]},
    )
    with pytest.raises(PermissionError):
        await harness.run_next_task(task_id)


async def test_deferred_final_review_resumes_without_extra_worker(setup):
    harness, worker, reviewer, task_id, root = setup
    worker.responses.extend(
        [write_answer("first"), "First", write_answer("second"), "Done"]
    )
    reviewer.responses.append(
        '{"verdict":"FAIL","summary":"Fix","defects":["Try again"]}'
    )
    first = await harness.run_all(task_id)
    await harness.orchestrator.approve(first["run_id"])
    second = await harness.run_all(task_id)
    await harness.orchestrator.approve(second["run_id"])
    harness.evaluate_run = AsyncMock(side_effect=ResourceDeferred("Busy"))
    pending = await harness.run_all(task_id)
    assert pending["status"] == "deferred"
    assert pending["tasks"][0]["review_pending"]
    del harness.evaluate_run
    reviewer.responses.append('{"verdict":"PASS","summary":"[SILENT]","defects":[]}')
    result = await harness.run_all(task_id)
    assert result["status"] == "completed"
    assert result["tasks"][0]["attempts"] == 2
    assert result["run_id"] == second["run_id"]
    harness.scheduler.create_notification.assert_not_awaited()


async def test_cancel_active_planning(setup):
    harness, worker, reviewer, task_id, root = setup
    started = asyncio.Event()

    async def blocked(*args):
        started.set()
        await asyncio.Event().wait()

    harness._json = blocked
    planning = asyncio.create_task(harness.init_goal("Goal", str(root)))
    await asyncio.wait_for(started.wait(), 2)
    assert await harness.cancel_active() == 1
    with pytest.raises(asyncio.CancelledError):
        await planning
    assert await harness.cancel_active() == 0


async def test_api_safe_errors_and_reviewer_fallback(setup):
    harness, worker, reviewer, task_id, root = setup
    worker.responses.append('[{"title":"private-plan-input","unexpected":true}]')
    with pytest.raises(HTTPException) as error:
        await _call(harness.init_goal, "Goal", str(root))
    assert error.value.status_code == 422
    assert "private-plan-input" not in error.value.detail
    with pytest.raises(HTTPException) as error:
        await _call(AsyncMock(side_effect=ResourceDeferred("Busy")))
    assert error.value.status_code == 503
    harness.orchestrator.gateway.profiles[DEFAULT_REVIEWER].fallbacks = ["local"]
    with pytest.raises(ValueError, match="fallback"):
        await harness.init_goal("Goal", str(root))


def test_detached_worktree_and_unchanged_source(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    ws = HarnessWorkspace(tmp_path / "isolated")
    ws.git("init", "-q", cwd=source)
    (source / "file.txt").write_text("original\n")
    ws.git("add", "file.txt", cwd=source)
    ws.git("commit", "-qm", "initial", cwd=source)
    (source / "file.txt").write_text("operator changes\n")
    baseline = ws.initialize(source)
    assert (ws.root / "file.txt").read_text() == "original\n"
    (ws.root / "new.txt").write_text("new answer\n")
    (ws.state / "progress.md").write_text("internal\n")
    diff, errors, output = ws.verify(["new.txt"], False, baseline)
    assert not errors
    assert "+new answer" in diff
    assert "progress.md" not in diff
    assert ws.git("rev-parse", "HEAD", cwd=source).strip() == baseline
    assert ws.git("rev-parse", "HEAD").strip() != baseline
    assert (source / "file.txt").read_text() == "operator changes\n"
    assert not (source / "new.txt").exists()


def test_rest_approval_after_restart_continues_run_all(tmp_path):
    from fastapi.testclient import TestClient

    from backend.config import Settings
    from backend.main import create_app

    root = tmp_path / "source"
    root.mkdir()
    settings = Settings(
        _env_file=None,
        AGENT_DB_PATH=tmp_path / "test.db",
        AGENT_DISCORD_ENABLED=False,
        AGENT_DESKTOP_ENABLED=False,
        AGENT_MCP_CONFIG=tmp_path / "no-mcp.yaml",
    )
    profile = "qwen35_9b_q8_64k"
    worker, reviewer = Scripted(), Scripted()
    worker.responses.extend(
        [
            '[{"title":"Add answer","acceptance_criteria":["Answer exists"]}]',
            write_answer("first"),
            "First",
            write_answer("second"),
            "Done",
        ]
    )
    reviewer.responses.extend(
        [
            '{"verdict":"FAIL","summary":"Fix","defects":["Try again"]}',
            '{"verdict":"PASS","summary":"Good","defects":[]}',
        ]
    )
    providers = {profile: worker, DEFAULT_REVIEWER: reviewer}
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.router._providers.update(providers)
        app.state.resource_scheduler._free_vram_probe = lambda: 8000
        initial = client.post(
            "/api/harness/init",
            json={
                "goal": "Add answer",
                "project": str(root),
                "profile_id": profile,
                "expected_files": ["answer.txt"],
            },
        )
        assert initial.status_code == 200, initial.text
        url = "/api/harness/" + initial.json()["task_id"]
        first = client.post(url + "/run-all").json()
        assert first["status"] == "waiting_approval"
        assert first["worktree"] in worker.requests[1].messages[0].content.replace(
            "\\\\", "\\"
        )
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.router._providers.update(providers)
        app.state.resource_scheduler._free_vram_probe = lambda: 8000
        assert client.post("/api/runs/" + first["run_id"] + "/approve").is_success
        second = client.get(url + "/status").json()
        assert (
            second["status"] == "waiting_approval"
            and second["run_id"] != first["run_id"]
        )
        assert client.post("/api/runs/" + second["run_id"] + "/approve").is_success
        result = client.get(url + "/status").json()
        assert result["status"] == "completed"
        assert result["tasks"][0]["attempts"] == 2
        assert (Path(result["worktree"]) / "answer.txt").read_text() == "second"
        assert not (root / "answer.txt").exists()


async def test_multitask_goal_passes_cumulative_diff_without_false_repair(tmp_path):
    """Task 2 reviewer sees both its incremental diff and cumulative goal diff."""
    root = tmp_path / "source"
    root.mkdir()
    (root / "old.txt").write_text("original\n")
    repo = Repository(str(tmp_path / "db.sqlite"))
    await init_db(repo.db_path)
    project = await repo.create_project(str(root))
    profiles = {
        name: ModelProfile(
            id=name, label=name, kind="openai_compat", is_local=name == "local"
        )
        for name in ("local", DEFAULT_REVIEWER)
    }
    router = ProviderRouter(profiles, llama_manager=None)
    worker, reviewer = Scripted(), Scripted()
    router._providers.update({"local": worker, DEFAULT_REVIEWER: reviewer})
    worker.responses.extend(
        [
            json.dumps(
                [
                    {
                        "title": "Add math_utils.py",
                        "acceptance_criteria": ["math_utils.py defines multiply"],
                    },
                    {
                        "title": "Add test_math_utils.py",
                        "acceptance_criteria": ["test_math_utils.py tests multiply"],
                    },
                ]
            ),
            ToolCall(
                name="filesystem.create_file",
                arguments={
                    "path": "math_utils.py",
                    "content": "def multiply(a, b):\n    return a * b\n",
                    "overwrite": True,
                },
            ),
            "Added math_utils.py",
            ToolCall(
                name="filesystem.create_file",
                arguments={
                    "path": "test_math_utils.py",
                    "content": "from math_utils import multiply\nassert multiply(2, 3) == 6\n",
                    "overwrite": True,
                },
            ),
            "Added test_math_utils.py",
        ]
    )
    reviewer.responses.extend(
        [
            '{"verdict":"PASS","summary":"Task 1 ok","defects":[]}',
            '{"verdict":"PASS","summary":"Task 2 ok","defects":[]}',
        ]
    )
    gateway = ModelGateway(profiles, router)
    orchestration = Orchestrator(
        gateway, register_phase2_tools(ToolRegistry()), repo, default_profile_id="local"
    )
    harness = CookbookHarness(
        orchestrator=orchestration,
        repository=repo,
        scheduler=AsyncMock(),
        artifact_dir=tmp_path / "artifacts",
    )
    initial = await harness.init_goal(
        "Add multiply and test",
        project["id"],
        expected_files=["math_utils.py", "test_math_utils.py"],
    )
    task_id = initial["task_id"]
    ws = harness._workspace(task_id)
    rubric = json.loads((ws.state / "rubric.json").read_text(encoding="utf-8"))
    base_sha = rubric["base_commit_sha"]
    assert base_sha == rubric["checkpoint"] and len(base_sha) == 40

    # Task 1
    first = await harness.run_all(task_id)
    assert first["status"] == "waiting_approval"
    await harness.orchestrator.approve(first["run_id"])
    after_t1 = await harness.run_all(task_id)
    assert after_t1["tasks"][0]["passing"] is True
    assert after_t1["tasks"][0]["attempts"] == 1
    assert after_t1["status"] == "waiting_approval"
    assert after_t1["tasks"][1]["id"] == "2"

    # Task 2 completes on attempt 1 with no false repair cycle
    await harness.orchestrator.approve(after_t1["run_id"])
    final = await harness.run_all(task_id)
    assert final["status"] == "completed"
    assert final["tasks"][0]["passing"] and final["tasks"][0]["attempts"] == 1
    assert final["tasks"][1]["passing"] and final["tasks"][1]["attempts"] == 1
    assert len(reviewer.requests) == 2

    # Parse evidence passed to Task 2 reviewer
    prompt_t2 = reviewer.requests[1].messages[0].content
    evidence_t2 = json.loads(prompt_t2.split("\n", 1)[1])
    assert evidence_t2["base_commit_sha"] == base_sha
    assert evidence_t2["modified_files"] == ["math_utils.py", "test_math_utils.py"]
    assert "diff --git a/test_math_utils.py" in evidence_t2["diff"]
    assert "diff --git a/math_utils.py" not in evidence_t2["diff"]
    assert "diff --git a/math_utils.py" in evidence_t2["goal_diff"]
    assert "diff --git a/test_math_utils.py" in evidence_t2["goal_diff"]
