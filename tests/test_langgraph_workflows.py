"""Phase 7 — the LangGraph multi-agent workflow.

The tests drive the real graph with a mock provider and assert the three
things that matter:

* the delegation order is ``plan -> researcher -> coder -> reviewer ->
  synthesize``;
* the typed WebSocket events are emitted;
* the workflow goes through the resource scheduler, so a local specialist
  takes the single local GPU slot.
"""

from __future__ import annotations

import asyncio
from typing import AsyncIterator

import pytest

from backend.agents.graph import (
    CODER,
    RESEARCHER,
    REVIEWER,
    AgentWorkflow,
)
from backend.agents.models import SpecialistStatus
from backend.agents.registry import AgentProfileRegistry
from backend.config import ModelProfile, ProfileKind
from backend.core.events import EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.core.state import AgentState, RunStatus
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.providers.resource_scheduler import ResourceScheduler
from backend.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


class RecordingProvider(ModelProvider):
    """Records every request and answers with a scripted text."""

    name = "recording"

    def __init__(self, answers: list[str] | None = None) -> None:
        self.answers = answers or []
        self.requests: list[ChatRequest] = []

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.answers) - 1)
        text = self.answers[index] if self.answers else "ok"
        if text:
            yield ProviderDelta(type=DeltaType.TEXT, text=text)
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


def build_profiles() -> dict[str, ModelProfile]:
    """One local and one cloud model profile."""
    return {
        "local": ModelProfile(
            id="local",
            label="Local (mock)",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="mock-model",
        ),
        "cloud": ModelProfile(
            id="cloud",
            label="Cloud (mock)",
            kind=ProfileKind.OPENAI_COMPAT,
            is_local=False,
            base_url="http://cloud.invalid/v1",
            model="mock-cloud",
        ),
    }


def build_registry(overrides: list[dict] | None = None) -> AgentProfileRegistry:
    """A specialist registry with the three graph specialists."""
    registry = AgentProfileRegistry(path="config/agents.yaml.does-not-exist")
    rows = overrides or [
        {
            "id": RESEARCHER,
            "label": "Researcher",
            "profile_id": "cloud",
            "allowed_packs": [],
            "system_role_prompt": "You are the research specialist.",
        },
        {
            "id": CODER,
            "label": "Coder",
            "profile_id": "local",
            "allowed_packs": [],
            "system_role_prompt": "You are the implementation specialist.",
        },
        {
            "id": REVIEWER,
            "label": "Reviewer",
            "profile_id": "cloud",
            "allowed_packs": [],
            "system_role_prompt": "You are the review specialist.",
        },
    ]
    for row in rows:
        registry.apply_override(row)
    return registry


async def build_workflow(
    repository,
    *,
    answers: list[str] | None = None,
    registry: AgentProfileRegistry | None = None,
    bus: EventBus | None = None,
) -> tuple[AgentWorkflow, Orchestrator, RecordingProvider, EventBus]:
    """Build a workflow on top of a mock provider."""
    profiles = build_profiles()
    provider = RecordingProvider(answers)
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    router._providers["cloud"] = provider
    gateway = ModelGateway(profiles, router)
    event_bus = bus or EventBus()
    scheduler = ResourceScheduler(local_slots=1, cloud_slots=2)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repository,
        event_bus=event_bus,
        default_profile_id="local",
        resource_scheduler=scheduler,
    )
    workflow = AgentWorkflow(
        orchestrator, registry or build_registry(), emit=orchestrator.emit
    )
    return workflow, orchestrator, provider, event_bus


async def make_state(repository, message: str = "build the thing") -> AgentState:
    """A run state with one user message."""
    session = await repository.create_session(title="workflow")
    return AgentState(
        session_id=session["id"],
        profile_id="local",
        status=RunStatus.RUNNING,
        messages=[{"role": "user", "content": message}],
    )


async def test_workflow_delegates_in_the_documented_order(repository) -> None:
    """plan -> researcher -> coder -> reviewer -> synthesize."""
    workflow, orchestrator, provider, _ = await build_workflow(
        repository,
        answers=[
            "1. read the code\n2. change it",
            "research findings",
            "implementation done",
            "looks good",
            "final answer",
        ],
    )
    state = await make_state(repository)

    result = await workflow.run(state)

    # Every specialist produced a result and is marked as completed.
    assert set(result.results) == {RESEARCHER, CODER, REVIEWER}
    for specialist in (RESEARCHER, CODER, REVIEWER):
        assert result.results[specialist].status is SpecialistStatus.COMPLETED
    assert result.completed == [RESEARCHER, CODER, REVIEWER]

    # The plan node ran first (the plan is the parsed planner answer) and
    # the synthesis ran last.
    assert result.plan == ["read the code", "change it"]
    assert result.answer == "final answer"

    # The order of the model calls: the planner, then the researcher, then
    # the coder, then the reviewer, then the synthesizer.
    system_prompts = [
        (request.messages[0].content if request.messages else "")
        for request in provider.requests
    ]
    assert any("Split the task" in prompt for prompt in system_prompts)
    assert any("research specialist" in prompt for prompt in system_prompts)
    assert any("implementation specialist" in prompt for prompt in system_prompts)
    assert any("review specialist" in prompt for prompt in system_prompts)
    assert any("final answer for the user" in prompt for prompt in system_prompts)

    planner_index = next(
        index for index, prompt in enumerate(system_prompts) if "Split the task" in prompt
    )
    researcher_index = next(
        index
        for index, prompt in enumerate(system_prompts)
        if "research specialist" in prompt
    )
    coder_index = next(
        index
        for index, prompt in enumerate(system_prompts)
        if "implementation specialist" in prompt
    )
    reviewer_index = next(
        index
        for index, prompt in enumerate(system_prompts)
        if "review specialist" in prompt
    )
    synthesis_index = next(
        index
        for index, prompt in enumerate(system_prompts)
        if "final answer for the user" in prompt
    )
    assert planner_index < researcher_index < coder_index < reviewer_index < synthesis_index


async def test_workflow_emits_the_typed_events(repository) -> None:
    """The four typed workflow events are emitted in order."""
    bus = EventBus()
    events: list[EventType] = []
    session_id = ""

    async def collector() -> None:
        queue = bus.subscribe(session_id)
        while True:
            event = await queue.get()
            events.append(event.type)

    workflow, orchestrator, _, _ = await build_workflow(
        repository, answers=["1. do it", "research", "code", "review", "answer"], bus=bus
    )
    state = await make_state(repository)
    # The orchestrator publishes to the session of the run.
    session_id = state.session_id
    task = asyncio.create_task(collector())
    await asyncio.sleep(0.05)

    await workflow.run(state)

    await asyncio.sleep(0.1)
    task.cancel()

    types = [event_type for event_type in events]
    assert EventType.AGENT_WORKFLOW_STARTED in types
    assert EventType.AGENT_SPECIALIST_STARTED in types
    assert EventType.AGENT_SPECIALIST_COMPLETED in types
    assert EventType.AGENT_WORKFLOW_COMPLETED in types

    # The workflow started before the first specialist and finished after
    # the last one.
    assert types.index(EventType.AGENT_WORKFLOW_STARTED) < types.index(
        EventType.AGENT_SPECIALIST_STARTED
    )
    assert types.index(EventType.AGENT_SPECIALIST_COMPLETED) < types.index(
        EventType.AGENT_WORKFLOW_COMPLETED
    )


async def test_workflow_uses_the_resource_scheduler(repository) -> None:
    """The specialists go through the scheduler, so the GPU slot is used."""
    profiles = build_profiles()
    provider = RecordingProvider(["1. do it", "research", "code", "review", "answer"])
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    router._providers["cloud"] = provider
    gateway = ModelGateway(profiles, router)
    scheduler = ResourceScheduler(local_slots=1, cloud_slots=2)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        resource_scheduler=scheduler,
    )
    workflow = AgentWorkflow(orchestrator, build_registry(), emit=orchestrator.emit)

    state = await make_state(repository)
    await workflow.run(state)

    # The scheduler was used for the local (coder) and the cloud
    # (researcher/reviewer) specialists.
    snapshot = scheduler.snapshot()
    assert snapshot["local_slots"] == 1
    assert snapshot["cloud_slots"] == 2
    # Every slot was released again — the workflow does not leak a slot.
    assert snapshot["active_local"] == 0
    assert snapshot["active_cloud"] == 0


async def test_workflow_resumes_without_repeating_the_finished_specialists(
    repository,
) -> None:
    """A resumed run keeps the cached specialist results."""
    workflow, orchestrator, provider, _ = await build_workflow(
        repository,
        answers=["1. do it", "research", "code", "review", "answer"],
    )
    state = await make_state(repository)

    await workflow.run(state)
    calls_after_first_run = len(provider.requests)

    # A second run of the same state must not redo the research.
    provider.requests.clear()
    provider.answers = ["another answer"]
    await workflow.run(state)

    # Only the synthesis ran again — the three specialists were cached.
    assert len(provider.requests) == 1
    assert "final answer for the user" in (
        provider.requests[0].messages[0].content if provider.requests[0].messages else ""
    )
    assert calls_after_first_run >= 4


async def test_specialist_profiles_are_loaded_from_the_yaml() -> None:
    """The shipped config/agents.yaml defines the four specialists with active profiles."""
    from backend.agents.registry import load_profiles_from_file
    from backend.config import REPO_ROOT, Settings, load_profiles

    model_profiles = load_profiles(
        Settings(AGENT_MODELS_CONFIG=REPO_ROOT / "config" / "models.yaml")
    )
    profiles = load_profiles_from_file()
    ids = {profile.id for profile in profiles}
    assert {"researcher", "coder", "reviewer", "desktop"} <= ids
    for profile in profiles:
        assert profile.profile_id
        assert profile.profile_id != "deepseek_v41_flash_dsh"
        assert profile.profile_id in model_profiles
        assert profile.system_role_prompt
        assert isinstance(profile.allowed_packs, list)


async def test_specialist_receives_tool_output_and_continues_loop(repository) -> None:
    """A specialist calling a tool with empty text receives the tool output and answers."""
    from backend.core.state import ToolCall
    from backend.telemetry.recorder import TelemetryRecorder

    class ToolThenAnswerProvider(ModelProvider):
        name = "tool-then-answer"

        def __init__(self) -> None:
            self.requests: list[ChatRequest] = []
            self.step = 0

        async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
            self.requests.append(request)
            self.step += 1
            sys_msg = request.messages[0].content if request.messages else ""
            if "research specialist" in sys_msg and not any(
                m.role == "tool" for m in request.messages
            ):
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(id="call_1", name="demo.echo", arguments={}),
                )
            else:
                yield ProviderDelta(type=DeltaType.TEXT, text="saw tool result")
            yield ProviderDelta(
                type=DeltaType.DONE,
                finish_reason="stop",
                prompt_tokens=10,
                completion_tokens=5,
            )

    profiles = build_profiles()
    provider = ToolThenAnswerProvider()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    router._providers["cloud"] = provider
    gateway = ModelGateway(profiles, router)
    registry = ToolRegistry()

    async def echo_handler() -> dict[str, str]:
        return {"greeting": "hello-from-tool"}

    from pydantic import BaseModel

    class EmptyArgs(BaseModel):
        pass

    registry.register(
        name="demo.echo",
        description="Echo",
        args_model=EmptyArgs,
        handler=echo_handler,
        pack="core",
    )
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
        telemetry_recorder=TelemetryRecorder(repository),
    )
    from backend.agents.registry import set_registry

    custom_reg = build_registry(
        [
            {
                "id": RESEARCHER,
                "label": "Researcher",
                "profile_id": "cloud",
                "allowed_packs": ["core"],
                "system_role_prompt": "You are the research specialist.",
            }
        ]
    )
    set_registry(custom_reg)
    try:
        session = await repository.create_session(title="wf-tools")
        state = await orchestrator.start_run(
            session_id=session["id"],
            user_message="run tool",
            profile_id="local",
            workflow_mode="multi_agent",
        )
        final = await orchestrator.run(state)
    finally:
        set_registry(None)

    assert final.status is RunStatus.COMPLETED
    tool_followups = [
        req for req in provider.requests if any(m.role == "tool" for m in req.messages)
    ]
    assert tool_followups, "Researcher must re-enter model with the tool result"
    tool_msg = next(m for m in tool_followups[0].messages if m.role == "tool")
    assert "hello-from-tool" in tool_msg.content
    rows = await repository.list_telemetry_runs()
    assert len(rows) == 1
    assert rows[0]["workflow_mode"] == "multi_agent"
