"""Session compaction (Phase 7).

A long session fills the context window with turns that no longer matter.
Compaction summarizes the **older** turns into a single block stored in
``sessions.compacted_summary`` and drops the compacted turns from the
history, so the budget is reclaimed without losing the thread of the
conversation.

Two summary sources are supported:

* the **deterministic extractive** summary — the default.  It picks the
  key turns (the user requests and the assistant answers) and truncates
  them.  No model call, no network, fully reproducible;
* the **model** summary — optional.  The active profile summarizes the
  compacted turns.  A model failure falls back to the extractive summary,
  so compaction never fails because of the provider.
"""

from __future__ import annotations

import logging
from typing import Any, Sequence

from backend.core.state import ChatMessage

logger = logging.getLogger(__name__)

#: How many of the most recent turns are kept verbatim.
DEFAULT_KEEP_RECENT = 8

#: The maximum length of the extractive summary.
MAX_SUMMARY_CHARS = 4000

#: The prompt used for the model summary.
COMPACTION_PROMPT = (
    "Summarize the conversation so far. Keep the user's goal, the decisions "
    "that were made and the concrete facts that were established. Be brief "
    "and factual — do not invent anything that was not said."
)


def extractive_summary(messages: Sequence[ChatMessage]) -> str:
    """Build a deterministic summary of the given messages.

    The summary keeps the user turns and the assistant answers, in order,
    each truncated to a single readable line.  The result only depends on
    the messages, so the same input always produces the same output.
    """
    lines: list[str] = []
    for message in messages:
        if message.role not in {"user", "assistant"}:
            continue
        content = " ".join((message.content or "").split())
        if not content:
            continue
        label = "User" if message.role == "user" else "Assistant"
        lines.append(f"{label}: {content[:400]}")
    if not lines:
        return ""
    summary = "\n".join(lines)
    if len(summary) > MAX_SUMMARY_CHARS:
        summary = summary[:MAX_SUMMARY_CHARS].rstrip()
    return summary


async def model_summary(
    gateway: Any,
    profile_id: str,
    messages: Sequence[ChatMessage],
    *,
    priority: Any = None,
) -> str:
    """Summarize the messages with the model.

    Returns an empty string when the provider fails — the caller then falls
    back to the extractive summary.
    """
    from backend.providers.base import ChatRequest, DeltaType

    if not profile_id or profile_id not in getattr(gateway, "profiles", {}):
        return ""
    conversation = "\n".join(
        f"{m.role}: {(m.content or '')[:600]}"
        for m in messages
        if m.role in {"user", "assistant"} and (m.content or "").strip()
    )
    if not conversation.strip():
        return ""
    request = ChatRequest(
        messages=[
            ChatMessage(role="system", content=COMPACTION_PROMPT),
            ChatMessage(role="user", content=conversation),
        ]
    )
    parts: list[str] = []
    try:
        async for delta in gateway.stream_chat(profile_id, request, priority=priority):
            if delta.type is DeltaType.TEXT:
                parts.append(delta.text)
    except Exception as exc:  # noqa: BLE001 - a provider failure is not fatal
        logger.warning("The compaction model call failed: %s", exc)
        return ""
    return "".join(parts).strip()


def split_messages(
    messages: Sequence[ChatMessage], *, keep_recent: int = DEFAULT_KEEP_RECENT
) -> tuple[list[ChatMessage], list[ChatMessage]]:
    """Split the history into the compacted part and the kept tail.

    The split is deterministic: the last ``keep_recent`` messages are kept
    verbatim, everything before them is compacted.
    """
    items = list(messages)
    if keep_recent <= 0:
        return items, []
    if len(items) <= keep_recent:
        return [], items
    return items[: len(items) - keep_recent], items[len(items) - keep_recent :]


__all__ = [
    "COMPACTION_PROMPT",
    "DEFAULT_KEEP_RECENT",
    "MAX_SUMMARY_CHARS",
    "extractive_summary",
    "model_summary",
    "split_messages",
]
