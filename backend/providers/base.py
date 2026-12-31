"""Provider-facing abstractions and normalized streaming types."""

from __future__ import annotations

import abc
import hashlib
import re
from enum import Enum
from typing import Any, AsyncIterator, Iterable

from pydantic import BaseModel, Field

from backend.core.state import ChatMessage, ToolCall

_INVALID_TOOL_CHAR_RE = re.compile(r"[^a-zA-Z0-9_-]")


def sanitize_tool_name(name: str) -> str:
    """Convert a canonical tool name to a gateway-safe ``^[a-zA-Z0-9_-]+$`` name."""
    raw = str(name or "")
    if not raw:
        return "tool"
    replaced = raw.replace(".", "__")
    wire = _INVALID_TOOL_CHAR_RE.sub(lambda m: f"_x{ord(m.group(0)):02x}_", replaced)
    if len(wire) > 64:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        wire = f"{wire[:55]}_{digest}"
    return wire or "tool"


class ToolNameMap:
    """Reversible canonical <-> wire-safe tool name mapper for one request."""

    def __init__(self, canonical_names: Iterable[str] = ()) -> None:
        self._to_wire: dict[str, str] = {}
        self._to_canonical: dict[str, str] = {}
        for name in canonical_names:
            self.register(name)

    @classmethod
    def from_messages(cls, messages: Iterable[ChatMessage]) -> "ToolNameMap":
        names: list[str] = []
        for message in messages:
            if message.role == "tool" and message.name:
                names.append(message.name)
            for call in message.tool_calls:
                if call.name:
                    names.append(call.name)
        return cls(names)

    @classmethod
    def from_request(cls, request: "ChatRequest") -> "ToolNameMap":
        mapper = cls(tool.name for tool in request.tools)
        for message in request.messages:
            if message.role == "tool" and message.name:
                mapper.register(message.name)
            for call in message.tool_calls:
                if call.name:
                    mapper.register(call.name)
        return mapper

    def register(self, canonical: str) -> str:
        if not canonical:
            return ""
        if canonical in self._to_wire:
            return self._to_wire[canonical]
        base = sanitize_tool_name(canonical)
        wire = base
        suffix = 2
        while wire in self._to_canonical and self._to_canonical[wire] != canonical:
            tag = f"_{suffix}"
            wire = f"{base[: 64 - len(tag)]}{tag}"
            suffix += 1
        self._to_wire[canonical] = wire
        self._to_canonical[wire] = canonical
        return wire

    def to_wire(self, canonical: str) -> str:
        return self.register(canonical) if canonical else ""

    def to_canonical(self, wire: str) -> str:
        if not wire:
            return ""
        if wire in self._to_canonical:
            return self._to_canonical[wire]
        return wire.replace("__", ".")


class ToolSchema(BaseModel):
    """Normalized tool definition shared by every provider."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class DeltaType(str, Enum):
    TEXT = "text"
    REASONING = "reasoning"
    TOOL_CALL = "tool_call"
    DONE = "done"


class ProviderDelta(BaseModel):
    """One normalized streaming chunk."""

    type: DeltaType = DeltaType.TEXT
    text: str = ""
    reasoning_text: str = ""
    tool_call: ToolCall | None = None
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class ChatRequest(BaseModel):
    """A provider-agnostic chat completion request."""

    messages: list[ChatMessage] = Field(default_factory=list)
    tools: list[ToolSchema] = Field(default_factory=list)
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 2048
    enable_thinking: bool | None = None
    thinking_budget_tokens: int | None = None
    response_schema: dict[str, Any] | None = None


class ModelProvider(abc.ABC):
    """Abstract model provider (local llama.cpp, OpenAI-compatible, Gemini)."""

    name: str = "provider"
    is_local: bool = True

    @abc.abstractmethod
    def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        """Yield normalized deltas for the given request."""

    async def close(self) -> None:  # pragma: no cover - overridden when needed
        return None
