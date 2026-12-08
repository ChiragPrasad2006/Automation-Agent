"""Phase 3 — skills system and session-sticky capability packs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.core.state import AgentState
from backend.skills.manager import SkillError, SkillManager, normalize_skill_name
from backend.skills.models import SkillScope
from backend.tools.builtin_phase1 import register_builtin_tools
from backend.tools.context import build_context
from backend.tools.discovery import (
    enable_pack_payload,
    list_packs_payload,
    load_skill_payload,
    register_discovery_tools,
    search_skills_payload,
)
from backend.tools.packs import (
    PACK_DEFINITIONS,
    classify_prompt,
    normalize_enabled_packs,
    pack_for_tool,
)
from backend.tools.phase2 import register_phase2_tools
from backend.tools.registry import ToolRegistry

SKILL_BODY = """---
name: {name}
description: A demo skill used by the Phase 3 tests.
tags: [demo, testing]
recommended_packs: [core]
---

# Demo skill

Follow the demo workflow.
"""


def write_skill(root: Path, name: str, body: str | None = None) -> Path:
    """Write a ``SKILL.md`` file into ``root/<name>/``."""
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    path.write_text(body or SKILL_BODY.format(name=name), encoding="utf-8")
    return path


@pytest.fixture
def global_root(tmp_path: Path) -> Path:
    root = tmp_path / "global"
    root.mkdir()
    write_skill(root, "demo-skill")
    return root


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    write_skill(root / ".agent" / "skills", "project-skill")
    return root


# ------------------------------------------------------------- frontmatter
def test_frontmatter_is_parsed_into_metadata_and_body(global_root: Path) -> None:
    manager = SkillManager(global_root=global_root)
    document = manager.load("demo-skill")

    assert document.metadata.name == "demo-skill"
    assert document.metadata.description.startswith("A demo skill")
    assert document.metadata.tags == ["demo", "testing"]
    assert document.metadata.recommended_packs == ["core"]
    assert document.metadata.scope is SkillScope.GLOBAL
    assert "Follow the demo workflow." in document.instructions
    assert "---" not in document.instructions


def test_a_skill_without_frontmatter_still_parses(tmp_path: Path) -> None:
    root = tmp_path / "global"
    write_skill(root, "plain", "# Plain skill\n\nNo frontmatter here.\n")
    manager = SkillManager(global_root=root)

    document = manager.load("plain")
    assert document.metadata.name == "plain"
    assert "No frontmatter here." in document.instructions


def test_skill_names_cannot_escape_the_workspace() -> None:
    with pytest.raises(SkillError):
        normalize_skill_name("../escape")
    with pytest.raises(SkillError):
        normalize_skill_name("nested/name")
    with pytest.raises(SkillError):
        normalize_skill_name("")


# ------------------------------------------------------------------ scopes
def test_global_and_project_scopes_are_resolved(global_root: Path, project_root: Path) -> None:
    manager = SkillManager(global_root=global_root)

    discovered = manager.discover(project_root)
    scopes = {metadata.name: metadata.scope for metadata in discovered}
    assert scopes["demo-skill"] is SkillScope.GLOBAL
    assert scopes["project-skill"] is SkillScope.PROJECT

    assert manager.load("demo-skill").metadata.scope is SkillScope.GLOBAL
    assert manager.load("project-skill", project_root).metadata.scope is SkillScope.PROJECT


def test_a_project_skill_outside_the_workspace_is_ignored(
    global_root: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    write_skill(outside / ".agent" / "skills", "escape-skill")

    project = tmp_path / "project"
    project.mkdir()
    link = project / ".agent"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):  # pragma: no cover - Windows without privileges
        pytest.skip("symlinks are not available on this host")

    manager = SkillManager(global_root=global_root)
    names = {metadata.name for metadata in manager.discover(project)}
    assert "escape-skill" not in names


def test_an_unknown_skill_raises(global_root: Path) -> None:
    manager = SkillManager(global_root=global_root)
    with pytest.raises(SkillError):
        manager.load("does-not-exist")


# ------------------------------------------------------------------ search
def test_search_ranks_by_keyword_and_tag(global_root: Path, project_root: Path) -> None:
    write_skill(
        global_root,
        "traceback-helper",
        "---\nname: traceback-helper\ndescription: Reads a traceback.\n"
        "tags: [traceback]\n---\n\nRead it.\n",
    )
    manager = SkillManager(global_root=global_root)

    results = manager.search("traceback", project_root)
    assert results
    assert results[0]["name"] == "traceback-helper"
    assert results[0]["score"] > 0

    empty = manager.search("quantum-teleportation", project_root)
    assert empty == []


# ------------------------------------------------------------------- packs
def test_every_pack_tool_is_tagged_and_the_defaults_are_the_core_pack() -> None:
    assert pack_for_tool("filesystem.read_file") == "core"
    assert pack_for_tool("git.get_diff") == "git"
    assert pack_for_tool("terminal.execute") == "execution"
    assert pack_for_tool("filesystem.delete_file") == "file_ops"
    assert pack_for_tool("skills.search") == "meta"
    # An unknown tool falls back to the core pack.
    assert pack_for_tool("custom.unknown") == "core"


def test_registered_tools_carry_exact_pack_tags_and_filter_schemas() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    register_phase2_tools(registry)
    register_discovery_tools(registry)

    for spec in registry.all():
        assert spec.pack == pack_for_tool(spec.name), (
            f"Tool {spec.name} has pack={spec.pack!r}, expected {pack_for_tool(spec.name)!r}"
        )

    initial_names = {
        schema.name for schema in registry.schemas_for_packs(["core", "meta"])
    }
    assert "filesystem.read_file" in initial_names
    assert "models.list_profiles" in initial_names
    assert "tools.list_packs" in initial_names
    assert "git.get_diff" not in initial_names
    assert "terminal.execute" not in initial_names
    assert "tests.run" not in initial_names
    assert "filesystem.delete_file" not in initial_names


def test_the_always_loaded_packs_are_core_and_meta() -> None:
    enabled = normalize_enabled_packs([])
    assert "core" in enabled
    assert "meta" in enabled
    assert PACK_DEFINITIONS["core"].always_loaded is True
    assert PACK_DEFINITIONS["meta"].always_loaded is True


def test_the_pre_classifier_detects_execution_and_git_prompts() -> None:
    assert "execution" in classify_prompt("please run pytest and show the traceback")
    assert "execution" in classify_prompt("which venv should I use?")
    assert "git" in classify_prompt("show me the git diff")
    assert "git" in classify_prompt("which branch am I on?")
    assert classify_prompt("hello there") == []


def test_enabling_a_pack_is_sticky_and_normalised() -> None:
    context = build_context(enabled_packs=["core"], loaded_skills=[])
    payload = enable_pack_payload("git", context)

    assert payload["action"] == "enable_pack"
    assert payload["pack"] == "git"
    assert "git" in payload["enabled_packs"]
    # Enabling the same pack twice does not duplicate it.
    again = enable_pack_payload("git", context)
    assert again["already_enabled"] is False
    assert again["enabled_packs"].count("git") == 1


def test_enabling_an_unknown_pack_is_rejected() -> None:
    context = build_context()
    with pytest.raises(ValueError):
        enable_pack_payload("does-not-exist", context)


def test_list_packs_reports_the_enabled_state() -> None:
    context = build_context(enabled_packs=["git"])
    payload = list_packs_payload(context)

    names = [pack["name"] for pack in payload["packs"]]
    assert "core" in names and "git" in names
    assert payload["enabled_packs"] == ["core", "git", "meta"]
    assert sorted(payload["always_loaded"]) == ["core", "meta"]


# ---------------------------------------------------------- discovery tools
async def test_the_discovery_tools_are_registered_and_auto_execute() -> None:
    registry = ToolRegistry()
    register_discovery_tools(registry)

    assert registry.names() == [
        "skills.load",
        "skills.search",
        "tools.enable_pack",
        "tools.list_packs",
    ]
    for name in registry.names():
        assert registry.require(name).tier == 0
        assert registry.require(name).pack == "meta"


async def test_tools_list_packs_through_the_registry() -> None:
    registry = ToolRegistry()
    register_discovery_tools(registry)
    context = build_context(enabled_packs=["core"])

    result = await registry.execute("tools.list_packs", {}, context=context)
    assert result["enabled_packs"] == ["core", "meta"]
    assert result["count"] == len(PACK_DEFINITIONS)


async def test_tools_enable_pack_through_the_registry() -> None:
    registry = ToolRegistry()
    register_discovery_tools(registry)
    context = build_context(enabled_packs=["core"])

    result = await registry.execute(
        "tools.enable_pack", {"pack_name": "execution"}, context=context
    )
    assert result["action"] == "enable_pack"
    assert "execution" in result["enabled_packs"]


async def test_skills_search_and_load_through_the_registry(
    global_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(global_root=global_root)
    monkeypatch.setattr(
        "backend.tools.discovery.get_skill_manager", lambda: manager
    )

    registry = ToolRegistry()
    register_discovery_tools(registry)
    context = build_context()

    found = await registry.execute("skills.search", {"query": "demo"}, context=context)
    assert found["count"] == 1
    assert found["results"][0]["name"] == "demo-skill"

    loaded = await registry.execute(
        "skills.load", {"skill_name": "demo-skill"}, context=context
    )
    assert loaded["action"] == "load_skill"
    assert loaded["skill"]["name"] == "demo-skill"
    assert loaded["loaded_skills"] == ["demo-skill"]
    assert "Follow the demo workflow." in loaded["instructions"]


def test_load_skill_payload_rejects_an_unknown_skill(
    global_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(global_root=global_root)
    monkeypatch.setattr(
        "backend.tools.discovery.get_skill_manager", lambda: manager
    )
    with pytest.raises(ValueError):
        load_skill_payload("nope", build_context())


def test_search_skills_payload_uses_the_manager(
    global_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(global_root=global_root)
    monkeypatch.setattr(
        "backend.tools.discovery.get_skill_manager", lambda: manager
    )
    payload = search_skills_payload("demo", build_context())
    assert payload["query"] == "demo"
    assert payload["count"] == 1


# ----------------------------------------------------------- session state
async def test_the_session_row_keeps_the_enabled_packs(repository) -> None:
    session = await repository.create_session("packs")
    assert session["enabled_packs"] == []

    await repository.set_session_packs(session["id"], ["core", "git"])
    reloaded = await repository.get_session(session["id"])
    assert reloaded["enabled_packs"] == ["core", "git"]
    assert reloaded["dynamic_discovery_enabled"] is True


async def test_the_agent_state_round_trips_the_discovery_state(repository) -> None:
    state = AgentState(
        session_id="s1",
        enabled_packs=["core", "git"],
        loaded_skills=["debugging"],
    )
    await repository.save_agent_state(state)
    loaded = await repository.load_agent_state(state.run_id)

    assert loaded is not None
    assert loaded.enabled_packs == ["core", "git"]
    assert loaded.loaded_skills == ["debugging"]
    assert loaded.dynamic_discovery_enabled is True


async def test_skill_activations_are_recorded(repository) -> None:
    await repository.record_skill_activation(
        session_id="s1",
        run_id="r1",
        skill_name="debugging",
        scope="global",
        reason="test",
    )
    activations = await repository.list_skill_activations("s1")
    assert len(activations) == 1
    assert activations[0]["skill_name"] == "debugging"
    assert activations[0]["scope"] == "global"


# ------------------------------------------------------ orchestrator wiring
async def test_the_orchestrator_enables_a_pack_and_loads_a_skill(
    repository, global_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model calls the discovery tools: the effects must be sticky."""
    from typing import AsyncIterator

    from backend.config import ModelProfile, ProfileKind
    from backend.core.events import EventBus, EventType
    from backend.core.orchestrator import Orchestrator
    from backend.core.state import ToolCall
    from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
    from backend.providers.gateway import ModelGateway, ProviderRouter

    manager = SkillManager(global_root=global_root)
    monkeypatch.setattr("backend.tools.discovery.get_skill_manager", lambda: manager)

    class ScriptedProvider(ModelProvider):
        name = "scripted"

        def __init__(self) -> None:
            self.turns = 0
            self.requests: list[ChatRequest] = []

        async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
            self.requests.append(request)
            self.turns += 1
            if self.turns == 1:
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id="c1", name="tools.enable_pack", arguments={"pack_name": "git"}
                    ),
                )
            elif self.turns == 2:
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id="c2", name="skills.load", arguments={"skill_name": "demo-skill"}
                    ),
                )
            else:
                yield ProviderDelta(type=DeltaType.TEXT, text="done")
            yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")

    registry = ToolRegistry()
    register_builtin_tools(registry)
    register_phase2_tools(registry)
    register_discovery_tools(registry)

    provider = ScriptedProvider()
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
    bus = EventBus()
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=bus,
        default_profile_id="local",
        skill_manager=manager,
    )

    session = await repository.create_session("discovery")
    queue = bus.subscribe(session["id"])

    state = await orchestrator.start_run(
        session_id=session["id"], user_message="show me the git diff"
    )
    await orchestrator.run(state)

    # The pre-classifier enabled the git pack before step 1.
    assert "git" in state.enabled_packs
    # The model loaded a skill: it is pinned and persisted.
    assert state.loaded_skills == ["demo-skill"]

    session_row = await repository.get_session(session["id"])
    assert "git" in session_row["enabled_packs"]
    assert session_row["loaded_skills"] == ["demo-skill"]

    # The events were published.
    events = []
    while not queue.empty():
        events.append(queue.get_nowait().type)
    assert EventType.PACK_ENABLED in events
    assert EventType.SKILL_LOADED in events

    # The loaded skill is pinned into the system prompt and the git tools
    # are exposed to the model.
    last_request = provider.requests[-1]
    assert "demo-skill" in last_request.messages[0].content
    tool_names = [schema.name for schema in last_request.tools]
    assert "git.get_diff" in tool_names


def test_skill_loads_by_frontmatter_name_when_directory_differs(tmp_path: Path) -> None:
    root = tmp_path / "global"
    write_skill(
        root,
        "Dir_Name",
        "---\nname: friendly-alias\ndescription: Aliased.\n---\n\nBody.\n",
    )
    manager = SkillManager(global_root=root)
    doc = manager.load("friendly-alias")
    assert doc.name == "friendly-alias"
    assert "Body." in doc.instructions


async def test_orchestrator_filters_unloaded_packs_and_repins_skills_on_restart(
    repository, global_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import AsyncIterator

    from backend.config import ModelProfile, ProfileKind
    from backend.core.events import EventBus
    from backend.core.orchestrator import Orchestrator
    from backend.core.state import RunStatus, ToolCall
    from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
    from backend.providers.gateway import ModelGateway, ProviderRouter

    manager = SkillManager(global_root=global_root)
    monkeypatch.setattr("backend.tools.discovery.get_skill_manager", lambda: manager)

    class ScriptedProvider(ModelProvider):
        name = "scripted"

        def __init__(self, start_turn: int = 0) -> None:
            self.turns = start_turn
            self.requests: list[ChatRequest] = []

        async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
            self.requests.append(request)
            self.turns += 1
            if self.turns == 1:
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id="c1", name="tools.enable_pack", arguments={"pack_name": "git"}
                    ),
                )
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id="c2", name="skills.load", arguments={"skill_name": "demo-skill"}
                    ),
                )
            elif self.turns == 2:
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id="c3",
                        name="system.echo_with_approval",
                        arguments={"message": "ok"},
                    ),
                )
            else:
                yield ProviderDelta(type=DeltaType.TEXT, text="all done")
            yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")

    def make_orch(provider: ScriptedProvider) -> Orchestrator:
        registry = ToolRegistry()
        register_builtin_tools(registry)
        register_phase2_tools(registry)
        register_discovery_tools(registry)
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
        return Orchestrator(
            gateway=gateway,
            registry=registry,
            repository=repository,
            event_bus=EventBus(),
            default_profile_id="local",
            skill_manager=manager,
        )

    provider1 = ScriptedProvider(start_turn=0)
    orch1 = make_orch(provider1)
    session = await repository.create_session("restart-test")
    state = await orch1.start_run(session_id=session["id"], user_message="hello world")
    await orch1.run(state)

    assert state.status is RunStatus.WAITING_APPROVAL
    # Turn 1 must not expose git/execution/file_ops tools.
    turn1_tools = {s.name for s in provider1.requests[0].tools}
    assert "git.get_diff" not in turn1_tools
    assert "terminal.execute" not in turn1_tools
    # Turn 2 must expose git (sticky) and pin demo-skill, while still hiding execution.
    turn2_tools = {s.name for s in provider1.requests[1].tools}
    assert "git.get_diff" in turn2_tools
    assert "terminal.execute" not in turn2_tools
    assert "demo-skill" in provider1.requests[1].messages[0].content

    # Simulate backend restart with a fresh Orchestrator instance (empty in-memory caches).
    provider2 = ScriptedProvider(start_turn=2)
    orch2 = make_orch(provider2)
    resumed = await orch2.approve(state.run_id)
    assert resumed.status is RunStatus.COMPLETED
    assert "demo-skill" in provider2.requests[0].messages[0].content
    assert "git.get_diff" in {s.name for s in provider2.requests[0].tools}

