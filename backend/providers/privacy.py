"""Secret redaction applied to every cloud egress path."""

from __future__ import annotations

import re
from typing import Any

from backend.core.state import ChatMessage

# Ordered most-specific-first so a prefixed key is not matched by a looser rule.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}")),
    ("openai_key", re.compile(r"\bsk-(?!ant-)[A-Za-z0-9_\-]{16,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35,}")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{16,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(api[_-]?key|apikey|secret|token|password|passwd|access[_-]?key|"
            r"private[_-]?key|authorization)\b\s*[:=]\s*[\"']?[^\s\"',;]{6,}"
        ),
    ),
]

REDACTION_PLACEHOLDER = "[REDACTED:{kind}]"


class SecretRedactor:
    """Replaces API keys, tokens and credential assignments with placeholders."""

    def __init__(self, patterns: list[tuple[str, re.Pattern[str]]] | None = None) -> None:
        self.patterns = patterns if patterns is not None else SECRET_PATTERNS

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        redacted = text
        for kind, pattern in self.patterns:
            redacted = pattern.sub(REDACTION_PLACEHOLDER.format(kind=kind), redacted)
        return redacted

    def redact_value(self, value: Any) -> Any:
        """Recursively redact strings inside dicts/lists."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {k: self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(v) for v in value]
        return value

    def redact_messages(self, messages: list[ChatMessage]) -> list[ChatMessage]:
        """Return copies of the messages with secrets redacted."""
        out: list[ChatMessage] = []
        for message in messages:
            copied = message.model_copy(deep=True)
            copied.content = self.redact_text(copied.content)
            copied.tool_calls = [
                tool_call.model_copy(
                    update={"arguments": self.redact_value(tool_call.arguments)}
                )
                for tool_call in copied.tool_calls
            ]
            out.append(copied)
        return out
