"""Deterministic, prefix-cache-friendly prompt assembly.

Ordering is strict and stable so llama.cpp can reuse the KV cache across
multi-turn tool loops:

    [Static Core Prompt] -> [Pinned Session Metadata] -> [Append-Only History]
"""

from __future__ import annotations

import hashlib
import json

from backend.core.state import ChatMessage

STATIC_CORE_PROMPT = """You are the local coding and automation agent of a local-first platform.
Rules:
- Use the provided tools when they help; never fabricate tool results.
- Keep answers concise and technical.
- When a tool needs approval, explain what it will do and wait for the user.
- Never invent file contents, command output, or system state.
"""

PINNED_HEADER = "## Pinned session metadata"


class ContextBuilder:
    """Builds the request messages in a deterministic order."""

    def __init__(self, static_prompt: str = STATIC_CORE_PROMPT) -> None:
        self.static_prompt = static_prompt

    def build_system_message(self, metadata: dict[str, object] | None = None) -> str:
        """Static core prompt followed by pinned session metadata."""
        parts = [self.static_prompt.rstrip()]
        if metadata:
            payload = json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2)
            parts.append(f"{PINNED_HEADER}\n```json\n{payload}\n```")
        return "\n\n".join(parts)

    def build(
        self,
        history: list[ChatMessage],
        metadata: dict[str, object] | None = None,
    ) -> list[ChatMessage]:
        """Return the full ordered message list for a provider request."""
        messages: list[ChatMessage] = [
            ChatMessage(role="system", content=self.build_system_message(metadata))
        ]
        messages.extend(history)
        return messages

    @staticmethod
    def fingerprint(messages: list[ChatMessage]) -> str:
        """Stable hash of the assembled prefix, useful for cache diagnostics."""
        payload = [
            {"role": m.role, "content": m.content} for m in messages[:1]
        ]
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]
