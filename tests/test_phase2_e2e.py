"""Full Phase 2 orchestrator loop on a real temporary Git project.

The flow mirrors the Phase 2 exit criteria: read a buggy file, propose a
search/replace edit, pause in ``WAITING_APPROVAL`` with the unified diff
persisted in ``AgentState``, approve it, verify that an automatic Git shadow
checkpoint was created and the patch applied, propose a test run, approve it,
see pytest pass, and finally roll the workspace back to the checkpoint.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import AsyncIterator

import pytest

from backend.config import ModelProfile, ProfileKind
from backend.core.events import EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.core.state import RunStatus, ToolCall
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.storage.db import init_db
from backend.storage.repository import Repository
from backend.tools.builtin_phase1 import register_builtin_tools
from backend.tools.phase2 import register_phase2_tools
from backend.tools.registry import ToolRegistry

BUGGY_SOURCE = '''def add(a, b):
    return a - b
'''

FIXED_SOURCE = '''def add(a, b):
    return a + b
'''

TEST_SOURCE = '''from calc import add


def test_add():
    assert add(2, 3) == 5
'''


class ScriptedProvider(ModelProvider):
    """Replays a scripted list of turns; each turn is (text, tool_calls)."""

    name = "scripted"

    def __init__(self, turns: list[tuple[str, list[ToolCall]]]) -> None:
        self.turns = turns
        self.calls = 0
        self.requests: list[ChatRequest] = []

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.requests.append(request)
        index = min(self.calls, len(self.turns) - 1)
        self.calls += 1
        text, tool_calls = self.turns[index]
        if text:
            yield ProviderDelta(type=DeltaType.TEXT, text=text)
        for call in tool_calls:
            yield ProviderDelta(type=DeltaType.TOOL_CALL, tool_call=call)
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=True,
    )
    return completed.stdout


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.email", "agent@example.com")
    git(root, "config", "user.name", "Agent")
    (root / "calc.py").write_text(BUGGY_SOURCE, encoding="utf-8")
    (root / "test_calc.py").write_text(TEST_SOURCE, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-m", "initial")
    return root


@pytest.fixture
async def repository(tmp_path: Path) -> Repository:
    db_path = tmp_path / "phase2.db"
    await init_db(db_path)
    return Repository(str(db_path))


def build_orchestrator(
    repository: Repository,
    turns: list[tuple[str, list[ToolCall]]],
    bus: EventBus | None = None,
) -> tuple[Orchestrator, ScriptedProvider]:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    register_phase2_tools(registry)

    provider = ScriptedProvider(turns)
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
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=bus or EventBus(),
        default_profile_id="local",
    )
    return orchestrator, provider


async def register_project(repository: Repository, project: Path) -> dict:
    """Register the project and bind a session to it."""
    from backend.projects.environment import resolve_interpreter
    from backend.projects.scanner import scan_project

    scan = scan_project(project)
    summary = scan.to_dict()
    summary["python_env"] = resolve_interpreter(project).summary_for_prompt()

    row = await repository.create_project(
        str(project.resolve()),
        name=project.name,
        summary=summary,
        # Point the project at the interpreter that runs this suite so the
        # test-runner tool has pytest available.
        settings={"python_interpreter": sys.executable},
        permissions={"tool_tiers": {}, "auto_approve": [], "denied": []},
    )
    session = await repository.create_session("phase2", project_id=row["id"])
    return {"project": row, "session_id": session["id"]}


async def test_phase2_end_to_end_flow(repository: Repository, project: Path) -> None:
    turns = [
        (
            "",
            [
                ToolCall(
                    id="c1",
                    name="filesystem.read_file",
                    arguments={"path": "calc.py"},
                )
            ],
        ),
        (
            "",
            [
                ToolCall(
                    id="c2",
                    name="filesystem.edit_file",
                    arguments={
                        "path": "calc.py",
                        "edits": [
                            {"search": "    return a - b", "replace": "    return a + b"}
                        ],
                    },
                )
            ],
        ),
        (
            "",
            [ToolCall(id="c3", name="tests.run", arguments={"target": "test_calc.py"})],
        ),
        ("Fixed the bug and the tests pass.", []),
    ]

    bus = EventBus()
    orchestrator, provider = build_orchestrator(repository, turns, bus=bus)
    binding = await register_project(repository, project)
    session_id = binding["session_id"]
    project_id = binding["project"]["id"]

    queue = bus.subscribe(session_id)
    state = await orchestrator.start_run(session_id=session_id, user_message="fix the bug")
    await orchestrator.run(state)

    # --- 1. the read tool ran automatically (tier 0) ----------------------
    assert state.status is RunStatus.WAITING_APPROVAL
    assert state.pending_approval is not None
    assert state.pending_approval.tool_call.name == "filesystem.edit_file"

    # --- 2. the unified diff is attached to the pending approval ----------
    preview = state.pending_approval.preview
    assert preview is not None
    assert preview["kind"] == "diff"
    assert preview["path"] == "calc.py"
    assert "-    return a - b" in preview["diff"]
    assert "+    return a + b" in preview["diff"]

    # --- 3. the pending approval survives a reload from SQLite -----------
    reloaded = await repository.load_agent_state(state.run_id)
    assert reloaded is not None
    assert reloaded.status is RunStatus.WAITING_APPROVAL
    assert reloaded.pending_approval is not None
    assert reloaded.pending_approval.preview is not None
    assert "-    return a - b" in reloaded.pending_approval.preview["diff"]
    # The whole state must stay JSON-serialisable.
    json.dumps(reloaded.model_dump(mode="json"))

    # --- 4. approving applies the patch and creates a checkpoint ---------
    resumed = await orchestrator.approve(state.run_id)
    assert resumed.status is RunStatus.WAITING_APPROVAL
    assert resumed.pending_approval is not None
    assert resumed.pending_approval.tool_call.name == "tests.run"

    assert (project / "calc.py").read_text(encoding="utf-8") == FIXED_SOURCE

    checkpoints = await repository.list_checkpoints(project_id)
    assert len(checkpoints) == 1, "an automatic shadow checkpoint must be created"
    checkpoint = checkpoints[0]
    assert checkpoint["run_id"] == state.run_id
    assert checkpoint["commit_sha"]

    # The checkpoint event was emitted.
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    types = [event.type for event in events]
    assert EventType.CHECKPOINT_CREATED in types

    # --- 5. approving the test run makes pytest pass ----------------------
    finished = await orchestrator.approve(resumed.run_id)
    assert finished.status is RunStatus.COMPLETED

    tool_messages = [m for m in finished.messages if m.role == "tool"]
    test_result = json.loads(tool_messages[-1].content)
    assert "error" not in test_result, test_result
    assert test_result["exit_code"] == 0
    assert test_result["summary"]["passed"] == 1

    # --- 6. rolling back restores the original file -----------------------
    from backend.projects.git_manager import GitManager

    manager = GitManager(project)
    manager.restore_checkpoint(checkpoint["commit_sha"])
    assert (project / "calc.py").read_text(encoding="utf-8") == BUGGY_SOURCE


async def test_project_summary_is_pinned_into_the_system_prompt(
    repository: Repository, project: Path
) -> None:
    """The pinned prefix must stay byte-identical across tool-loop steps."""
    turns = [
        ("", [ToolCall(id="c1", name="filesystem.read_file", arguments={"path": "calc.py"})]),
        ("All done.", []),
    ]
    orchestrator, provider = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)
    session_id = binding["session_id"]

    state = await orchestrator.start_run(session_id=session_id, user_message="look around")
    await orchestrator.run(state)

    assert provider.requests
    system_message = provider.requests[0].messages[0].content
    assert "project" in system_message
    assert project.name in system_message
    # The same session keeps the same prefix across steps.
    if len(provider.requests) > 1:
        assert provider.requests[1].messages[0].content == system_message


async def test_tier_three_tools_always_require_approval(
    repository: Repository, project: Path
) -> None:
    """Even with modify auto-approved, tier 3 still pauses."""
    turns = [
        (
            "",
            [ToolCall(id="c1", name="filesystem.delete_file", arguments={"path": "calc.py"})],
        ),
        ("done", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)
    await repository.update_project(
        binding["project"]["id"],
        permissions={"tool_tiers": {}, "auto_approve": ["filesystem.delete_file"], "denied": []},
    )

    state = await orchestrator.start_run(
        session_id=binding["session_id"], user_message="delete it"
    )
    await orchestrator.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL
    assert state.pending_approval is not None
    assert state.pending_approval.tool_call.name == "filesystem.delete_file"
    assert state.pending_approval.tier == 3


async def test_modify_tools_can_be_auto_approved_per_project(
    repository: Repository, project: Path
) -> None:
    """A project may opt into auto-approving tier 1 modifications."""
    turns = [
        (
            "",
            [
                ToolCall(
                    id="c1",
                    name="filesystem.edit_file",
                    arguments={
                        "path": "calc.py",
                        "edits": [{"search": "a - b", "replace": "a + b"}],
                    },
                )
            ],
        ),
        ("done", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)
    await repository.update_project(
        binding["project"]["id"],
        permissions={"tool_tiers": {}, "auto_approve": ["filesystem.edit_file"], "denied": []},
    )

    state = await orchestrator.start_run(
        session_id=binding["session_id"], user_message="fix it"
    )
    await orchestrator.run(state)
    assert state.status is RunStatus.COMPLETED
    assert (project / "calc.py").read_text(encoding="utf-8") == FIXED_SOURCE


async def test_pending_tool_calls_stay_sequential(
    repository: Repository, project: Path
) -> None:
    """A queued tool after an approval must run after it, in order."""
    turns = [
        (
            "",
            [
                ToolCall(
                    id="c1",
                    name="filesystem.edit_file",
                    arguments={
                        "path": "calc.py",
                        "edits": [{"search": "a - b", "replace": "a + b"}],
                    },
                ),
                ToolCall(id="c2", name="filesystem.read_file", arguments={"path": "calc.py"}),
            ],
        ),
        ("done", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)

    state = await orchestrator.start_run(
        session_id=binding["session_id"], user_message="fix and re-read"
    )
    await orchestrator.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL
    assert len(state.pending_tool_calls) == 1

    resumed = await orchestrator.approve(state.run_id)
    assert resumed.status is RunStatus.COMPLETED
    tool_ids = [m.tool_call_id for m in resumed.messages if m.role == "tool"]
    assert tool_ids == ["c1", "c2"]


async def test_read_tool_output_is_visible_to_the_model(
    repository: Repository, project: Path
) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="filesystem.read_file", arguments={"path": "calc.py"})]),
        ("done", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)

    state = await orchestrator.start_run(
        session_id=binding["session_id"], user_message="read calc.py"
    )
    await orchestrator.run(state)
    assert state.status is RunStatus.COMPLETED
    tool_messages = [m for m in state.messages if m.role == "tool"]
    payload = json.loads(tool_messages[0].content)
    assert payload["path"] == "calc.py"
    assert "return a - b" in payload["content"]


async def test_terminal_command_preview_is_attached(
    repository: Repository, project: Path
) -> None:
    turns = [
        (
            "",
            [
                ToolCall(
                    id="c1",
                    name="terminal.execute",
                    arguments={"command": f'"{sys.executable}" --version'},
                )
            ],
        ),
        ("done", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)

    state = await orchestrator.start_run(
        session_id=binding["session_id"], user_message="print the python version"
    )
    await orchestrator.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL
    preview = state.pending_approval.preview
    assert preview is not None
    assert preview["kind"] == "command"
    assert "--version" in preview["command"]
    assert preview["cwd"]
    assert preview["timeout"] == 60


async def test_denied_tool_is_blocked_without_approval_or_execution(
    repository: Repository, project: Path
) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="filesystem.read_file", arguments={"path": "calc.py"})]),
        ("done", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)
    await repository.update_project(
        binding["project"]["id"],
        permissions={"tool_tiers": {}, "auto_approve": [], "denied": ["filesystem.read_file"]},
    )

    state = await orchestrator.start_run(session_id=binding["session_id"], user_message="read")
    await orchestrator.run(state)
    assert state.status is RunStatus.COMPLETED
    tool_messages = [m for m in state.messages if m.role == "tool"]
    payload = json.loads(tool_messages[0].content)
    assert "denied" in payload["error"].lower()


async def test_checkpoint_not_duplicated_across_orchestrator_restart(
    repository: Repository, project: Path
) -> None:
    turns = [
        (
            "",
            [
                ToolCall(
                    id="c1",
                    name="filesystem.edit_file",
                    arguments={
                        "path": "calc.py",
                        "edits": [{"search": "a - b", "replace": "a + b"}],
                    },
                )
            ],
        ),
        ("", [ToolCall(id="c2", name="tests.run", arguments={"target": "test_calc.py"})]),
        ("done", []),
    ]
    orchestrator1, _ = build_orchestrator(repository, turns)
    binding = await register_project(repository, project)
    project_id = binding["project"]["id"]

    state = await orchestrator1.start_run(session_id=binding["session_id"], user_message="fix")
    await orchestrator1.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL
    paused = await orchestrator1.approve(state.run_id)
    assert paused.status is RunStatus.WAITING_APPROVAL
    assert len(await repository.list_checkpoints(project_id)) == 1

    # Simulate a backend restart with a fresh Orchestrator instance.
    orchestrator2, _ = build_orchestrator(repository, turns[2:])
    finished = await orchestrator2.approve(state.run_id)
    assert finished.status is RunStatus.COMPLETED
    assert len(await repository.list_checkpoints(project_id)) == 1
