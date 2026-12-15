"""Provider-facing abstractions and normalized streaming types."""

from __future__ import annotations

import abc
from enum import Enum
from typing import Any, AsyncIterator

from pydantic import BaseModel, Field

from backend.core.state import ChatMessage, ToolCall


class ToolSchema(BaseModel):
    """Normalized tool definition shared by every provider."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class DeltaType(str, Enum):
    TEXT = "text"
    TOOL_CALL = "tool_call"
    DONE = "done"


class ProviderDelta(BaseModel):
    """One normalized streaming chunk."""

    type: DeltaType = DeltaType.TEXT
    text: str = ""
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


class ModelProvider(abc.ABC):
    """Abstract model provider (local llama.cpp, OpenAI-compatible, Gemini)."""

    name: str = "provider"
    is_local: bool = True

    @abc.abstractmethod
    def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        """Yield normalized deltas for the given request."""

    async def close(self) -> None:  # pragma: no cover - overridden when needed
        return None
