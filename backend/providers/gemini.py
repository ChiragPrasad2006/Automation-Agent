"""Gemini API adapter (google-genai SDK).

Implements the same normalized streaming contract as the OpenAI-compatible
provider so the orchestrator never needs to know which vendor answered.
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

from backend.core.state import ChatMessage, ToolCall, new_id
from backend.providers.base import (
    ChatRequest,
    DeltaType,
    ModelProvider,
    ProviderDelta,
    ToolNameMap,
    ToolSchema,
)

logger = logging.getLogger(__name__)


class GeminiProvider(ModelProvider):
    """Streams from the Gemini API via google-genai."""

    name = "gemini"
    is_local = False

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        self.api_key = api_key
        self.model = model
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            if not self.api_key:
                raise RuntimeError("GEMINI_API_KEY is not configured")
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    @staticmethod
    def _parse_tool_response(content: str) -> dict[str, Any]:
        if not content:
            return {"result": ""}
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return {"result": content}
        if isinstance(parsed, dict):
            return parsed
        return {"result": parsed}

    @classmethod
    def _to_contents(
        cls, messages: list[ChatMessage], mapper: ToolNameMap | None = None
    ) -> list[dict[str, Any]]:
        name_map = mapper or ToolNameMap.from_messages(messages)
        contents: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "system":
                continue
            if message.role == "tool":
                part = {
                    "functionResponse": {
                        "name": name_map.to_wire(message.name or "tool"),
                        "response": cls._parse_tool_response(message.content),
                    }
                }
                # Gemini requires consecutive function responses for one model turn
                # to be grouped in a single user Content entry.
                if (
                    contents
                    and contents[-1]["role"] == "user"
                    and all("functionResponse" in p for p in contents[-1]["parts"])
                ):
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
                continue

            role = "model" if message.role == "assistant" else "user"
            parts: list[dict[str, Any]] = []
            if message.content:
                parts.append({"text": message.content})
            if message.tool_calls:
                for call in message.tool_calls:
                    parts.append(
                        {
                            "functionCall": {
                                "name": name_map.to_wire(call.name),
                                "args": call.arguments,
                            }
                        }
                    )
            if not parts:
                continue
            contents.append({"role": role, "parts": parts})
        return contents

    @staticmethod
    def _to_tools(
        tools: list[ToolSchema], mapper: ToolNameMap | None = None
    ) -> list[dict[str, Any]]:
        name_map = mapper or ToolNameMap(tool.name for tool in tools)
        declarations = []
        for tool in tools:
            parameters = tool.parameters or {"type": "object", "properties": {}}
            declarations.append(
                {
                    "name": name_map.to_wire(tool.name),
                    "description": tool.description,
                    "parameters": parameters,
                }
            )
        if not declarations:
            return []
        return [{"function_declarations": declarations}]

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        from google.genai import types

        client = self._get_client()
        name_map = ToolNameMap.from_request(request)
        system_parts = [m.content for m in request.messages if m.role == "system" and m.content]
        config_kwargs: dict[str, Any] = {
            "temperature": request.temperature,
            "max_output_tokens": request.max_tokens,
        }
        if system_parts:
            config_kwargs["system_instruction"] = "\n\n".join(system_parts)
        if request.tools:
            config_kwargs["tools"] = self._to_tools(request.tools, mapper=name_map)

        config = types.GenerateContentConfig(**config_kwargs)
        contents = self._to_contents(request.messages, mapper=name_map)

        stream = await client.aio.models.generate_content_stream(
            model=request.model or self.model, contents=contents, config=config
        )
        prompt_tokens: int | None = None
        completion_tokens: int | None = None
        async for chunk in stream:
            usage = getattr(chunk, "usage_metadata", None)
            if usage is not None:
                pt = getattr(usage, "prompt_token_count", None)
                ct = getattr(usage, "candidates_token_count", None)
                if pt is not None:
                    prompt_tokens = int(pt)
                if ct is not None:
                    completion_tokens = int(ct)
            text = getattr(chunk, "text", None)
            if text:
                yield ProviderDelta(type=DeltaType.TEXT, text=text)
            function_calls = getattr(chunk, "function_calls", None) or []
            for call in function_calls:
                arguments = dict(getattr(call, "args", None) or {})
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id=getattr(call, "id", "") or new_id("call"),
                        name=name_map.to_canonical(getattr(call, "name", "") or ""),
                        arguments=arguments,
                    ),
                )
        yield ProviderDelta(
            type=DeltaType.DONE,
            finish_reason="stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None and hasattr(client, "aio") and hasattr(client.aio, "close"):
            await client.aio.close()
