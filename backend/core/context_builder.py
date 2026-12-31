"""Deterministic, prefix-cache-friendly prompt assembly with token budgeting.

The assembled prompt has four ordered sections::

    [Static Core System Prompt]
    [Pinned Session & Project Metadata]
    [Pinned Loaded Skills]
    [Append-Only Conversation & Tool History]

The first three sections are *static* for the lifetime of a session: no
per-step counters and no timestamps are ever injected into them, so the
llama.cpp KV-cache prefix stays byte-identical across turns.

Token counts are **estimates** produced by a dependency-free heuristic
(``chars / 3.8`` plus a per-message framing overhead).  They are labelled
``estimated_tokens`` everywhere they are exposed so a caller never mistakes
them for an exact tokenizer count.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from backend.core.state import ChatMessage

STATIC_CORE_PROMPT = """You are the local coding and automation agent of a local-first platform.
Rules:
- Use the provided tools when they help; never fabricate tool results.
- Keep answers concise and technical.
- When a tool needs approval, explain what it will do and wait for the user.
- Never invent file contents, command output, or system state.
"""

PINNED_HEADER = "## Pinned session metadata"
SKILLS_HEADER = "## Pinned loaded skills"

#: Average characters per token used by the heuristic estimator.
CHARS_PER_TOKEN = 3.8

#: Per-message framing overhead (role, separators, ...).
MESSAGE_FRAMING_TOKENS = 4

#: The history is trimmed when it exceeds this share of the context window.
HISTORY_SOFT_BUDGET_RATIO = 0.75

#: The number of trailing messages that are never trimmed.
KEEP_RECENT_MESSAGES = 8

#: The placeholder used in place of a trimmed tool body.
TRIM_PLACEHOLDER = "[trimmed: see artifact or re-read]"

#: Fallback context window when the active model profile does not declare one.
DEFAULT_CONTEXT_LENGTH = 32768
MAX_PROJECT_MEMORY_CHARS = 2200
MAX_USER_PREFS_CHARS = 1375


def _bounded_memory(value: Any, limit: int) -> Any:
    """Budget the serialized payload, including quotes and escaped characters."""
    def encoded(item: Any) -> str:
        return json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def key(item: Any) -> tuple[int, str, str]:
        if isinstance(item, dict):
            priority = item.get("priority", 0)
            return (
                -int(priority) if isinstance(priority, int) else 0,
                str(item.get("id") or ""),
                str(item.get("category") or "") if not item.get("id") else "",
            )
        return (0, "", encoded(item))

    if isinstance(value, list):
        result = []
        for item in sorted(value, key=key):
            if len(encoded([*result, item])) <= limit:
                result.append(item)
                continue
            if isinstance(item, dict) and isinstance(item.get("content"), str):
                prefix = item["content"][:limit]
                candidate = {**item, "content": ""}
                if len(encoded([*result, candidate])) <= limit:
                    low, high = 0, len(prefix)
                    while low < high:
                        middle = (low + high + 1) // 2
                        candidate["content"] = prefix[:middle]
                        if len(encoded([*result, candidate])) <= limit:
                            low = middle
                        else:
                            high = middle - 1
                    if low:
                        result.append({**item, "content": prefix[:low]})
            break
        return result
    if isinstance(value, dict):
        result = {}
        for name, item in sorted(value.items(), key=lambda pair: (key(pair[1]), pair[0])):
            if len(encoded({**result, name: item})) <= limit:
                result[name] = item
        return result
    if isinstance(value, str):
        low, high = 0, min(len(value), limit)
        while low < high:
            middle = (low + high + 1) // 2
            if len(encoded(value[:middle])) <= limit:
                low = middle
            else:
                high = middle - 1
        return value[:low]
    return value if len(encoded(value)) <= limit else None


def _render_metadata(metadata: dict[str, Any]) -> str:
    """Preserve unbounded static metadata while limiting durable memory blocks."""
    bounded = dict(metadata)
    if not {"memory", "project_memory", "user_prefs", "user_preferences"}.intersection(metadata):
        project = metadata.get("project")
        if not isinstance(project, dict) or "memory" not in project:
            return json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2)
    project = bounded.get("project")
    if isinstance(project, dict) and "memory" in project:
        entries = project["memory"]
        if isinstance(entries, list):
            prefs = [entry for entry in entries if isinstance(entry, dict)
                     and entry.get("category") in {"user_preference", "user_preferences", "user_prefs"}]
            if prefs:
                entries = [entry for entry in entries if entry not in prefs]
                bounded["user_prefs"] = prefs
        bounded["project"] = {
            **project, "memory": _bounded_memory(entries, MAX_PROJECT_MEMORY_CHARS)
        }
    for name, limit in (
        ("memory", MAX_PROJECT_MEMORY_CHARS), ("project_memory", MAX_PROJECT_MEMORY_CHARS),
        ("user_prefs", MAX_USER_PREFS_CHARS), ("user_preferences", MAX_USER_PREFS_CHARS),
    ):
        if name in bounded:
            bounded[name] = _bounded_memory(bounded[name], limit)
    if bounded == metadata and len(json.dumps(metadata, ensure_ascii=False, indent=2)) <= MAX_USER_PREFS_CHARS:
        return json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2)
    return json.dumps(bounded, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def estimate_tokens(text: str) -> int:
    """A fast, dependency-free token estimate (``chars / 3.8``).

    The result is an *estimate* — never an exact tokenizer count.
    """
    if not text:
        return 0
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


def estimate_message_tokens(message: ChatMessage) -> int:
    """The estimated token cost of one chat message (content + framing)."""
    total = estimate_tokens(message.content or "")
    if message.name:
        total += estimate_tokens(message.name)
    for call in message.tool_calls:
        total += estimate_tokens(call.name)
        total += estimate_tokens(
            json.dumps(call.arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
        )
    return total + MESSAGE_FRAMING_TOKENS


def estimate_messages_tokens(messages: Iterable[ChatMessage]) -> int:
    """The estimated token cost of a list of chat messages."""
    return sum(estimate_message_tokens(message) for message in messages)


def estimate_tool_schema_tokens(schemas: Iterable[Any]) -> int:
    """The estimated token cost of a list of tool schemas."""
    total = 0
    for schema in schemas:
        if isinstance(schema, dict):
            total += estimate_tokens(json.dumps(schema, sort_keys=True, default=str))
        else:
            total += estimate_tokens(getattr(schema, "name", ""))
            total += estimate_tokens(getattr(schema, "description", ""))
            parameters = getattr(schema, "parameters", None)
            if parameters:
                total += estimate_tokens(
                    json.dumps(parameters, sort_keys=True, default=str)
                )
    return total


@dataclass
class TokenBreakdown:
    """The per-section token estimate of one assembled request."""

    core_prompt: int = 0
    project_metadata: int = 0
    skills: int = 0
    tool_schemas: int = 0
    history: int = 0
    total: int = 0
    max_context: int = DEFAULT_CONTEXT_LENGTH

    @property
    def utilization_percent(self) -> float:
        """The share of the context window that is used."""
        if self.max_context <= 0:
            return 0.0
        return round((self.total / self.max_context) * 100, 2)

    def to_dict(self) -> dict[str, Any]:
        """The API representation of the breakdown."""
        return {
            "core_prompt": self.core_prompt,
            "project_metadata": self.project_metadata,
            "skills": self.skills,
            "tool_schemas": self.tool_schemas,
            "history": self.history,
            "total": self.total,
            "max_context": self.max_context,
            "utilization_percent": self.utilization_percent,
        }


@dataclass
class AssembledContext:
    """The assembled prompt plus its token accounting."""

    messages: list[ChatMessage] = field(default_factory=list)
    system_prompt: str = ""
    tool_schemas: list[Any] = field(default_factory=list)
    active_packs: list[str] = field(default_factory=list)
    loaded_skills: list[str] = field(default_factory=list)
    breakdown: TokenBreakdown = field(default_factory=TokenBreakdown)
    trimmed_messages: int = 0


class ContextBuilder:
    """Builds the request messages in a deterministic order."""

    def __init__(
        self,
        static_prompt: str = STATIC_CORE_PROMPT,
        *,
        context_length: int = DEFAULT_CONTEXT_LENGTH,
    ) -> None:
        self.static_prompt = static_prompt
        self.context_length = int(context_length or DEFAULT_CONTEXT_LENGTH)

    # ------------------------------------------------------------------ skills
    @staticmethod
    def render_skills(skills: Sequence[Any] | None) -> str:
        """Render the pinned skills block.

        The skills are sorted by name so the block never jitters — a jittering
        prefix would invalidate the KV cache.
        """
        if not skills:
            return ""
        entries: list[tuple[str, str]] = []
        for skill in skills:
            if isinstance(skill, dict):
                name = str(skill.get("name") or "")
                body = str(skill.get("instructions") or skill.get("summary") or "")
            else:
                name = str(getattr(skill, "name", "") or "")
                body = str(getattr(skill, "instructions", "") or "")
            if not name:
                continue
            entries.append((name, body))
        entries.sort(key=lambda item: item[0])
        rendered: list[str] = []
        for name, body in entries:
            rendered.append(f"### {name}\n{body}".strip())
        return "\n\n".join(rendered)

    # ----------------------------------------------------------------- system
    def build_system_message(
        self,
        metadata: dict[str, Any] | None = None,
        *,
        skills: Sequence[Any] | None = None,
    ) -> str:
        """Static core prompt, pinned metadata and the pinned skills."""
        parts = [self.static_prompt.rstrip()]
        if metadata:
            payload = _render_metadata(metadata)
            parts.append(f"{PINNED_HEADER}\n```json\n{payload}\n```")
        rendered = self.render_skills(skills)
        if rendered:
            parts.append(f"{SKILLS_HEADER}\n{rendered}")
        return "\n\n".join(parts)

    # ---------------------------------------------------------------- history
    @staticmethod
    def trim_history(
        history: list[ChatMessage],
        *,
        context_length: int,
        keep_recent: int = KEEP_RECENT_MESSAGES,
    ) -> tuple[list[ChatMessage], int]:
        """Trim the oldest tool outputs when the history is over budget.

        The system prefix, the pinned skills and the most recent messages are
        always kept intact; only the body of old tool messages is replaced by
        a short placeholder.  The budget is spent on the *newest* tool
        messages first, so the oldest ones are the ones that get trimmed.
        The operation is deterministic.
        """
        total = estimate_messages_tokens(history)
        if context_length <= 0:
            return list(history), 0
        if total <= context_length * HISTORY_SOFT_BUDGET_RATIO:
            return list(history), 0

        budget = int(context_length * HISTORY_SOFT_BUDGET_RATIO)
        keep_from = max(0, len(history) - keep_recent)
        # Walk from the newest message backwards, spending the budget on the
        # most recent tool output first.
        running = 0
        trimmed: list[ChatMessage | None] = [None] * len(history)
        trimmed_count = 0
        for index in range(len(history) - 1, -1, -1):
            message = history[index]
            cost = estimate_message_tokens(message)
            if index >= keep_from:
                # The most recent turns are never trimmed.
                running += cost
                trimmed[index] = message
                continue
            if message.role == "tool":
                if running + cost <= budget:
                    running += cost
                    trimmed[index] = message
                    continue
                placeholder = message.model_copy(
                    update={"content": TRIM_PLACEHOLDER},
                    deep=True,
                )
                running += estimate_message_tokens(placeholder)
                trimmed_count += 1
                trimmed[index] = placeholder
                continue
            # User and assistant messages are never removed.
            running += cost
            trimmed[index] = message
        return [message for message in trimmed if message is not None], trimmed_count

    # ------------------------------------------------------------------ build
    def build(
        self,
        history: list[ChatMessage],
        metadata: dict[str, Any] | None = None,
        *,
        skills: Sequence[Any] | None = None,
        context_length: int | None = None,
    ) -> list[ChatMessage]:
        """Return the full ordered message list for a provider request."""
        return self.assemble(
            history,
            metadata,
            skills=skills,
            context_length=context_length,
        ).messages

    def assemble(
        self,
        history: list[ChatMessage],
        metadata: dict[str, Any] | None = None,
        *,
        skills: Sequence[Any] | None = None,
        tool_schemas: Sequence[Any] | None = None,
        active_packs: Sequence[str] | None = None,
        context_length: int | None = None,
    ) -> AssembledContext:
        """Assemble the full request and its token accounting."""
        window = int(context_length or self.context_length or DEFAULT_CONTEXT_LENGTH)
        system_prompt = self.build_system_message(metadata, skills=skills)
        trimmed_history, trimmed_count = self.trim_history(
            list(history), context_length=window
        )
        messages: list[ChatMessage] = [
            ChatMessage(role="system", content=system_prompt),
            *trimmed_history,
        ]

        core_tokens = estimate_tokens(self.static_prompt)
        metadata_block = ""
        if metadata:
            metadata_block = _render_metadata(metadata)
        metadata_tokens = estimate_tokens(metadata_block) if metadata_block else 0
        skills_text = self.render_skills(skills)
        skills_tokens = estimate_tokens(skills_text) if skills_text else 0
        history_tokens = estimate_messages_tokens(trimmed_history)
        schema_tokens = estimate_tool_schema_tokens(tool_schemas or [])

        breakdown = TokenBreakdown(
            core_prompt=core_tokens,
            project_metadata=metadata_tokens,
            skills=skills_tokens,
            tool_schemas=schema_tokens,
            history=history_tokens,
            total=(
                core_tokens
                + metadata_tokens
                + skills_tokens
                + schema_tokens
                + history_tokens
            ),
            max_context=window,
        )
        return AssembledContext(
            messages=messages,
            system_prompt=system_prompt,
            tool_schemas=list(tool_schemas or []),
            active_packs=list(active_packs or []),
            loaded_skills=sorted(
                {
                    str(
                        skill.get("name")
                        if isinstance(skill, dict)
                        else getattr(skill, "name", "")
                    )
                    for skill in (skills or [])
                }
            ),
            breakdown=breakdown,
            trimmed_messages=trimmed_count,
        )

    # ---------------------------------------------------------------- preview
    def preview(
        self,
        history: list[ChatMessage] | None = None,
        metadata: dict[str, Any] | None = None,
        *,
        skills: Sequence[Any] | None = None,
        tool_schemas: Sequence[Any] | None = None,
        active_packs: Sequence[str] | None = None,
        context_length: int | None = None,
        redactor: Any = None,
    ) -> dict[str, Any]:
        """The effective context of the session, ready to be shown to a user.

        Everything that is returned passes through the secret redactor first,
        so a preview can never leak an API key that happens to be part of the
        prompt, a skill or a tool description.
        """
        assembled = self.assemble(
            list(history or []),
            metadata,
            skills=skills,
            tool_schemas=tool_schemas,
            active_packs=active_packs,
            context_length=context_length,
        )
        schemas: list[dict[str, Any]] = []
        for schema in assembled.tool_schemas:
            if isinstance(schema, dict):
                payload = dict(schema)
            else:
                payload = {
                    "name": getattr(schema, "name", ""),
                    "description": getattr(schema, "description", ""),
                    "parameters": getattr(schema, "parameters", {}) or {},
                }
            schemas.append(payload)

        skills_payload: list[Any] = [
            skill
            if isinstance(skill, dict)
            else {
                "name": getattr(skill, "name", ""),
                "instructions": getattr(skill, "instructions", ""),
            }
            for skill in (skills or [])
        ]

        system_prompt = assembled.system_prompt
        if redactor is not None:
            system_prompt = redactor.redact_text(system_prompt)
            schemas = redactor.redact_value(schemas)
            skills_payload = redactor.redact_value(skills_payload)

        breakdown = assembled.breakdown
        tokens = breakdown.to_dict()
        return {
            "system_prompt": system_prompt,
            "tool_schemas": schemas,
            "active_packs": list(assembled.active_packs),
            "loaded_skills": assembled.loaded_skills,
            "skills": skills_payload,
            "trimmed_messages": assembled.trimmed_messages,
            "estimated_tokens": breakdown.total,
            "tokens": tokens,
            "token_breakdown": tokens,
        }

    @staticmethod
    def fingerprint(messages: list[ChatMessage]) -> str:
        """Stable hash of the assembled prefix, useful for cache diagnostics."""
        payload = [
            {"role": m.role, "content": m.content} for m in messages[:1]
        ]
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]
