"""Orchestrator: multi-turn tool loop, approval pause/resume, loop detector."""

from __future__ import annotations

import json
from typing import AsyncIterator

from backend.core.events import EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.config import ModelProfile, ProfileKind
from backend.core.state import RunStatus
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.core.state import ToolCall
from backend.tools.builtin_phase1 import register_builtin_tools
from backend.tools.registry import ToolRegistry


class ScriptedProvider(ModelProvider):
    """Replays a scripted list of turns; each turn is (text, tool_calls)."""

    name = "scripted"

    def __init__(
        self, turns: list[tuple[str, list[ToolCall]]], start_index: int = 0
    ) -> None:
        self.turns = turns
        self.calls = start_index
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


async def make_session(repository, title: str = "test") -> str:
    """Sessions are FK-referenced by messages/runs, so create a real one."""
    session = await repository.create_session(title)
    return session["id"]


def build_orchestrator(
    repository,
    turns: list[tuple[str, list[ToolCall]]],
    registry: ToolRegistry | None = None,
    bus: EventBus | None = None,
    start_index: int = 0,
) -> tuple[Orchestrator, ScriptedProvider]:
    reg = registry or ToolRegistry()
    if registry is None:
        register_builtin_tools(reg)
    provider = ScriptedProvider(turns, start_index=start_index)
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
        registry=reg,
        repository=repository,
        event_bus=bus or EventBus(),
        default_profile_id="local",
    )
    return orchestrator, provider


async def test_multi_turn_tool_loop_executes_tool_and_completes(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.get_time", arguments={})]),
        ("The time is available.", []),
    ]
    orchestrator, provider = build_orchestrator(repository, turns)

    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="what time is it?")
    await orchestrator.run(state)

    assert state.status is RunStatus.COMPLETED
    assert provider.calls == 2
    tool_messages = [m for m in state.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    payload = json.loads(tool_messages[0].content)
    assert "iso" in payload

    logs = await repository.list_tool_logs(state.run_id)
    assert logs[0]["tool_name"] == "system.get_time"


async def test_tool_arguments_are_validated_before_execution(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.echo_with_approval", arguments={"message": ""})]),
        ("ok", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)

    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="echo")
    await orchestrator.run(state)

    logs = await repository.list_tool_logs(state.run_id)
    assert logs[0]["status"] == "error"
    assert "Invalid arguments" in logs[0]["result"]["error"]


async def test_tier_two_tool_pauses_the_run_for_approval(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.echo_with_approval", arguments={"message": "hi"})]),
        ("done", []),
    ]
    bus = EventBus()
    orchestrator, provider = build_orchestrator(repository, turns, bus=bus)

    session_id = await make_session(repository)
    queue = bus.subscribe(session_id)
    state = await orchestrator.start_run(session_id=session_id, user_message="echo hi")
    await orchestrator.run(state)

    assert state.status is RunStatus.WAITING_APPROVAL
    assert state.pending_approval is not None
    assert state.pending_approval.tool_call.name == "system.echo_with_approval"
    assert provider.calls == 1  # the loop exited without blocking

    event_types = []
    while not queue.empty():
        event_types.append(queue.get_nowait().type)
    assert EventType.APPROVAL_REQUIRED in event_types


async def test_approval_state_is_persisted_and_survives_a_restart(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.echo_with_approval", arguments={"message": "hi"})]),
        ("done", []),
    ]
    orchestrator, provider = build_orchestrator(repository, turns)

    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="echo hi")
    await orchestrator.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL

    # Simulate a backend restart: a fresh orchestrator reads the state from SQLite.
    restarted, provider2 = build_orchestrator(repository, turns, start_index=1)
    reloaded = await repository.load_agent_state(state.run_id)
    assert reloaded is not None
    assert reloaded.status is RunStatus.WAITING_APPROVAL
    assert reloaded.pending_approval is not None

    resumed = await restarted.approve(state.run_id)
    assert resumed.status is RunStatus.COMPLETED
    tool_messages = [m for m in resumed.messages if m.role == "tool"]
    assert json.loads(tool_messages[0].content) == {"approved_echo": "hi"}


async def test_reject_records_the_rejection_and_resumes(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.echo_with_approval", arguments={"message": "hi"})]),
        ("understood", []),
    ]
    orchestrator, _ = build_orchestrator(repository, turns)
    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="echo hi")
    await orchestrator.run(state)

    resumed = await orchestrator.reject(state.run_id, "not needed")
    assert resumed.status is RunStatus.COMPLETED
    tool_messages = [m for m in resumed.messages if m.role == "tool"]
    assert json.loads(tool_messages[0].content)["rejected"] is True

    logs = await repository.list_tool_logs(state.run_id)
    assert logs[0]["status"] == "rejected"


async def test_loop_detector_stops_repeating_identical_tool_calls(repository) -> None:
    call = ToolCall(id="c1", name="system.get_time", arguments={})
    turns = [("", [call]) for _ in range(5)]
    orchestrator, provider = build_orchestrator(repository, turns)

    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="loop")
    await orchestrator.run(state)

    assert state.status is RunStatus.COMPLETED
    # The same (tool, args) pair must not be executed more than twice.
    logs = await repository.list_tool_logs(state.run_id)
    assert len(logs) <= 3
    assert any(
        "reflection" in str(log["result"]) or log["status"] == "error" for log in logs
    )


async def test_agent_state_round_trips_through_sqlite(repository) -> None:
    orchestrator, _ = build_orchestrator(repository, [("hello", [])])
    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="hi")
    await orchestrator.run(state)

    loaded = await repository.load_agent_state(state.run_id)
    assert loaded is not None
    assert loaded.session_id == session_id
    assert loaded.status is RunStatus.COMPLETED
    assert loaded.messages[0].content == "hi"


async def test_context_builder_keeps_system_prompt_first_and_stable(repository) -> None:
    orchestrator, provider = build_orchestrator(repository, [("hi", [])])
    session_id = await make_session(repository)
    state = await orchestrator.start_run(session_id=session_id, user_message="hello")
    await orchestrator.run(state)

    messages = provider.requests[0].messages
    assert messages[0].role == "system"
    assert "local coding and automation agent" in messages[0].content
    assert messages[1].role == "user"
    assert messages[1].content == "hello"


async def test_multi_turn_session_carries_history_and_keeps_prefix_stable(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.get_time", arguments={})]),
        ("First answer.", []),
        ("Second answer.", []),
    ]
    orchestrator, provider = build_orchestrator(repository, turns)
    session_id = await make_session(repository)

    run1 = await orchestrator.start_run(session_id=session_id, user_message="msg 1")
    await orchestrator.run(run1)

    run2 = await orchestrator.start_run(session_id=session_id, user_message="msg 2")
    await orchestrator.run(run2)

    assert len(provider.requests) == 3
    # System message must remain byte-identical across tool steps and across runs.
    sys0 = provider.requests[0].messages[0].content
    sys1 = provider.requests[1].messages[0].content
    sys2 = provider.requests[2].messages[0].content
    assert sys0 == sys1 == sys2

    run2_user_contents = [m.content for m in provider.requests[2].messages if m.role == "user"]
    assert run2_user_contents == ["msg 1", "msg 2"]


async def test_batch_tool_calls_with_approval_preserve_remaining_tools(repository) -> None:
    turns = [
        (
            "",
            [
                ToolCall(id="c1", name="system.get_time", arguments={}),
                ToolCall(id="c2", name="system.echo_with_approval", arguments={"message": "ok"}),
                ToolCall(id="c3", name="models.list_profiles", arguments={}),
            ],
        ),
        ("All three tools completed.", []),
    ]
    orchestrator, provider = build_orchestrator(repository, turns)
    session_id = await make_session(repository)

    state = await orchestrator.start_run(session_id=session_id, user_message="run batch")
    await orchestrator.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL
    assert len(state.pending_tool_calls) == 1
    assert state.pending_tool_calls[0].id == "c3"

    resumed = await orchestrator.approve(state.run_id)
    assert resumed.status is RunStatus.COMPLETED
    tool_ids = [m.tool_call_id for m in resumed.messages if m.role == "tool"]
    assert tool_ids == ["c1", "c2", "c3"]


async def test_cancel_waiting_run_clears_approval_and_emits_once(repository) -> None:
    turns = [
        ("", [ToolCall(id="c1", name="system.echo_with_approval", arguments={"message": "hi"})]),
    ]
    bus = EventBus()
    orchestrator, _ = build_orchestrator(repository, turns, bus=bus)
    session_id = await make_session(repository)
    queue = bus.subscribe(session_id)

    state = await orchestrator.start_run(session_id=session_id, user_message="wait")
    await orchestrator.run(state)
    assert state.status is RunStatus.WAITING_APPROVAL

    cancelled = await orchestrator.cancel(state.run_id)
    assert cancelled.status is RunStatus.CANCELLED
    assert cancelled.pending_approval is None

    events = []
    while not queue.empty():
        events.append(queue.get_nowait().type)
    assert events.count(EventType.RUN_CANCELLED) == 1
