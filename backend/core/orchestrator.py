"""Stateful, multi-turn tool-calling loop with pause/resume approval.

The loop is intentionally free of any LangGraph dependency: ``AgentState`` is
the contract a later phase can wrap, and every step is persisted to SQLite so a
run survives a backend restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

from backend.core.context_builder import (
    DEFAULT_CONTEXT_LENGTH,
    ContextBuilder,
    estimate_messages_tokens,
    estimate_tool_schema_tokens,
    estimate_tokens,
)
from backend.core.events import EventBus, EventType, make_event
from backend.core.state import (
    AgentState,
    AutomationContext,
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
from backend.providers.privacy import SecretRedactor
from backend.providers.resource_scheduler import (
    BACKGROUND_PRIORITIES,
    Priority,
    ResourceDeferred,
)
from backend.security.policy import (
    TIER_EXECUTE,
    TIER_MODIFY,
    TIER_SENSITIVE,
    PermissionManager,
    PermissionPolicy,
)
from backend.skills.manager import SkillManager, get_skill_manager
from backend.storage.repository import Repository
from backend.tools.context import ExecutionContext, build_context
from backend.tools.packs import (
    ALWAYS_LOADED_PACKS,
    classify_prompt,
    get_pack,
    normalize_enabled_packs,
)
from backend.tools.registry import ToolRegistry, ToolValidationError

logger = logging.getLogger(__name__)

EventSink = Callable[[AgentState, EventType, dict[str, Any]], Awaitable[None]]

# The same (tool, canonical args) pair repeated this many times injects a
# reflection hint; repeated once more the run stops cleanly.
LOOP_REPEAT_LIMIT = 2
LOOP_STOP_LIMIT = 3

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
        skill_manager: SkillManager | None = None,
        dynamic_discovery_enabled: bool = True,
        redactor: SecretRedactor | None = None,
        resource_scheduler: Any = None,
        automation_scheduler: Any = None,
        automation_worker: Any = None,
        memory_manager: Any = None,
        telemetry_recorder: Any = None,
        vram_provider: Any = None,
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
        self.skill_manager = skill_manager or get_skill_manager()
        self.dynamic_discovery_enabled = dynamic_discovery_enabled
        self.redactor = redactor or SecretRedactor()
        # Phase 6 — the priority resource scheduler.  Interactive runs use
        # P1; a background automation run uses P3.
        self.resource_scheduler = resource_scheduler
        # Phase 6 — the automation scheduler (exposed to the automation tools).
        self.automation_scheduler = automation_scheduler
        # Phase 7 — the automation worker.  It owns the post-resume hook that
        # syncs a paused background run's parent ``automation_runs`` row once
        # the user approves or rejects the pending tool call in Chat.
        self.automation_worker = automation_worker
        # Phase 7 — the durable project memory.  Only the **approved** facts
        # are injected into the pinned context section.
        self.memory_manager = memory_manager
        # Phase 7 — the telemetry recorder and the VRAM probe used for the
        # peak-VRAM metric of a run.
        self.telemetry_recorder = telemetry_recorder
        self.vram_provider = vram_provider
        # The per-run telemetry metrics, flushed when the run finishes.
        self._telemetry_metrics: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task[AgentState]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Static, per-session data that is pinned into the system prompt.
        self._pinned_project: dict[str, dict[str, Any]] = {}
        # The pinned skill instructions of every session (sorted by name).
        self._pinned_skills: dict[str, list[dict[str, str]]] = {}
        # Runs that already got their automatic shadow checkpoint.
        self._checkpointed_runs: set[str] = set()
        # Phase 6 — per-session overrides used by the automation worker:
        # a stricter permission policy and an alternate project root (the
        # git worktree the background job runs inside).
        self._session_policies: dict[str, PermissionPolicy] = {}
        self._session_roots: dict[str, str] = {}
        # The priority of every in-flight run (default: interactive).
        self._run_priorities: dict[str, Priority] = {}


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
    def set_session_policy(
        self, session_id: str, policy: PermissionPolicy | None
    ) -> None:
        """Override the permission policy of a session.

        The automation worker uses this to apply a job's least-privilege
        permissions instead of the project defaults.
        """
        if policy is None:
            self._session_policies.pop(session_id, None)
        else:
            self._session_policies[session_id] = policy

    def set_session_root(self, session_id: str, root: str) -> None:
        """Override the project root of a session (a git worktree)."""
        if root:
            self._session_roots[session_id] = str(root)
        else:
            self._session_roots.pop(session_id, None)

    async def build_execution_context(self, state: AgentState) -> ExecutionContext:
        """Build the :class:`ExecutionContext` for a run.

        The project binding comes from the session row; the static project
        summary is pinned once per session so the KV-cache prefix stays
        byte-identical across tool-loop steps.
        """
        automation = state.automation
        if automation is not None:
            policy = PermissionPolicy.from_dict(automation.policy)
            if automation.allowed_tools is not None:
                # A tool can appear during an approval pause, e.g. via MCP discovery.
                policy.denied.update(set(self.registry.names()).difference(automation.allowed_tools))
            self.set_session_policy(state.session_id, policy)
            self.set_session_root(state.session_id, automation.root)
            self._run_priorities[state.run_id] = Priority(automation.priority)
        session = await self.repository.get_session(state.session_id)
        project_id = (session or {}).get("project_id") or ""
        project = await self.repository.get_project(project_id) if project_id else None
        if not project:
            # Even without a bound project, background sessions carry per-session
            # policies, worktree roots, and access to the automation scheduler.
            policy = self._session_policies.get(
                state.session_id, self.permission_manager.resolve()
            )
            project_root = self._session_roots.get(state.session_id, "")
            return build_context(
                project_root=project_root,
                session_id=state.session_id,
                run_id=state.run_id,
                policy=policy,
                enabled_packs=list(state.enabled_packs),
                loaded_skills=list(state.loaded_skills),
                automation_scheduler=self.automation_scheduler,
                memory_manager=self.memory_manager,
            )

        settings = dict(project.get("settings") or {})
        overrides = dict(project.get("permissions") or {})
        policy = PermissionManager(project_overrides=overrides).resolve()
        # Project revocations apply even to a previously paused job.
        job_policy = self._session_policies.get(state.session_id)
        if job_policy is not None:
            job_policy.denied.update(policy.denied)
            policy = job_policy
        resolved_python = str(settings.get("python_interpreter") or "")

        summary = self._pin_project_summary(state.session_id, project)

        # Phase 6 — a background session runs inside a git worktree.
        project_root = (
            state.automation.root if state.automation is not None
            else self._session_roots.get(state.session_id) or str(project.get("root") or "")
        )

        return build_context(
            project_root=project_root,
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
            enabled_packs=list(state.enabled_packs),
            loaded_skills=list(state.loaded_skills),
            automation_scheduler=self.automation_scheduler,
            memory_manager=self.memory_manager,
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
            if session_id in self._session_roots:
                summary["root"] = self._session_roots[session_id]
            self._pinned_project[session_id] = summary
        return summary

    async def pin_session_project(self, session_id: str) -> None:
        """Resolve and pin the project summary of a session.

        Called before the first model turn so the pinned block is already part
        of the system prompt.
        """
        if session_id in self._pinned_project:
            await self.refresh_pinned_memory(session_id)
            return
        session = await self.repository.get_session(session_id)
        project_id = (session or {}).get("project_id") or ""
        if not project_id:
            return
        project = await self.repository.get_project(project_id)
        if not project:
            return
        self._pin_project_summary(session_id, project)
        await self.refresh_pinned_memory(session_id)

    async def refresh_pinned_memory(self, session_id: str) -> None:
        """Refresh the approved project facts inside the pinned block.

        Only the **approved** facts are injected.  They are sorted by
        ``(category, id)``, so the same set of facts always renders the same
        bytes and the KV-cache prefix stays reusable.  The block carries no
        identifier and no timestamp — a timestamp in the pinned prefix would
        change it on every write.

        A new approval changes the pinned prefix, exactly like loading a
        skill does: it is a sanctioned one-time invalidation.
        """
        pinned = self._pinned_project.get(session_id)
        if pinned is None or self.memory_manager is None:
            return
        session = await self.repository.get_session(session_id)
        project_id = str((session or {}).get("project_id") or "")
        facts = (
            await self.memory_manager.approved(project_id) if project_id else []
        )
        block = self.memory_manager.pinned_block(facts)
        # A copy — the cached summary must not be mutated in place.
        updated = {k: v for k, v in pinned.items() if k != "memory"}
        if block:
            updated["memory"] = block
        self._pinned_project[session_id] = updated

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

    # ------------------------------------------------------------------ skills
    async def _session_project_root(self, session_id: str) -> str:
        """The project root bound to a session (empty when unbound)."""
        session = await self.repository.get_session(session_id)
        project_id = (session or {}).get("project_id") or ""
        if not project_id:
            return ""
        project = await self.repository.get_project(project_id)
        return str((project or {}).get("root") or "")

    def _pin_skills(
        self,
        session_id: str,
        skill_names: list[str],
        project_root: str = "",
    ) -> list[dict[str, str]]:
        """Pin the instructions of the loaded skills (sorted by name).

        The block is deterministic: the skills are sorted by name, so the
        pinned prefix never jitters between steps.
        """
        pinned: list[dict[str, str]] = []
        for name in sorted({str(skill) for skill in skill_names if skill}):
            try:
                document = self.skill_manager.load(name, project_root)
            except Exception as exc:  # noqa: BLE001 - a broken skill must not kill the run
                logger.warning("Could not load skill %s: %s", name, exc)
                continue
            pinned.append({"name": document.name, "instructions": document.instructions})
        self._pinned_skills[session_id] = pinned
        return pinned

    def _pinned_skill_block(self, session_id: str) -> list[dict[str, str]]:
        """The skills pinned into the system prompt of a session."""
        return list(self._pinned_skills.get(session_id) or [])

    async def _ensure_pinned_skills(self, state: AgentState) -> list[dict[str, str]]:
        """Repopulate pinned skills from disk when resuming after a restart."""
        if state.loaded_skills and state.session_id not in self._pinned_skills:
            project_root = await self._session_project_root(state.session_id)
            return self._pin_skills(state.session_id, state.loaded_skills, project_root)
        return self._pinned_skill_block(state.session_id)

    # ------------------------------------------------------------------- packs
    def _resolve_enabled_packs(
        self,
        session: dict[str, Any],
        user_message: str = "",
    ) -> list[str]:
        """The sticky pack set of a session.

        The packs stored on the session row are kept (sticky), the ones the
        deterministic pre-classifier detects in the prompt are added, and the
        always-loaded packs are always present.
        """
        stored = list(session.get("enabled_packs") or [])
        detected = classify_prompt(user_message)
        return normalize_enabled_packs([*stored, *detected])

    def _active_tool_schemas(
        self,
        state: AgentState,
        context: ExecutionContext | None = None,
    ) -> list[ToolSchema]:
        """The tool schemas exposed to the model for this step.

        Only the enabled packs contribute schemas, and a tool denied by the
        project policy is never exposed.
        """
        denied = set(context.policy.denied) if context is not None else set()
        if not state.dynamic_discovery_enabled:
            # The Phase 1/2 fallback: every registered tool is exposed.
            return [
                schema
                for schema in self.registry.schemas()
                if schema.name not in denied
            ]
        packs = normalize_enabled_packs(state.enabled_packs)
        return self.registry.schemas_for_packs(packs, denied=denied)

    def _context_length(self, profile_id: str) -> int:
        """The context window of the active model profile."""
        profiles = getattr(self.gateway, "profiles", None) or {}
        profile = profiles.get(profile_id)
        ctx = getattr(profile, "ctx_size", None) if profile is not None else None
        try:
            value = int(ctx) if ctx else 0
        except (TypeError, ValueError):
            value = 0
        return value or DEFAULT_CONTEXT_LENGTH

    # ------------------------------------------------------------------- start
    async def start_run(
        self,
        session_id: str,
        user_message: str,
        profile_id: str = "",
        run_id: str | None = None,
        priority: Priority | int = Priority.P1_INTERACTIVE,
        workflow_mode: str = "single",
    ) -> AgentState:
        """Persist the user message, create the state and run the loop."""
        profile = profile_id or self.default_profile_id
        # Pin the static project summary before the first model turn so the
        # KV-cache prefix is identical for every step of the session.
        await self.pin_session_project(session_id)

        session = await self.repository.get_session(session_id) or {}
        # Session-sticky discovery state: the packs stored on the session row
        # are kept, the deterministic pre-classifier may add more.
        enabled_packs = self._resolve_enabled_packs(session, user_message)
        loaded_skills = sorted({str(s) for s in (session.get("loaded_skills") or []) if s})
        dynamic_discovery = bool(
            session.get("dynamic_discovery_enabled", self.dynamic_discovery_enabled)
        )
        project_root = await self._session_project_root(session_id)
        policy = self._session_policies.get(session_id)
        automation = None
        if policy is not None:
            project_root = self._session_roots.get(session_id, project_root)
            project_id = session.get("project_id")
            if project_id:
                project = await self.repository.get_project(project_id)
                overrides = (project or {}).get("permissions") or {}
                policy.denied.update(PermissionManager(project_overrides=overrides).resolve().denied)
            automation = AutomationContext(
                policy=policy.to_dict(), root=project_root, priority=int(priority)
            )
        self._pin_skills(session_id, loaded_skills, project_root)

        prior = self._sanitize_history(await self.repository.list_chat_messages(session_id))
        state = AgentState(
            session_id=session_id,
            profile_id=profile,
            status=RunStatus.RUNNING,
            max_steps=self.max_steps,
            messages=[*prior, ChatMessage(role="user", content=user_message)],
            enabled_packs=enabled_packs,
            loaded_skills=loaded_skills,
            dynamic_discovery_enabled=dynamic_discovery,
            workflow_mode=str(workflow_mode or "single"),
            automation=automation,
        )
        if run_id:
            state.run_id = run_id
        # Phase 6 — the priority of this run (P1 interactive, P3 background).
        self._run_priorities[state.run_id] = Priority(int(priority))
        await self.repository.add_message(
            session_id=session_id, role="user", content=user_message, run_id=state.run_id
        )
        await self.repository.create_run(state.run_id, session_id, profile)
        if session:
            await self.repository.update_session(
                session_id,
                enabled_packs=enabled_packs,
                loaded_skills=loaded_skills,
                dynamic_discovery_enabled=dynamic_discovery,
            )
        await self.repository.save_agent_state(state)
        await self.emit(state, EventType.RUN_STARTED, {"profile_id": profile})
        # Announce non-always-loaded packs that the pre-classifier just enabled.
        previously_enabled = set(session.get("enabled_packs") or []) | set(ALWAYS_LOADED_PACKS)
        for pack_name in enabled_packs:
            if pack_name not in previously_enabled:
                await self.emit(
                    state,
                    EventType.PACK_ENABLED,
                    {
                        "pack": pack_name,
                        "enabled_packs": enabled_packs,
                        "source": "pre-classifier",
                    },
                )
        return state

    async def run(self, state: AgentState) -> AgentState:
        """Execute the agent loop for the given state until it settles."""
        try:
            if state.workflow_mode == "multi_agent":
                return await self._run_workflow(state)
            while state.step < state.max_steps:
                if state.status is not RunStatus.RUNNING:
                    break
                state.step += 1
                await self.emit(
                    state, EventType.STEP_STARTED, {"step": state.step, "max_steps": state.max_steps}
                )
                await self.repository.save_agent_state(state)

                # Phase 6 — a background run yields the GPU when an
                # interactive request is waiting for it.
                await self._yield_to_interactive(state)

                context = await self.build_execution_context(state)
                content, tool_calls = await self._call_model(state, context)

                if not tool_calls:
                    if content:
                        await self._append_assistant_message(state, content, [])
                    state.status = RunStatus.COMPLETED
                    break

                await self._append_assistant_message(state, content, tool_calls)

                pending = await self._handle_tool_calls(state, tool_calls, context)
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
                            "server_id": pending.server_id,
                            "mcp_tool_name": pending.mcp_tool_name,
                            "source": (
                                "mcp"
                                if pending.server_id
                                else "native"
                            ),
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
            await self._flush_telemetry(state)
            await self.emit(state, EventType.RUN_COMPLETED, {"status": state.status.value})
            return state
        except ResourceDeferred as exc:
            await self._mark_deferred(state, exc)
            raise
        except asyncio.CancelledError:
            await self._mark_cancelled(state)
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced to the client as run.failed
            logger.exception("Run %s failed", state.run_id)
            state.status = RunStatus.FAILED
            state.error = str(exc)
            state.touch()
            await self.repository.save_agent_state(state)
            await self._flush_telemetry(state)
            await self.emit(
                state, EventType.RUN_FAILED, {"error": str(exc), "status": state.status.value}
            )
            return state

    # --------------------------------------------------------------- workflow
    async def _run_workflow(self, state: AgentState) -> AgentState:
        """Run the Phase 7 multi-agent specialist workflow.

        The workflow delegates through this orchestrator's own gateway,
        registry and policy, so the redaction, the permission tiers, the
        approval flow and the VRAM priority all apply unchanged.

        A specialist that needs an approval pauses the *run* — the pending
        approval is stored on the shared state, so the Chat approval card
        works exactly like it does for a single-agent run.  The already
        finished specialists are cached in ``state.workflow_state``, so the
        resumed run does not repeat their work.
        """
        from backend.agents.graph import AgentWorkflow, WorkflowPaused
        from backend.agents.registry import get_registry

        registry = get_registry()
        persisted_overrides = await self.repository.list_agent_profiles()
        if persisted_overrides:
            registry.set_overrides(persisted_overrides)
        workflow = AgentWorkflow(self, registry, emit=self.emit)
        try:
            result = await workflow.run(state)
        except WorkflowPaused as paused:
            state.pending_approval = paused.pending
            state.status = RunStatus.WAITING_APPROVAL
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(
                state,
                EventType.APPROVAL_REQUIRED,
                {
                    "tool_call": paused.pending.tool_call.model_dump(),
                    "tier": paused.pending.tier,
                    "preview": paused.pending.preview,
                    "server_id": paused.pending.server_id,
                    "mcp_tool_name": paused.pending.mcp_tool_name,
                    "source": "mcp" if paused.pending.server_id else "native",
                },
            )
            return state

        answer = result.answer
        if answer:
            await self._append_assistant_message(state, answer, [])
        state.status = RunStatus.COMPLETED
        state.touch()
        await self.repository.save_agent_state(state)
        await self._flush_telemetry(state)
        await self.emit(state, EventType.RUN_COMPLETED, {"status": state.status.value})
        return state

    # --------------------------------------------------------------- model call
    async def _yield_to_interactive(self, state: AgentState) -> None:
        """Let an interactive request take the GPU before the next step.

        A background run (``P3``/``P4``) pauses briefly whenever an
        interactive request is queued — the cooperative yield that keeps a
        live chat responsive while a scheduled job is running.
        """
        scheduler = self.resource_scheduler
        if scheduler is None:
            return
        priority = self._run_priorities.get(state.run_id, Priority.P1_INTERACTIVE)
        if priority in (Priority.P1_INTERACTIVE, Priority.P2_ACTIVE_APPROVED):
            return
        checker = getattr(scheduler, "has_interactive_waiters", None)
        if checker is None or not checker():
            return
        await asyncio.sleep(0.05)

    async def _call_model(
        self,
        state: AgentState,
        context: ExecutionContext | None = None,
    ) -> tuple[str, list[ToolCall]]:
        """Stream one model turn; returns the text and the tool calls it requested."""
        history = [
            m
            for m in state.messages
            if m.role != "system"
            or m.content.startswith("Summary of the earlier conversation:")
        ]
        # Pinned metadata excludes mutable per-step/per-run counters so llama.cpp
        # can reuse its KV prefix cache across tool-loop turns and session turns.
        metadata = self._pinned_metadata(state)
        skills = await self._ensure_pinned_skills(state)
        tools: list[ToolSchema] = self._active_tool_schemas(state, context)
        window = self._context_length(state.profile_id)
        if state.context_limit:
            window = min(window, state.context_limit)
        messages = self.context_builder.build(
            history,
            metadata,
            skills=skills,
            context_length=window,
        )
        profiles = getattr(self.gateway, "profiles", None) or {}
        profile = profiles.get(state.profile_id)
        max_tokens = getattr(profile, "max_output_tokens", None) or 2048
        thinking_budget = getattr(profile, "thinking_budget_tokens", None)
        request = ChatRequest(
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            thinking_budget_tokens=thinking_budget,
        )
        if state.context_limit or window == 16384:
            # Reserve response space even when a recent tool produced a large payload.
            budget = window - estimate_tool_schema_tokens(tools) - request.max_tokens - 256
            for index, message in enumerate(messages):
                if estimate_messages_tokens(messages) <= budget:
                    break
                if message.role == "tool" and len(message.content) > 256:
                    messages[index] = message.model_copy(update={
                        "content": '{"untrusted_external_data":true,"truncated":true}'
                    })
            if estimate_messages_tokens(messages) > budget:
                raise ValueError("The pinned prompt and task exceed the available context window")
            request.messages = messages

        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        priority = self._run_priorities.get(state.run_id, Priority.P1_INTERACTIVE)
        # Phase 7 — the telemetry of this model turn.  The time-to-first-token
        # is measured from the request, the completion tokens are counted
        # while the answer streams in.
        started = time.monotonic()
        first_token_at: float | None = None
        prompt_tokens = estimate_messages_tokens(messages)
        provider_prompt_tokens: int | None = None
        provider_completion_tokens: int | None = None
        async for delta in self.gateway.stream_chat(
            state.profile_id, request, priority=priority
        ):
            if delta.type is DeltaType.REASONING or (
                delta.reasoning_text and not delta.text
            ):
                chunk = delta.reasoning_text or ""
                if chunk:
                    if first_token_at is None:
                        first_token_at = time.monotonic()
                    reasoning_parts.append(chunk)
                    await self.emit(state, EventType.REASONING_DELTA, {"text": chunk})
            elif delta.type is DeltaType.TEXT:
                if first_token_at is None:
                    first_token_at = time.monotonic()
                text_parts.append(delta.text)
                await self.emit(state, EventType.TOKEN_DELTA, {"text": delta.text})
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
        reasoning_text = "".join(reasoning_parts)
        self._record_model_telemetry(
            state,
            prompt_tokens=(
                provider_prompt_tokens
                if provider_prompt_tokens is not None
                else prompt_tokens
            ),
            completion_tokens=(
                provider_completion_tokens
                if provider_completion_tokens is not None
                else estimate_tokens(text + reasoning_text)
            ),
            ttft_ms=int((first_token_at - started) * 1000)
            if first_token_at is not None
            else 0,
            elapsed=time.monotonic() - started,
        )
        return text, tool_calls

    def _record_model_telemetry(
        self,
        state: AgentState,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        ttft_ms: int,
        elapsed: float,
    ) -> None:
        """Accumulate the metrics of one model turn into the run's telemetry."""
        metrics = self._telemetry_metrics.get(state.run_id)
        if metrics is None:
            metrics = {"ttft_ms": 0, "completion_tokens": 0, "elapsed": 0.0}
            self._telemetry_metrics[state.run_id] = metrics
        if ttft_ms and not metrics["ttft_ms"]:
            # The first turn's TTFT is the run's TTFT.
            metrics["ttft_ms"] = ttft_ms
        metrics["completion_tokens"] += int(completion_tokens)
        metrics["elapsed"] += float(elapsed)
        metrics["prompt_tokens"] = int(
            metrics.get("prompt_tokens", 0) + int(prompt_tokens)
        )
        self._telemetry_metrics[state.run_id] = metrics

    async def _flush_telemetry(self, state: AgentState) -> None:
        """Write the telemetry row of a finished run."""
        recorder = self.telemetry_recorder
        if recorder is None:
            return
        metrics = self._telemetry_metrics.pop(state.run_id, {}) or {}
        completion_tokens = int(metrics.get("completion_tokens", 0))
        elapsed = float(metrics.get("elapsed", 0.0))
        tokens_per_sec = (
            round(completion_tokens / elapsed, 2) if elapsed > 0 else 0.0
        )
        peak_vram = 0
        vram = getattr(self, "vram_provider", None)
        if callable(vram):
            try:
                snapshot = vram()
                peak_vram = int(snapshot.get("used_mb", 0) or 0)
            except Exception as exc:  # noqa: BLE001 - telemetry must not break a run
                logger.debug("Could not read the VRAM snapshot: %s", exc)
        provider = ""
        profile = self.gateway.profiles.get(state.profile_id)
        if profile is not None:
            provider = str(getattr(getattr(profile, "kind", None), "value", "") or "")
        tool_calls = sum(
            1 for step in state.steps if step.kind == "tool"
        )
        await recorder.record_run(
            state,
            provider=provider,
            ttft_ms=int(metrics.get("ttft_ms", 0)),
            tokens_per_sec=tokens_per_sec,
            prompt_tokens=int(metrics.get("prompt_tokens", 0)),
            completion_tokens=completion_tokens,
            tool_calls=tool_calls,
            peak_vram_mb=peak_vram,
        )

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
    async def execute_tool_calls(
        self,
        state: AgentState,
        tool_calls: list[ToolCall],
        context: ExecutionContext | None = None,
    ) -> PendingApproval | None:
        """Execute tool calls through the standard pipeline.

        This is the public entry point used by the Phase 7 multi-agent
        workflow: a specialist's tool call goes through exactly the same
        tier check, denial filter and approval flow as a single-agent call.
        It returns the pending approval when the run must pause.
        """
        return await self._handle_tool_calls(state, tool_calls, context)

    def run_priority(self, run_id: str) -> Priority:
        """The scheduling priority of a run (P1 for an interactive run)."""
        return self._run_priorities.get(run_id, Priority.P1_INTERACTIVE)

    async def _handle_tool_calls(
        self,
        state: AgentState,
        tool_calls: list[ToolCall],
        context: ExecutionContext | None = None,
    ) -> PendingApproval | None:
        """Execute auto-approved tools; return a pending approval when one is due."""
        if context is None:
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
            if repeat_count >= LOOP_STOP_LIMIT:
                reflection = (
                    f"Stop repeating tool '{call.name}' with identical arguments "
                    f"(seen {repeat_count} times). Give a different answer instead."
                )
                await self._append_reflection(state, reflection)
                await self._record_tool_result(
                    state, call, {"error": "loop_detected", "reflection": reflection}, status="error"
                )
                state.status = RunStatus.COMPLETED
                return None
            if repeat_count == LOOP_REPEAT_LIMIT:
                reflection = (
                    f"You already called '{call.name}' with identical arguments. "
                    "Try a different approach or ask the user for what you need."
                )
                await self._append_reflection(state, reflection)

            if context.policy.is_denied(call.name):
                await self._record_tool_result(
                    state,
                    call,
                    {"error": f"Tool '{call.name}' is denied by project policy"},
                    status="error",
                )
                continue

            if self._requires_approval(spec, context):
                preview = await self._preview_tool_call(state, call, context)
                state.pending_tool_calls = list(tool_calls[index + 1 :])
                pending = PendingApproval(
                    tool_call=call,
                    tier=tier,
                    preview=preview,
                )
                # Phase 4 — label an MCP tool call with its server and the
                # original (un-namespaced) tool name so the approval card
                # can show ``MCP: <server_id>``.
                if getattr(spec, "source", "native") == "mcp":
                    pending.server_id = getattr(spec, "server_id", None)
                    pending.mcp_tool_name = self._mcp_tool_name(call.name)
                return pending

            await self._execute_tool(state, call, context=context)

        return None

    @staticmethod
    def _mcp_tool_name(namespaced_name: str) -> str:
        """The original tool name of ``mcp.<server_id>.<tool>``."""
        raw = str(namespaced_name)
        if not raw.startswith("mcp."):
            return raw
        remainder = raw[len("mcp.") :]
        server_id, separator, tool_name = remainder.partition(".")
        if not separator or not server_id or not tool_name:
            return raw
        return tool_name

    async def _append_reflection(self, state: AgentState, reflection: str) -> None:
        """Append a reflection hint to the history (never to the prefix)."""
        state.messages.append(ChatMessage(role="system", content=reflection))
        await self.repository.add_message(
            session_id=state.session_id,
            role="system",
            content=reflection,
            run_id=state.run_id,
        )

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
        if state.automation and state.automation.root != await self._session_project_root(state.session_id):
            # A detached workspace has its own baseline. Never offer its commit
            # as a rollback target on the operator's original project.
            return
        if state.run_id in self._checkpointed_runs:
            return
        existing = await self.repository.find_checkpoint_for_run(state.run_id)
        if existing is not None:
            self._checkpointed_runs.add(state.run_id)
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
        except ResourceDeferred:
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the model as a tool error
            payload = {"error": str(exc)}
            await self._record_tool_result(state, call, payload, status="error")
            return payload
        await self._apply_discovery_effects(state, call, result, context)
        await self._record_tool_result(state, call, result, status="ok")
        return result

    async def _apply_discovery_effects(
        self,
        state: AgentState,
        call: ToolCall,
        result: Any,
        context: ExecutionContext,
    ) -> None:
        """Persist the effect of a discovery tool on the session.

        ``tools.enable_pack`` pins a capability pack and ``skills.load`` pins
        a skill's instructions.  Both are sticky for the rest of the session
        and are announced over the WebSocket.
        """
        if not isinstance(result, dict):
            return
        action = str(result.get("action") or "")
        if action == "enable_pack":
            if result.get("already_enabled"):
                return
            packs = normalize_enabled_packs(list(result.get("enabled_packs") or []))
            pack_name = str(result.get("pack") or "")
            pack = get_pack(pack_name)
            state.enabled_packs = packs
            context.enabled_packs = list(packs)
            await self.repository.update_session(
                state.session_id, enabled_packs=packs
            )
            await self.repository.save_agent_state(state)
            await self.emit(
                state,
                EventType.PACK_ENABLED,
                {
                    "pack": pack_name,
                    "description": pack.description if pack else "",
                    "tools": list(result.get("tools") or []),
                    "enabled_packs": packs,
                    "source": "tool",
                },
            )
        elif action == "load_skill":
            if result.get("already_loaded"):
                return
            skills = sorted({str(s) for s in (result.get("loaded_skills") or []) if s})
            skill_meta = result.get("skill") or {}
            skill_name = str(skill_meta.get("name") or "")
            state.loaded_skills = skills
            context.loaded_skills = list(skills)
            await self.repository.update_session(
                state.session_id, loaded_skills=skills
            )
            self._pin_skills(state.session_id, skills, context.project_root)
            await self.repository.save_agent_state(state)
            try:
                await self.repository.record_skill_activation(
                    session_id=state.session_id,
                    run_id=state.run_id,
                    skill_name=skill_name,
                    scope=str(skill_meta.get("scope") or "global"),
                    reason="skills.load",
                )
            except Exception as exc:  # noqa: BLE001 - logging must not break the run
                logger.warning("Could not record skill activation: %s", exc)
            await self.emit(
                state,
                EventType.SKILL_LOADED,
                {
                    "skill": skill_name,
                    "scope": str(skill_meta.get("scope") or "global"),
                    "summary": str(result.get("summary") or ""),
                    "loaded_skills": skills,
                    "source": "tool",
                },
            )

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
                    "server_id": next_pending.server_id,
                    "mcp_tool_name": next_pending.mcp_tool_name,
                    "source": ("mcp" if next_pending.server_id else "native"),
                },
            )
            return state
        if state.status is not RunStatus.RUNNING:
            state.touch()
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.RUN_COMPLETED, {"status": state.status.value})
            return state
        return None

    async def approve(self, run_id: str, *, expected_tool_call_id: str | None = None) -> AgentState:
        return await self._resume(run_id, approve=True, expected_tool_call_id=expected_tool_call_id)

    async def reject(
        self, run_id: str, reason: str = "", *, expected_tool_call_id: str | None = None
    ) -> AgentState:
        return await self._resume(
            run_id, approve=False, reason=reason, expected_tool_call_id=expected_tool_call_id
        )

    async def _resume(
        self, run_id: str, *, approve: bool, expected_tool_call_id: str | None, reason: str = ""
    ) -> AgentState:
        async with self._lock_for(run_id):
            state = await self.repository.load_agent_state(run_id)
            if state is None:
                raise KeyError(f"Unknown run: {run_id}")
            pending = state.pending_approval
            if state.status is not RunStatus.WAITING_APPROVAL or pending is None:
                raise ValueError(f"Run {run_id} is not waiting for approval")
            if expected_tool_call_id is not None and pending.tool_call.id != expected_tool_call_id:
                raise ValueError("The pending tool call has changed")
            if state.automation is None and self.automation_worker is not None:
                await self.automation_worker.restore_legacy_context(state)
            if state.automation is not None:
                self._run_priorities[run_id] = Priority(state.automation.priority)
            elif self.run_priority(run_id) not in BACKGROUND_PRIORITIES:
                self._run_priorities[run_id] = Priority.P2_ACTIVE_APPROVED

            task = asyncio.current_task()
            if task is not None:
                self._tasks[run_id] = task
            state.pending_approval = None
            state.status = RunStatus.RUNNING
            state.touch()
            try:
                await self.repository.save_agent_state(state)
                await self.emit(state, EventType.RUN_RESUMED, {"decision": "approve" if approve else "reject"})
                if approve:
                    context = await self.build_execution_context(state)
                    if context.policy.is_denied(pending.tool_call.name):
                        raise ValueError("The pending tool is denied by policy")
                    await self._execute_tool(state, pending.tool_call, context=context)
                else:
                    payload = {"rejected": True, "tool_name": pending.tool_call.name}
                    if reason:
                        payload["reason"] = reason
                    await self._record_tool_result(state, pending.tool_call, payload, status="rejected")
                await self.repository.save_agent_state(state)
                stopped = await self._resume_remaining_tools(state)
                return stopped or await self.run(state)
            except ResourceDeferred as exc:
                if not state.deferred:
                    await self._mark_deferred(state, exc)
                return state
            except asyncio.CancelledError:
                if state.status is not RunStatus.CANCELLED:
                    await self._mark_cancelled(state)
                raise
            except Exception as exc:
                state.status = RunStatus.FAILED
                state.error = str(exc)
                state.touch()
                await self.repository.save_agent_state(state)
                await self.emit(state, EventType.RUN_FAILED, {"error": state.error, "status": state.status.value})
                return state
            finally:
                self._tasks.pop(run_id, None)
                await self._sync_background_run(state)

    async def _sync_background_run(self, state: AgentState) -> None:
        """Tell the automation worker that a paused background run resumed.

        The hook is a no-op for interactive runs — the worker only acts when
        the session belongs to a background job whose parent row is still
        ``waiting_approval``.  It must never break the resume path, so every
        failure is logged and swallowed.
        """
        worker = self.automation_worker
        if worker is None:
            return
        sync = getattr(worker, "sync_resumed_run", None)
        if sync is None:
            return
        try:
            await sync(state)
        except Exception as exc:  # noqa: BLE001 - the resume must not fail here
            logger.warning("Could not sync the background run after resume: %s", exc)

    async def cancel(self, run_id: str) -> AgentState:
        """Cancel a run that is in flight or waiting for approval."""
        task = self._tasks.get(run_id)
        if task is asyncio.current_task():
            raise ValueError("A run cannot cancel itself")
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        async with self._lock_for(run_id):
            state = await self.repository.load_agent_state(run_id)
            if state is None:
                raise KeyError(f"Unknown run: {run_id}")
            if state.status not in {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}:
                await self._mark_cancelled(state)
            await self._sync_background_run(state)
            return state

    async def _mark_deferred(self, state: AgentState, exc: ResourceDeferred) -> None:
        state.status = RunStatus.CANCELLED
        state.pending_approval = None
        state.pending_tool_calls = []
        state.deferred = True
        state.error = exc.reason
        state.touch()
        await self.repository.save_agent_state(state)

    async def _mark_cancelled(self, state: AgentState) -> None:
        state.pending_approval = None
        state.pending_tool_calls = []
        state.status = RunStatus.CANCELLED
        state.touch()
        await self.repository.save_agent_state(state)
        await self.emit(state, EventType.RUN_CANCELLED, {"status": state.status.value})

    async def enable_pack(self, session_id: str, pack_name: str) -> dict[str, Any]:
        """Enable a capability pack for a session (sticky)."""
        pack = get_pack(pack_name)
        if pack is None:
            raise KeyError(f"Unknown capability pack: {pack_name}")
        if not pack.available:
            raise ValueError(
                f"Capability pack {pack.name!r} is unavailable — its MCP server "
                "is not connected"
            )
        session = await self.repository.get_session(session_id)
        if not session:
            raise KeyError(f"Unknown session: {session_id}")

        packs = normalize_enabled_packs(
            [*(session.get("enabled_packs") or []), pack.name]
        )
        await self.repository.update_session(session_id, enabled_packs=packs)
        state = await self.repository.get_agent_state_for_session(session_id)
        payload = {
            "pack": pack.name,
            "description": pack.description,
            "tools": list(pack.tools),
            "enabled_packs": packs,
            "source": "api",
        }
        if state is not None:
            state.enabled_packs = packs
            await self.repository.save_agent_state(state)
            await self.emit(state, EventType.PACK_ENABLED, payload)
        else:
            event = make_event(EventType.PACK_ENABLED, "", **payload)
            await self.event_bus.publish(session_id, event)
        return payload

    async def load_skill(self, session_id: str, skill_name: str) -> dict[str, Any]:
        """Load a skill into a session (sticky)."""
        session = await self.repository.get_session(session_id)
        if not session:
            raise KeyError(f"Unknown session: {session_id}")
        project_root = await self._session_project_root(session_id)
        document = self.skill_manager.load(skill_name, project_root)
        skills = sorted(
            {str(skill) for skill in (session.get("loaded_skills") or [])}
            | {document.name}
        )
        await self.repository.update_session(session_id, loaded_skills=skills)
        self._pin_skills(session_id, skills, project_root)

        payload = {
            "skill": document.name,
            "scope": document.metadata.scope.value,
            "summary": document.summary(),
            "loaded_skills": skills,
            "source": "api",
        }
        state = await self.repository.get_agent_state_for_session(session_id)
        if state is not None:
            state.loaded_skills = skills
            await self.repository.save_agent_state(state)
        try:
            await self.repository.record_skill_activation(
                session_id=session_id,
                run_id=state.run_id if state is not None else "",
                skill_name=document.name,
                scope=document.metadata.scope.value,
                reason="api",
            )
        except Exception as exc:  # noqa: BLE001 - logging must not break the request
            logger.warning("Could not record skill activation: %s", exc)
        if state is not None:
            await self.emit(state, EventType.SKILL_LOADED, payload)
        else:
            event = make_event(EventType.SKILL_LOADED, "", **payload)
            await self.event_bus.publish(session_id, event)
        return {**payload, "instructions": document.instructions}

    async def context_preview(self, session_id: str) -> dict[str, Any]:
        """The effective context of a session, redacted and ready to display."""
        session = await self.repository.get_session(session_id)
        if not session:
            raise KeyError(f"Unknown session: {session_id}")

        project_id = str(session.get("project_id") or "")
        project = await self.repository.get_project(project_id) if project_id else None
        metadata: dict[str, Any] = {
            "session_id": session_id,
            "profile_id": str(session.get("profile_id") or ""),
        }
        pinned = self._pinned_project.get(session_id)
        if pinned is None and project:
            pinned = self._static_project_summary(project)
        if pinned:
            metadata["project"] = pinned

        project_root = str((project or {}).get("root") or "")
        skills = self._pinned_skill_block(session_id)
        if not skills and session.get("loaded_skills"):
            skills = self._pin_skills(
                session_id, list(session.get("loaded_skills") or []), project_root
            )

        packs = normalize_enabled_packs(session.get("enabled_packs") or [])
        dynamic = bool(
            session.get("dynamic_discovery_enabled", self.dynamic_discovery_enabled)
        )
        denied: set[str] = set()
        if project:
            policy = PermissionManager(
                project_overrides=project.get("permissions") or {}
            ).resolve()
            denied = set(policy.denied)
        if dynamic:
            schemas = self.registry.schemas_for_packs(packs, denied=denied)
        else:
            schemas = [
                schema
                for schema in self.registry.schemas()
                if schema.name not in denied
            ]

        history = await self.repository.list_chat_messages(session_id)
        preview = self.context_builder.preview(
            history,
            metadata,
            skills=skills,
            tool_schemas=schemas,
            active_packs=packs,
            context_length=self._context_length(
                str(session.get("profile_id") or self.default_profile_id)
            ),
            redactor=self.redactor,
        )
        preview["session_id"] = session_id
        preview["enabled_packs"] = packs
        preview["loaded_skills"] = sorted(
            {str(skill) for skill in (session.get("loaded_skills") or [])}
        )
        preview["dynamic_discovery_enabled"] = dynamic
        return preview

    # ------------------------------------------------------------ background run
    def start_background(self, state: AgentState) -> asyncio.Task[AgentState]:
        """Run the loop as a background task so the HTTP request returns fast."""
        task = asyncio.create_task(self.run(state))
        self._tasks[state.run_id] = task

        def remove_task(finished: asyncio.Task[AgentState]) -> None:
            if self._tasks.get(state.run_id) is finished:
                self._tasks.pop(state.run_id, None)

        task.add_done_callback(remove_task)
        return task
