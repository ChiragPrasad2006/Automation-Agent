"""Phase 3 — token-budgeted context builder and the effective-context preview."""

from __future__ import annotations

import json

from backend.core.context_builder import (
    TRIM_PLACEHOLDER,
    ContextBuilder,
    estimate_messages_tokens,
    estimate_tokens,
    estimate_tool_schema_tokens,
)
from backend.core.state import ChatMessage
from backend.providers.privacy import SecretRedactor

SKILLS = [
    {"name": "debugging", "instructions": "Reproduce, isolate, explain, fix."},
    {"name": "code-review", "instructions": "Read the diff, check correctness."},
]


def long_history(count: int = 30, size: int = 4000) -> list[ChatMessage]:
    """A history with big tool bodies."""
    history: list[ChatMessage] = []
    for index in range(count):
        history.append(
            ChatMessage(
                role="tool",
                content=f"tool output {index} " + ("x" * size),
                name="filesystem.read_file",
                tool_call_id=f"c{index}",
            )
        )
        history.append(
            ChatMessage(
                role="assistant",
                content=f"answer {index} " + ("y" * 200),
            )
        )
    return history


# ----------------------------------------------------------- token estimate
def test_the_token_estimator_is_dependency_free_and_deterministic() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 2  # 4 / 3.8 -> 2
    assert estimate_tokens("a" * 38) == 10
    assert estimate_tokens("a" * 38) == estimate_tokens("a" * 38)


def test_message_and_schema_estimates_include_the_framing() -> None:
    message = ChatMessage(role="user", content="hello")
    assert estimate_messages_tokens([message]) > estimate_tokens("hello")

    schemas = [
        {"name": "a.tool", "description": "x" * 100, "parameters": {"type": "object"}}
    ]
    assert estimate_tool_schema_tokens(schemas) > 0


def test_the_breakdown_reports_every_section() -> None:
    builder = ContextBuilder()
    assembled = builder.assemble(
        [ChatMessage(role="user", content="hello")],
        {"session_id": "s1"},
        skills=SKILLS,
        tool_schemas=[{"name": "a.tool", "description": "d", "parameters": {}}],
        context_length=4096,
    )
    breakdown = assembled.breakdown

    assert breakdown.core_prompt > 0
    assert breakdown.project_metadata > 0
    assert breakdown.skills > 0
    assert breakdown.tool_schemas > 0
    assert breakdown.history > 0
    assert breakdown.total == (
        breakdown.core_prompt
        + breakdown.project_metadata
        + breakdown.skills
        + breakdown.tool_schemas
        + breakdown.history
    )
    assert breakdown.max_context == 4096
    assert 0 < breakdown.utilization_percent < 100


# ------------------------------------------------------------ prefix stable
def test_the_prefix_is_byte_identical_across_steps() -> None:
    builder = ContextBuilder()
    metadata = {"session_id": "s1", "profile_id": "local"}

    first = builder.build([ChatMessage(role="user", content="one")], metadata, skills=SKILLS)
    second = builder.build(
        [ChatMessage(role="user", content="one"), ChatMessage(role="user", content="two")],
        metadata,
        skills=SKILLS,
    )

    assert first[0].content == second[0].content
    assert builder.fingerprint(first) == builder.fingerprint(second)


def test_the_skills_are_sorted_deterministically() -> None:
    builder = ContextBuilder()
    metadata = {"session_id": "s1"}

    forward = builder.build([], metadata, skills=SKILLS)
    backward = builder.build([], metadata, skills=list(reversed(SKILLS)))

    assert forward[0].content == backward[0].content
    assert forward[0].content.index("### code-review") < forward[0].content.index("### debugging")


def test_the_pinned_sections_come_in_the_documented_order() -> None:
    builder = ContextBuilder()
    system = builder.build_system_message({"session_id": "s1"}, skills=SKILLS)

    assert system.index("local coding and automation agent") < system.index(
        "## Pinned session metadata"
    )
    assert system.index("## Pinned session metadata") < system.index(
        "## Pinned loaded skills"
    )


def test_no_counter_or_timestamp_leaks_into_the_prefix() -> None:
    builder = ContextBuilder()
    metadata = {"session_id": "s1"}
    system = builder.build_system_message(metadata)
    assert "step" not in system.lower()
    assert "timestamp" not in system.lower()


# -------------------------------------------------------------- trimming
def test_old_tool_outputs_are_trimmed_above_the_soft_budget() -> None:
    builder = ContextBuilder(context_length=2048)
    history = long_history(count=30, size=4000)

    trimmed, trimmed_count = builder.trim_history(history, context_length=2048)

    assert trimmed_count > 0
    assert any(message.content == TRIM_PLACEHOLDER for message in trimmed)
    # The most recent messages are never trimmed.
    assert trimmed[-1].content == history[-1].content
    # The message count never changes.
    assert len(trimmed) == len(history)


def test_the_history_is_left_alone_below_the_soft_budget() -> None:
    builder = ContextBuilder(context_length=65536)
    history = [ChatMessage(role="user", content="short")]

    trimmed, trimmed_count = builder.trim_history(history, context_length=65536)
    assert trimmed_count == 0
    assert trimmed[0].content == "short"


def test_the_trimming_is_deterministic() -> None:
    builder = ContextBuilder(context_length=2048)
    history = long_history(count=12, size=3000)

    first, first_count = builder.trim_history(history, context_length=2048)
    second, second_count = builder.trim_history(history, context_length=2048)

    assert first_count == second_count
    assert [m.content for m in first] == [m.content for m in second]


def test_the_assembled_history_respects_the_budget() -> None:
    builder = ContextBuilder(context_length=2048)
    history = long_history(count=30, size=4000)

    assembled = builder.assemble(history, {"session_id": "s1"}, context_length=2048)
    raw = estimate_messages_tokens(history)

    assert assembled.trimmed_messages > 0
    # The trimmed history is far smaller than the raw one.
    assert assembled.breakdown.history < raw / 2
    # The most recent turns are intact.
    assert assembled.messages[-1].content == history[-1].content


def test_trim_history_counts_old_non_tool_messages_against_budget() -> None:
    builder = ContextBuilder(context_length=2048)
    # Soft budget is 2048 * 0.75 = 1536 tokens.
    # Place a small-ish old tool output BEFORE a huge user message so that
    # counting the user message pushes the total over budget and trims the tool.
    history: list[ChatMessage] = [
        ChatMessage(
            role="tool",
            content="old tool " + ("a" * 1200),
            name="filesystem.read_file",
            tool_call_id="c0",
        ),
        ChatMessage(role="user", content="x" * 6000),
    ]
    for i in range(8):
        history.append(ChatMessage(role="user", content=f"recent {i}"))

    trimmed, trimmed_count = builder.trim_history(history, context_length=2048)
    assert trimmed_count == 1
    assert trimmed[0].content == TRIM_PLACEHOLDER


# --------------------------------------------------------------- preview
def test_the_preview_exposes_the_effective_context() -> None:
    builder = ContextBuilder()
    preview = builder.preview(
        [ChatMessage(role="user", content="hello")],
        {"session_id": "s1"},
        skills=SKILLS,
        tool_schemas=[{"name": "a.tool", "description": "d", "parameters": {}}],
        active_packs=["core"],
        context_length=4096,
    )

    assert "local coding and automation agent" in preview["system_prompt"]
    assert preview["active_packs"] == ["core"]
    assert preview["loaded_skills"] == ["code-review", "debugging"]
    assert preview["tool_schemas"][0]["name"] == "a.tool"
    assert preview["estimated_tokens"] == preview["tokens"]["total"]
    assert preview["tokens"]["max_context"] == 4096
    json.dumps(preview)


def test_the_preview_redacts_secrets() -> None:
    builder = ContextBuilder()
    redactor = SecretRedactor()
    secret = "sk-ant-abcdefghijklmnopqrstuvwxyz012345"

    preview = builder.preview(
        [ChatMessage(role="user", content="hello")],
        {"session_id": "s1", "api_key": secret},
        skills=[{"name": "leaky", "instructions": f"use {secret}"}],
        tool_schemas=[
            {"name": "a.tool", "description": f"token: {secret}", "parameters": {}}
        ],
        redactor=redactor,
    )

    assert secret not in preview["system_prompt"]
    assert "[REDACTED" in preview["system_prompt"]
    assert secret not in json.dumps(preview["tool_schemas"])
    assert secret not in json.dumps(preview["skills"])
    assert secret not in json.dumps(preview)


def test_the_preview_reports_the_utilisation() -> None:
    builder = ContextBuilder()
    preview = builder.preview([], {"session_id": "s1"}, context_length=1000)
    assert preview["tokens"]["utilization_percent"] >= 0
    assert preview["token_breakdown"] == preview["tokens"]
