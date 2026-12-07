"""Stateful, multi-turn tool-calling loop with pause/resume approval.

The loop is intentionally free of any LangGraph dependency: ``AgentState`` is
the contract a later phase can wrap, and every step is persisted to SQLite so a
run survives a backend restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

from backend.core.context_builder import ContextBuilder
from backend.core.events import EventBus, EventType, make_event
from backend.core.state import (
    AgentState,
    ChatMessage,
    PendingApproval,
    RunStatus,
    StepRecord,
    ToolCall,
    new_id,
    utc_now,
)
from backend.providers.base import ChatRequest, DeltaType, ToolSchema
from backend.providers.gateway import ModelGateway
from backend.security.policy import (
    TIER_EXECUTE,
    TIER_MODIFY,
    TIER_SENSITIVE,
    PermissionManager,
)
from backend.storage.repository import Repository
from backend.tools.context import ExecutionContext, build_context
from backend.tools.registry import ToolRegistry, ToolValidationError

logger = logging.getLogger(__name__)

EventSink = Callable[[AgentState, EventType, dict[str, Any]], Awaitable[None]]

LOOP_REPEAT_LIMIT = 2  # same (tool, args) repeated more than this stops the run

# Tools that mutate the workspace — a shadow checkpoint is created before the
# first one of them runs in a given run.
CHECKPOINT_TRIGGER_TIERS = frozenset({TIER_MODIFY, TIER_EXECUTE, TIER_SENSITIVE})


class Orchestrator:
    """Drives one agent run: model call -> tool call -> persist -> repeat."""

    def __init__(
        self,
        gateway: ModelGateway,
        registry: ToolRegistry,
        repository: Repository,
        event_bus: EventBus | None = None,
        context_builder: ContextBuilder | None = None,
        max_steps: int = 10,
        default_profile_id: str = "",
        event_sink: EventSink | None = None,
        permission_manager: PermissionManager | None = None,
    ) -> None:
        self.gateway = gateway
        self.registry = registry
        self.repository = repository
        self.event_bus = event_bus or EventBus()
        self.context_builder = context_builder or ContextBuilder()
        self.max_steps = max_steps
        self.default_profile_id = default_profile_id
        self.event_sink = event_sink
        self.permission_manager = permission_manager or PermissionManager()
        self._tasks: dict[str, asyncio.Task[AgentState]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Static, per-session data that is pinned into the system prompt.
        self._pinned_project: dict[str, dict[str, Any]] = {}
        # Runs that already got their automatic shadow checkpoint.
        self._checkpointed_runs: set[str] = set()


    def _lock_for(self, run_id: str) -> asyncio.Lock:
        lock = self._locks.get(run_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[run_id] = lock
        return lock

    @staticmethod
    def _sanitize_history(messages: list[ChatMessage]) -> list[ChatMessage]:
        """Ensure prior incomplete/cancelled runs leave no dangling tool_calls."""
        answered_ids = {
            m.tool_call_id for m in messages if m.role == "tool" and m.tool_call_id
        }
        sanitized: list[ChatMessage] = []
        for msg in messages:
            if msg.role == "assistant" and msg.tool_calls:
                matched = [c for c in msg.tool_calls if c.id and c.id in answered_ids]
                if len(matched) == len(msg.tool_calls):
                    sanitized.append(msg)
                elif matched or msg.content:
                    sanitized.append(msg.model_copy(update={"tool_calls": matched}))
            else:
                sanitized.append(msg)
        return sanitized

    # ------------------------------------------------------------------ events
    async def emit(
        self, state: AgentState, event_type: EventType, payload: dict[str, Any] | None = None
    ) -> None:
        event = make_event(event_type, state.run_id, **(payload or {}))
        await self.event_bus.publish(state.session_id, event)
        if self.event_sink:
            await self.event_sink(state, event_type, payload or {})

    # ------------------------------------------------------------------ context
    async def build_execution_context(self, state: AgentState) -> ExecutionContext:
        """Build the :class:`ExecutionContext` for a run.

        The project binding comes from the session row; the static project
        summary is pinned once per session so the KV-cache prefix stays
        byte-identical across tool-loop steps.
        """
        session = await self.repository.get_session(state.session_id)
        project_id = (session or {}).get("project_id") or ""
        if not project_id:
            return build_context(session_id=state.session_id, run_id=state.run_id)

        project = await self.repository.get_project(project_id)
        if not project:
            return build_context(session_id=state.session_id, run_id=state.run_id)

        settings = dict(project.get("settings") or {})
        overrides = dict(project.get("permissions") or {})
        policy = PermissionManager(project_overrides=overrides).resolve()
        resolved_python = str(settings.get("python_interpreter") or "")

        summary = self._pin_project_summary(state.session_id, project)

        return build_context(
            project_root=str(project.get("root") or ""),
            project_id=project_id,
            session_id=state.session_id,
            run_id=state.run_id,
            resolved_python=resolved_python,
            policy=policy,
            project_name=str(project.get("name") or ""),
            project_summary=summary,
            settings=settings,
            env_overrides={
                str(k): str(v) for k, v in (settings.get("env_overrides") or {}).items()
            },
        )

    def _pin_project_summary(
        self,
        session_id: str,
        project: dict[str, Any],
    ) -> dict[str, Any]:
        """Pin the static project summary for a session (once, at first use).

        The pinned block never changes for the lifetime of the session, so the
        KV-cache prefix stays reusable across tool-loop steps and runs.
        """
        summary = self._pinned_project.get(session_id)
        if summary is None:
            summary = self._static_project_summary(project)
            self._pinned_project[session_id] = summary
        return summary

    async def pin_session_project(self, session_id: str) -> None:
        """Resolve and pin the project summary of a session.

        Called before the first model turn so the pinned block is already part
        of the system prompt.
        """
        if session_id in self._pinned_project:
            return
        session = await self.repository.get_session(session_id)
        project_id = (session or {}).get("project_id") or ""
        if not project_id:
            return
        project = await self.repository.get_project(project_id)
        if not project:
            return
        self._pin_project_summary(session_id, project)

    @staticmethod
    def _static_project_summary(project: dict[str, Any]) -> dict[str, Any]:
        """The static block pinned into the system prompt for a project."""
        summary = dict(project.get("summary") or {})
        pinned: dict[str, Any] = {
            "name": str(project.get("name") or ""),
            "root": str(project.get("root") or ""),
        }
        for key in ("languages", "frameworks", "git_branch", "test_framework", "entry_points"):
            if summary.get(key):
                pinned[key] = summary[key]
        python_env = summary.get("python_env") or {}
        if python_env:
            pinned["python_env"] = python_env
        excerpt = summary.get("instructions_excerpt") or ""
        if excerpt:
            pinned["agents_md_excerpt"] = excerpt[:1500]
        return pinned

    def _pinned_metadata(self, state: AgentState) -> dict[str, Any]:
        """Pinned metadata for the system prompt.

        Only static values are included — no counters, no timestamps — so the
        KV-cache prefix is reusable across steps and sessions.
        """
        metadata: dict[str, Any] = {
            "session_id": state.session_id,
            "profile_id": state.profile_id,
        }
        pinned = self._pinned_project.get(state.session_id)
        if pinned:
            metadata["project"] = pinned
        return metadata

    # ------------------------------------------------------------------- start
    async def start_run(
        self,
        session_id: str,
        user_message: str,
        profile_id: str = "",
        run_id: str | None = None,
    ) -> AgentState:
        """Persist the user message, create the state and run the loop."""
        profile = profile_id or self.default_profile_id
        # Pin the static project summary before the first model turn so the
        # KV-cache prefix is identical for every step of the session.
        await self.pin_session_project(session_id)
        prior = self._sanitize_history(await self.repository.list_chat_messages(session_id))
        state = AgentState(
            session_id=session_id,
            profile_id=profile,
            status=RunStatus.RUNNING,
            max_steps=self.max_steps,
            messages=[*prior, ChatMessage(role="user", content=user_message)],
        )
        if run_id:
            state.run_id = run_id
        await self.repository.add_message(
            session_id=session_id, role="user", content=user_message, run_id=state.run_id
        )
        await self.repository.create_run(state.run_id, session_id, profile)
        await self.repository.save_agent_state(state)
        await self.emit(state, EventType.RUN_STARTED, {"profile_id": profile})
        return state

    async def run(self, state: AgentState) -> AgentState:
        """Execute the agent loop for the given state until it settles."""
        try:
            while state.step < state.max_steps:
                if state.status is not RunStatus.RUNNING:
                    break
                state.step += 1
                await self.emit(
                    state, EventType.STEP_STARTED, {"step": state.step, "max_steps": state.max_steps}
                )
                await self.repository.save_agent_state(state)

                content, tool_calls = await self._call_model(state)

                if not tool_calls:
                    if content:
                        await self._append_assistant_message(state, content, [])
                    state.status = RunStatus.COMPLETED
                    break

                await self._append_assistant_message(state, content, tool_calls)

                pending = await self._handle_tool_calls(state, tool_calls)
                if pending is not None:
                    # Pause cleanly: the loop exits and the run waits for the user.
                    state.pending_approval = pending
                    state.status = RunStatus.WAITING_APPROVAL
                    state.touch()
                    await self.repository.save_agent_state(state)
                    await self.emit(
                        state,
                        EventType.APPROVAL_REQUIRED,
                        {
                            "tool_call": pending.tool_call.model_dump(),
                            "tier": pending.tier,
                            "preview": pending.preview,
                        },
                    )
                    return state

                if state.status is not RunStatus.RUNNING:
                    # The loop detector stopped the run.
                    break

                state.touch()
                await self.repository.save_agent_state(state)

            if state.status is RunStatus.RUNNING:
                state.status = RunStatus.COMPLETED
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.RUN_COMPLETED, {"status": state.status.value})
            return state
        except asyncio.CancelledError:
            state.status = RunStatus.CANCELLED
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.RUN_CANCELLED, {"status": state.status.value})
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced to the client as run.failed
            logger.exception("Run %s failed", state.run_id)
            state.status = RunStatus.FAILED
            state.error = str(exc)
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(
                state, EventType.RUN_FAILED, {"error": str(exc), "status": state.status.value}
            )
            return state

    # --------------------------------------------------------------- model call
    async def _call_model(self, state: AgentState) -> tuple[str, list[ToolCall]]:
        """Stream one model turn; returns the text and the tool calls it requested."""
        history = [m for m in state.messages if m.role != "system"]
        # Pinned metadata excludes mutable per-step/per-run counters so llama.cpp
        # can reuse its KV prefix cache across tool-loop turns and session turns.
        metadata = self._pinned_metadata(state)
        messages = self.context_builder.build(history, metadata)
        tools: list[ToolSchema] = self.registry.schemas()
        request = ChatRequest(messages=messages, tools=tools)

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        async for delta in self.gateway.stream_chat(state.profile_id, request):
            if delta.type is DeltaType.TEXT:
                text_parts.append(delta.text)
                await self.emit(state, EventType.TOKEN_DELTA, {"text": delta.text})
            elif delta.type is DeltaType.TOOL_CALL and delta.tool_call is not None:
                call = delta.tool_call
                if not call.id:
                    call = call.model_copy(update={"id": new_id("call")})
                tool_calls.append(call)

        return "".join(text_parts), tool_calls

    async def _append_assistant_message(
        self, state: AgentState, content: str, tool_calls: list[ToolCall]
    ) -> None:
        """One assistant turn: its text and any tool calls it requested."""
        state.messages.append(
            ChatMessage(role="assistant", content=content, tool_calls=tool_calls)
        )
        await self.repository.add_message(
            session_id=state.session_id,
            role="assistant",
            content=content,
            run_id=state.run_id,
            tool_calls=[call.model_dump() for call in tool_calls],
        )

    # -------------------------------------------------------------- tool calls
    async def _handle_tool_calls(
        self, state: AgentState, tool_calls: list[ToolCall]
    ) -> PendingApproval | None:
        """Execute auto-approved tools; return a pending approval when one is due."""
        context = await self.build_execution_context(state)
        for index, call in enumerate(tool_calls):
            spec = self.registry.get(call.name)
            if spec is None:
                await self._record_tool_result(
                    state,
                    call,
                    {"error": f"Unknown tool '{call.name}'"},
                    status="error",
                )
                continue

            tier = self._tier_for(spec, context)
            await self.emit(
                state,
                EventType.TOOL_PROPOSED,
                {
                    "tool_call_id": call.id,
                    "tool_name": call.name,
                    "arguments": call.arguments,
                    "tier": tier,
                    "description": spec.description,
                },
            )

            try:
                spec.validate(call.arguments)
            except ToolValidationError as exc:
                await self._record_tool_result(state, call, {"error": str(exc)}, status="error")
                continue

            repeat_count = state.record_tool_call(call.name, call.arguments)
            if repeat_count > LOOP_REPEAT_LIMIT:
                reflection = (
                    f"Stop repeating tool '{call.name}' with identical arguments "
                    f"(seen {repeat_count} times). Give a different answer instead."
                )
                state.messages.append(ChatMessage(role="system", content=reflection))
                await self.repository.add_message(
                    session_id=state.session_id,
                    role="system",
                    content=reflection,
                    run_id=state.run_id,
                )
                await self._record_tool_result(
                    state, call, {"error": "loop_detected", "reflection": reflection}, status="error"
                )
                state.status = RunStatus.COMPLETED
                return None

            if self._requires_approval(spec, context):
                preview = await self._preview_tool_call(state, call, context)
                state.pending_tool_calls = list(tool_calls[index + 1 :])
                return PendingApproval(
                    tool_call=call,
                    tier=tier,
                    preview=preview,
                )

            await self._execute_tool(state, call, context=context)

        return None

    def _tier_for(self, spec: Any, context: ExecutionContext) -> int:
        """The formal Phase 2 tier of a tool under the active policy."""
        policy = context.policy
        if policy.tool_tiers:
            return policy.tier_of(spec.name)
        return spec.effective_tier

    def _requires_approval(self, spec: Any, context: ExecutionContext) -> bool:
        """Whether the tool must pause for approval under the active policy."""
        policy = context.policy
        if policy.tool_tiers:
            return policy.requires_approval(spec.name)
        return spec.requires_approval

    async def _preview_tool_call(
        self,
        state: AgentState,
        call: ToolCall,
        context: ExecutionContext,
    ) -> dict[str, Any] | None:
        """Compute the pre-approval preview payload (e.g. a unified diff)."""
        try:
            preview = await self.registry.preview(call.name, call.arguments, context=context)
        except Exception as exc:  # noqa: BLE001 - a broken preview must not kill the run
            logger.warning("Preview for tool %s failed: %s", call.name, exc)
            return {"kind": "error", "message": f"Preview failed: {exc}"}
        if preview is None:
            return None
        if not isinstance(preview, dict):
            return {"kind": "text", "content": str(preview)}
        return preview

    async def _maybe_create_checkpoint(
        self,
        state: AgentState,
        call: ToolCall,
        context: ExecutionContext,
    ) -> None:
        """Create a shadow checkpoint before the first mutating tool of a run."""
        if not context.has_project:
            return
        if state.run_id in self._checkpointed_runs:
            return
        tier = self._tier_for(self.registry.require(call.name), context)
        if tier not in CHECKPOINT_TRIGGER_TIERS:
            return

        from backend.projects.git_manager import GitError, GitManager

        manager = GitManager(context.root_path)
        if not manager.is_repo():
            return
        try:
            checkpoint = manager.create_shadow_checkpoint(
                run_id=state.run_id,
                label=f"before {call.name}",
                project_id=context.project_id,
            )
        except GitError as exc:
            logger.warning("Could not create shadow checkpoint: %s", exc)
            return

        stored = await self.repository.create_checkpoint(
            project_id=context.project_id,
            run_id=state.run_id,
            label=checkpoint.label,
            commit_sha=checkpoint.commit_sha,
            files=checkpoint.files,
            checkpoint_id=checkpoint.id,
        )
        self._checkpointed_runs.add(state.run_id)
        await self.emit(
            state,
            EventType.CHECKPOINT_CREATED,
            {
                "checkpoint_id": stored["id"],
                "project_id": context.project_id,
                "label": stored["label"],
                "commit_sha": stored["commit_sha"],
                "files": stored["files"],
            },
        )

    async def _execute_tool(
        self,
        state: AgentState,
        call: ToolCall,
        context: ExecutionContext | None = None,
    ) -> Any:
        if context is None:
            context = await self.build_execution_context(state)
        await self._maybe_create_checkpoint(state, call, context)
        try:
            result = await self.registry.execute(call.name, call.arguments, context=context)
        except Exception as exc:  # noqa: BLE001 - reported to the model as a tool error
            payload = {"error": str(exc)}
            await self._record_tool_result(state, call, payload, status="error")
            return payload
        await self._record_tool_result(state, call, result, status="ok")
        return result

    async def _record_tool_result(
        self,
        state: AgentState,
        call: ToolCall,
        result: Any,
        status: str = "ok",
    ) -> None:
        serialized = result if isinstance(result, (dict, list)) else {"value": result}
        state.messages.append(
            ChatMessage(
                role="tool",
                content=json.dumps(serialized, ensure_ascii=False, default=str),
                name=call.name,
                tool_call_id=call.id,
            )
        )
        await self.repository.add_message(
            session_id=state.session_id,
            role="tool",
            content=json.dumps(serialized, ensure_ascii=False, default=str),
            run_id=state.run_id,
            name=call.name,
            tool_call_id=call.id,
        )
        await self.repository.log_tool_call(
            run_id=state.run_id,
            session_id=state.session_id,
            tool_name=call.name,
            arguments=call.arguments,
            result=serialized,
            status=status,
        )
        state.steps.append(
            StepRecord(
                index=state.step,
                kind="tool",
                tool_name=call.name,
                arguments=call.arguments,
                result=serialized,
                status=status,
                finished_at=utc_now(),
            )
        )
        await self.emit(
            state,
            EventType.TOOL_EXECUTED,
            {
                "tool_call_id": call.id,
                "tool_name": call.name,
                "arguments": call.arguments,
                "result": serialized,
                "status": status,
            },
        )

    # ---------------------------------------------------------------- approval
    async def _resume_remaining_tools(self, state: AgentState) -> AgentState | None:
        """Process any queued tool calls from the paused turn before next model step."""
        remaining = list(state.pending_tool_calls)
        state.pending_tool_calls = []
        if not remaining:
            return None
        next_pending = await self._handle_tool_calls(state, remaining)
        if next_pending is not None:
            state.pending_approval = next_pending
            state.status = RunStatus.WAITING_APPROVAL
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(
                state,
                EventType.APPROVAL_REQUIRED,
                {
                    "tool_call": next_pending.tool_call.model_dump(),
                    "tier": next_pending.tier,
                    "preview": next_pending.preview,
                },
            )
            return state
        if state.status is not RunStatus.RUNNING:
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.RUN_COMPLETED, {"status": state.status.value})
            return state
        return None

    async def approve(self, run_id: str) -> AgentState:
        """Approve the pending tool call and resume the run."""
        async with self._lock_for(run_id):
            state = await self.repository.load_agent_state(run_id)
            if state is None:
                raise KeyError(f"Unknown run: {run_id}")
            if state.status is not RunStatus.WAITING_APPROVAL or state.pending_approval is None:
                raise ValueError(f"Run {run_id} is not waiting for approval")

            pending = state.pending_approval
            state.pending_approval = None
            state.status = RunStatus.RUNNING
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.RUN_RESUMED, {"decision": "approve"})

            context = await self.build_execution_context(state)
            await self._execute_tool(state, pending.tool_call, context=context)
            await self.repository.save_agent_state(state)
            paused_or_stopped = await self._resume_remaining_tools(state)
            if paused_or_stopped is not None:
                return paused_or_stopped
            return await self.run(state)

    async def reject(self, run_id: str, reason: str = "") -> AgentState:
        """Reject the pending tool call, record it and resume the run."""
        async with self._lock_for(run_id):
            state = await self.repository.load_agent_state(run_id)
            if state is None:
                raise KeyError(f"Unknown run: {run_id}")
            if state.status is not RunStatus.WAITING_APPROVAL or state.pending_approval is None:
                raise ValueError(f"Run {run_id} is not waiting for approval")

            pending = state.pending_approval
            state.pending_approval = None
            state.status = RunStatus.RUNNING
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.RUN_RESUMED, {"decision": "reject"})

            payload = {"rejected": True, "tool_name": pending.tool_call.name}
            if reason:
                payload["reason"] = reason
            await self._record_tool_result(state, pending.tool_call, payload, status="rejected")
            await self.repository.save_agent_state(state)
            paused_or_stopped = await self._resume_remaining_tools(state)
            if paused_or_stopped is not None:
                return paused_or_stopped
            return await self.run(state)

    async def cancel(self, run_id: str) -> AgentState:
        """Cancel a run that is in flight or waiting for approval."""
        state = await self.repository.load_agent_state(run_id)
        if state is None:
            raise KeyError(f"Unknown run: {run_id}")
        if state.status in {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}:
            return state
        task = self._tasks.get(run_id)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            loaded = await self.repository.load_agent_state(run_id)
            return loaded or state
        state.pending_approval = None
        state.pending_tool_calls = []
        state.status = RunStatus.CANCELLED
        state.touch()
        await self.repository.save_agent_state(state)
        await self.emit(state, EventType.RUN_CANCELLED, {"status": state.status.value})
        return state

    # ------------------------------------------------------------ background run
    def start_background(self, state: AgentState) -> asyncio.Task[AgentState]:
        """Run the loop as a background task so the HTTP request returns fast."""
        task = asyncio.create_task(self.run(state))
        self._tasks[state.run_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(state.run_id, None))
        return task
