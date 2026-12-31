"""The LangGraph multi-agent workflow (Phase 7).

The graph is::

    plan -> delegate_research -> delegate_code -> delegate_review -> synthesize

Every node delegates through the **existing** orchestrator machinery — the
same :class:`~backend.providers.gateway.ModelGateway`, the same tool registry,
the same project policy and the same
:class:`~backend.providers.resource_scheduler.ResourceScheduler`.  That is
what keeps the Phase 1-6 guarantees intact inside a multi-agent run:

* **secret redaction** — the gateway redacts the request before it leaves the
  process for a cloud provider;
* **VRAM priority** — the gateway acquires the scheduler slot, so a local
  specialist takes one of the single local GPU slots and a cloud specialist
  takes a cloud slot;
* **permissions** — the exposed tool schemas are the registry's schemas for
  the enabled packs minus the tools the project policy denies, and every tool
  call is dispatched through the orchestrator's own handler, so the tier
  checks and the approval flow are the ones the single-agent loop uses.

The **single-GPU constraint** is honoured by the scheduler itself: a local
specialist always waits for the one local slot, while the cloud specialists
of the research node are dispatched concurrently (they take cloud slots, not
the GPU lock).

Resume semantics
----------------
A specialist that needs an approval pauses the *parent* run: the pending
approval is stored on the shared :class:`AgentState` and the run enters
``waiting_approval`` exactly like a single-agent run.  When the user
approves, the workflow is re-entered — the already-finished specialists are
**not** re-run, because their results are cached in
``AgentState.workflow_state``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any, Awaitable, Callable, Iterable, Sequence

from pydantic import BaseModel, Field

from backend.agents.models import (
    AgentProfile,
    SpecialistResult,
    SpecialistStatus,
    WorkflowMode,
    WorkflowRunState,
)
from backend.agents.registry import AgentProfileRegistry
from backend.core.context_builder import estimate_messages_tokens, estimate_tokens
from backend.core.events import EventType
from backend.core.state import AgentState, ChatMessage, ToolCall, new_id
from backend.providers.base import ChatRequest, DeltaType, ToolSchema

logger = logging.getLogger(__name__)

#: The specialist ids the workflow delegates to, in graph order.
RESEARCHER = "researcher"
CODER = "coder"
REVIEWER = "reviewer"

#: The specialists the graph runs, in order.
SPECIALIST_ORDER: tuple[str, ...] = (RESEARCHER, CODER, REVIEWER)

#: How many model turns a single specialist may make.
MAX_SPECIALIST_STEPS = 4

#: The prompt that asks the planner to split the task.
PLANNER_PROMPT = (
    "Split the task into the smallest set of concrete subtasks that a small "
    "team can execute. Reply with one numbered subtask per line and nothing "
    "else. If the task needs a single step, reply with one line."
)

#: The prompt that asks the synthesizer to write the final answer.
SYNTHESIS_PROMPT = (
    "Write the final answer for the user. Combine the specialist findings "
    "into one coherent, concise response — never invent facts that the "
    "specialists did not report."
)


def merge_results(
    current: dict[str, SpecialistResult] | None,
    update: dict[str, SpecialistResult] | None,
) -> dict[str, SpecialistResult]:
    """Merge two result maps (the LangGraph reducer of the state field)."""
    merged = dict(current or {})
    merged.update(update or {})
    return merged


def merge_completed(
    current: list[str] | None, update: list[str] | None
) -> list[str]:
    """Append the finished specialist ids without duplicates."""
    merged = list(current or [])
    for item in update or []:
        if item not in merged:
            merged.append(item)
    return merged


class WorkflowGraphState(BaseModel):
    """The LangGraph state of the workflow.

    The two mutable fields use reducers, so the nodes can return partial
    updates and the graph merges them.
    """

    task: str = ""
    plan: list[str] = Field(default_factory=list)
    results: Annotated[dict[str, SpecialistResult], merge_results] = Field(
        default_factory=dict
    )
    answer: str = ""
    completed: Annotated[list[str], merge_completed] = Field(default_factory=list)


class WorkflowPaused(Exception):
    """Raised when a specialist needs an approval the user must give.

    The pending approval travels with the exception so the caller can store
    it on the shared agent state and pause the run.
    """

    def __init__(self, pending: Any) -> None:
        super().__init__("The workflow needs an approval")
        self.pending = pending


class AgentWorkflow:
    """Runs the multi-agent graph for one orchestrator run.

    The workflow never owns a model of its own — it borrows the
    orchestrator's gateway, registry and policy, so a specialist can do
    exactly what the single-agent loop can do (and no more).
    """

    def __init__(
        self,
        orchestrator: Any,
        profiles: AgentProfileRegistry,
        *,
        emit: Callable[[AgentState, EventType, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.profiles = profiles
        self._emit = emit

    # ------------------------------------------------------------------ events
    async def _publish(
        self, state: AgentState, event_type: EventType, payload: dict[str, Any]
    ) -> None:
        if self._emit is None:
            return
        await self._emit(state, event_type, payload)

    # ------------------------------------------------------------------ helpers
    async def _persist(self, state: AgentState, workflow: WorkflowRunState) -> None:
        """Store the workflow state after every finished specialist.

        The partial results are the resume point: when a specialist pauses
        the run for an approval, the finished specialists are already on
        disk, so the resumed run does not repeat their work.
        """
        state.workflow_state = workflow.to_dict()
        await self.orchestrator.repository.save_agent_state(state)

    def _profile(self, specialist_id: str) -> AgentProfile | None:
        return self.profiles.get(specialist_id)

    def _tool_schemas(
        self,
        state: AgentState,
        profile: AgentProfile,
        context: Any,
    ) -> list[ToolSchema]:
        """The tool schemas of a specialist.

        The specialist's packs are intersected with the packs the session has
        enabled — a specialist never gets a pack the user did not grant — and
        the tools the project policy denies are filtered out, so a denied
        tool cannot leak into the request.
        """
        from backend.tools.packs import normalize_enabled_packs

        enabled = normalize_enabled_packs(state.enabled_packs)
        allowed = normalize_enabled_packs(
            [pack for pack in profile.allowed_packs if pack in enabled]
        )
        if not allowed:
            return []
        denied = set(context.policy.denied) if context is not None else set()
        return self.orchestrator.registry.schemas_for_packs(allowed, denied=denied)

    async def _call_model(
        self,
        state: AgentState,
        profile_id: str,
        messages: list[ChatMessage],
        tools: list[ToolSchema],
    ) -> tuple[str, list[ToolCall]]:
        """One model turn through the orchestrator's gateway.

        The gateway is the single entry point to every provider, so the
        redaction, the fallback chain, the circuit breaker and the resource
        scheduler all apply exactly as they do for a single-agent run.
        """
        profiles = getattr(self.orchestrator.gateway, "profiles", None) or {}
        model_profile = profiles.get(profile_id)
        request = ChatRequest(
            messages=messages,
            tools=tools,
            max_tokens=getattr(model_profile, "max_output_tokens", None) or 2048,
            thinking_budget_tokens=getattr(
                model_profile, "thinking_budget_tokens", None
            ),
        )
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        priority = self.orchestrator.run_priority(state.run_id)
        started = time.monotonic()
        first_token_at: float | None = None
        provider_prompt_tokens: int | None = None
        provider_completion_tokens: int | None = None
        async for delta in self.orchestrator.gateway.stream_chat(
            profile_id, request, priority=priority
        ):
            if delta.type is DeltaType.REASONING or (
                delta.reasoning_text and not delta.text
            ):
                if delta.reasoning_text:
                    if first_token_at is None:
                        first_token_at = time.monotonic()
                    reasoning_parts.append(delta.reasoning_text)
            elif delta.type is DeltaType.TEXT:
                if first_token_at is None:
                    first_token_at = time.monotonic()
                text_parts.append(delta.text)
            elif delta.type is DeltaType.TOOL_CALL and delta.tool_call is not None:
                call = delta.tool_call
                if not call.id:
                    call = call.model_copy(update={"id": new_id("call")})
                tool_calls.append(call)
            elif delta.type is DeltaType.DONE:
                if delta.prompt_tokens is not None:
                    provider_prompt_tokens = delta.prompt_tokens
                if delta.completion_tokens is not None:
                    provider_completion_tokens = delta.completion_tokens

        text = "".join(text_parts)
        record_fn = getattr(self.orchestrator, "_record_model_telemetry", None)
        if callable(record_fn):
            record_fn(
                state,
                prompt_tokens=(
                    provider_prompt_tokens
                    if provider_prompt_tokens is not None
                    else estimate_messages_tokens(messages)
                ),
                completion_tokens=(
                    provider_completion_tokens
                    if provider_completion_tokens is not None
                    else estimate_tokens(text + "".join(reasoning_parts))
                ),
                ttft_ms=int((first_token_at - started) * 1000)
                if first_token_at is not None
                else 0,
                elapsed=time.monotonic() - started,
            )
        return text, tool_calls

    # ------------------------------------------------------------------- nodes
    async def _node_plan(
        self, state: AgentState, graph_state: WorkflowGraphState
    ) -> dict[str, Any]:
        """Split the task into subtasks."""
        messages = [
            ChatMessage(role="system", content=PLANNER_PROMPT),
            ChatMessage(role="user", content=graph_state.task),
        ]
        try:
            text, _ = await self._call_model(state, state.profile_id, messages, [])
        except Exception as exc:  # noqa: BLE001 - a plan failure must not kill the run
            logger.warning("The planner failed: %s", exc)
            text = ""
        subtasks = _parse_plan(text) or [graph_state.task]
        return {"plan": subtasks}

    async def _node_delegate_research(
        self, state: AgentState, graph_state: WorkflowGraphState
    ) -> dict[str, Any]:
        """The research specialist investigates every planned subtask."""
        questions = graph_state.plan or [graph_state.task]
        update = await self._delegate(
            state, graph_state, RESEARCHER, questions, upstream=""
        )
        await self._persist(state, self._to_workflow_state(graph_state, update))
        return update

    async def _node_delegate_code(
        self, state: AgentState, graph_state: WorkflowGraphState
    ) -> dict[str, Any]:
        """The coder specialist implements every planned subtask."""
        upstream = _results_text(graph_state, (RESEARCHER,))
        questions = graph_state.plan or [graph_state.task]
        update = await self._delegate(
            state, graph_state, CODER, questions, upstream=upstream
        )
        await self._persist(state, self._to_workflow_state(graph_state, update))
        return update

    async def _node_delegate_review(
        self, state: AgentState, graph_state: WorkflowGraphState
    ) -> dict[str, Any]:
        """The reviewer specialist reviews the research and the code."""
        upstream = _results_text(graph_state, (RESEARCHER, CODER))
        question = f"Review the work for this task:\n\n{graph_state.task}"
        update = await self._delegate(
            state, graph_state, REVIEWER, [question], upstream=upstream
        )
        await self._persist(state, self._to_workflow_state(graph_state, update))
        return update

    async def _node_synthesize(
        self, state: AgentState, graph_state: WorkflowGraphState
    ) -> dict[str, Any]:
        """Combine the specialist results into the final answer."""
        context = _results_text(graph_state, SPECIALIST_ORDER)
        messages = [
            ChatMessage(role="system", content=SYNTHESIS_PROMPT),
            ChatMessage(role="user", content=context or graph_state.task),
        ]
        try:
            text, _ = await self._call_model(state, state.profile_id, messages, [])
        except Exception as exc:  # noqa: BLE001 - fall back to the raw findings
            logger.warning("The synthesizer failed: %s", exc)
            text = ""
        answer = (text or context or graph_state.task).strip()
        await self._publish(
            state,
            EventType.AGENT_WORKFLOW_COMPLETED,
            {
                "answer_length": len(answer),
                "specialists": list(graph_state.completed),
            },
        )
        return {"answer": answer}

    @staticmethod
    def _to_workflow_state(
        graph_state: WorkflowGraphState, update: dict[str, Any]
    ) -> WorkflowRunState:
        """The persisted workflow state after a node's update.

        The graph merges the node's partial update into its own state; the
        persisted copy needs the same merge, so the update is applied here.
        """
        results = dict(graph_state.results)
        results.update(update.get("results") or {})
        completed = list(graph_state.completed)
        for item in update.get("completed") or []:
            if item not in completed:
                completed.append(item)
        return WorkflowRunState(
            task=graph_state.task,
            plan=list(update.get("plan") or graph_state.plan),
            results=results,
            answer=graph_state.answer,
            workflow_mode=WorkflowMode.MULTI_AGENT,
            completed=completed,
        )

    async def _delegate(
        self,
        state: AgentState,
        graph_state: WorkflowGraphState,
        specialist_id: str,
        questions: Sequence[str],
        upstream: str,
    ) -> dict[str, Any]:
        """Run one specialist over its questions.

        The research specialist's questions are dispatched **concurrently**
        when its profile is a cloud profile (the cloud slots do not hold the
        GPU lock); a local specialist always runs one question at a time,
        because the resource scheduler only has one local GPU slot.
        """
        profile = self._profile(specialist_id)
        if profile is None or not profile.enabled:
            logger.info("The specialist %r is not configured — skipping it", specialist_id)
            return {}

        # A resumed run must not repeat a specialist that already finished.
        if specialist_id in graph_state.completed:
            logger.info("The specialist %r already ran — keeping its result", specialist_id)
            return {}

        model_profile = self.orchestrator.gateway.profiles.get(profile.profile_id)
        is_local = bool(getattr(model_profile, "is_local", True))

        await self._publish(
            state,
            EventType.AGENT_SPECIALIST_STARTED,
            {
                "specialist": specialist_id,
                "profile_id": profile.profile_id,
                "questions": len(questions),
                "is_local": is_local,
            },
        )

        context = await self.orchestrator.build_execution_context(state)
        tools = self._tool_schemas(state, profile, context)

        async def run_question(question: str) -> tuple[str, list[str]]:
            return await self._specialist_turn(
                state, profile, question, upstream, tools, context
            )

        if is_local or len(questions) <= 1:
            # A local specialist takes the single GPU slot — one at a time.
            answers: list[str] = []
            called: list[str] = []
            for question in questions:
                answer, names = await run_question(question)
                answers.append(answer)
                called.extend(names)
        else:
            # Cloud specialists take cloud slots and may run concurrently.
            gathered = await asyncio.gather(
                *(run_question(question) for question in questions)
            )
            answers = [answer for answer, _ in gathered]
            called = [name for _, names in gathered for name in names]

        output = "\n\n".join(answer for answer in answers if answer).strip()
        result = SpecialistResult(
            specialist_id=specialist_id,
            profile_id=profile.profile_id,
            status=SpecialistStatus.COMPLETED,
            output=output,
            tool_calls=sorted(set(called)),
        )
        await self._publish(
            state,
            EventType.AGENT_SPECIALIST_COMPLETED,
            {
                "specialist": specialist_id,
                "profile_id": profile.profile_id,
                "status": result.status.value,
                "output_length": len(output),
            },
        )
        return {"results": {specialist_id: result}, "completed": [specialist_id]}

    async def _specialist_turn(
        self,
        state: AgentState,
        profile: AgentProfile,
        question: str,
        upstream: str,
        tools: list[ToolSchema],
        context: Any,
    ) -> tuple[str, list[str]]:
        """One specialist's model turns (with its tool calls)."""
        system = profile.system_role_prompt or profile.label or profile.id
        if upstream:
            system = f"{system}\n\nContext from the other specialists:\n{upstream}"
        messages = [
            ChatMessage(role="system", content=system),
            ChatMessage(role="user", content=question),
        ]
        tool_names: list[str] = []
        last_text = ""
        for _ in range(MAX_SPECIALIST_STEPS):
            text, tool_calls = await self._call_model(
                state, profile.profile_id, messages, tools
            )
            last_text = text
            if not tool_calls:
                return text, tool_names
            messages.append(
                ChatMessage(role="assistant", content=text, tool_calls=tool_calls)
            )
            before_count = len(state.messages)
            # The orchestrator's own handler applies the tier checks, the
            # denial filter and the approval flow — a specialist gets no
            # special treatment.
            pending = await self.orchestrator.execute_tool_calls(
                state, tool_calls, context
            )
            if pending is not None:
                raise WorkflowPaused(pending)
            recorded_by_id = {
                msg.tool_call_id: msg.content
                for msg in state.messages[before_count:]
                if msg.role == "tool" and msg.tool_call_id
            }
            for call in tool_calls:
                tool_names.append(call.name)
                messages.append(
                    ChatMessage(
                        role="tool",
                        content=recorded_by_id.get(call.id, ""),
                        name=call.name,
                        tool_call_id=call.id,
                    )
                )
        return last_text, tool_names

    # ------------------------------------------------------------------- graph
    def build_graph(self, state: AgentState) -> Any:
        """Build the compiled LangGraph ``StateGraph``.

        The node order is fixed: ``plan -> delegate_research ->
        delegate_code -> delegate_review -> synthesize``.

        A LangGraph node receives only the graph state, so the agent state
        (the run that owns the workflow) is bound into the node closures.
        """
        from langgraph.graph import END, START, StateGraph

        graph = StateGraph(WorkflowGraphState)

        async def plan_node(graph_state: WorkflowGraphState) -> dict[str, Any]:
            # A resumed run keeps its plan — re-planning would change the
            # subtasks the finished specialists already worked on.
            if graph_state.plan:
                return {}
            update = await self._node_plan(state, graph_state)
            await self._persist(state, self._to_workflow_state(graph_state, update))
            return update

        async def research_node(graph_state: WorkflowGraphState) -> dict[str, Any]:
            return await self._node_delegate_research(state, graph_state)

        async def code_node(graph_state: WorkflowGraphState) -> dict[str, Any]:
            return await self._node_delegate_code(state, graph_state)

        async def review_node(graph_state: WorkflowGraphState) -> dict[str, Any]:
            return await self._node_delegate_review(state, graph_state)

        async def synthesize_node(graph_state: WorkflowGraphState) -> dict[str, Any]:
            return await self._node_synthesize(state, graph_state)

        graph.add_node("plan", plan_node)
        graph.add_node("delegate_research", research_node)
        graph.add_node("delegate_code", code_node)
        graph.add_node("delegate_review", review_node)
        graph.add_node("synthesize", synthesize_node)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "delegate_research")
        graph.add_edge("delegate_research", "delegate_code")
        graph.add_edge("delegate_code", "delegate_review")
        graph.add_edge("delegate_review", "synthesize")
        graph.add_edge("synthesize", END)
        return graph.compile()

    # ------------------------------------------------------------------ driver
    async def run(self, state: AgentState) -> WorkflowRunState:
        """Run the whole graph and return the final workflow state."""
        workflow = WorkflowRunState.from_dict(state.workflow_state)
        workflow.workflow_mode = WorkflowMode.MULTI_AGENT
        if not workflow.task:
            workflow.task = _last_user_message(state)

        await self._publish(
            state,
            EventType.AGENT_WORKFLOW_STARTED,
            {"task": workflow.task, "mode": WorkflowMode.MULTI_AGENT.value},
        )

        graph_state = WorkflowGraphState(
            task=workflow.task,
            plan=list(workflow.plan),
            results=dict(workflow.results),
            answer=workflow.answer,
            completed=list(workflow.completed),
        )
        app = self.build_graph(state)
        final = await app.ainvoke(graph_state)
        # LangGraph returns the state as a dict (the model is the input type).
        if isinstance(final, dict):
            final = WorkflowGraphState.model_validate(final)
        workflow.plan = list(final.plan)
        workflow.results = dict(final.results)
        workflow.answer = str(final.answer)
        workflow.completed = list(final.completed)
        state.workflow_state = workflow.to_dict()
        await self.orchestrator.repository.save_agent_state(state)
        return workflow


def _parse_plan(text: str) -> list[str]:
    """Parse the numbered plan of the planner into subtasks.

    The parsing is forgiving: any non-empty line that is not a heading
    becomes a subtask, with the numbering stripped.  An unparsable plan
    yields an empty list, and the caller falls back to the task itself.
    """
    subtasks: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            continue
        stripped = line.lstrip("0123456789. -)\t")
        if not stripped:
            continue
        subtasks.append(stripped)
    return subtasks


def _last_user_message(state: AgentState) -> str:
    """The last user message of the run — the task of the workflow."""
    for message in reversed(state.messages):
        if message.role == "user" and message.content.strip():
            return message.content.strip()
    return ""


def _results_text(
    graph_state: WorkflowGraphState, specialist_ids: Iterable[str]
) -> str:
    """The outputs of the given specialists, joined for the upstream prompt."""
    parts: list[str] = []
    for specialist_id in specialist_ids:
        result = graph_state.results.get(specialist_id)
        if result is not None and result.output:
            parts.append(f"### {specialist_id}\n{result.output}")
    return "\n\n".join(parts)


__all__ = [
    "CODER",
    "REVIEWER",
    "RESEARCHER",
    "SPECIALIST_ORDER",
    "AgentWorkflow",
    "WorkflowGraphState",
    "WorkflowPaused",
]
