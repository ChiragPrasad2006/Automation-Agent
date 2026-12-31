"""OpenAI-compatible streaming provider.

Works against both the local ``llama-server.exe`` (``/v1/chat/completions``) and
the cloud DSH / DeepSeek gateway.
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

import httpx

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


class OpenAICompatProvider(ModelProvider):
    """Streams from any endpoint that implements the OpenAI chat-completions API."""

    name = "openai_compat"

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        model: str = "",
        timeout: float = 300.0,
        is_local: bool = True,
        extra_headers: dict[str, str] | None = None,
        enable_thinking: bool | None = None,
        max_output_tokens: int | None = None,
        thinking_budget_tokens: int | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.is_local = is_local
        self.extra_headers = extra_headers or {}
        self.enable_thinking = enable_thinking
        self.max_output_tokens = max_output_tokens
        self.thinking_budget_tokens = thinking_budget_tokens

    @property
    def endpoint(self) -> str:
        base = self.base_url
        if base.endswith("/v1"):
            return f"{base}/chat/completions"
        return f"{base}/v1/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        headers.update(self.extra_headers)
        return headers

    @staticmethod
    def _message_payload(
        messages: list[ChatMessage], mapper: ToolNameMap | None = None
    ) -> list[dict[str, Any]]:
        name_map = mapper or ToolNameMap.from_messages(messages)
        payload: list[dict[str, Any]] = []
        for message in messages:
            item: dict[str, Any] = {"role": message.role, "content": message.content}
            if message.name:
                item["name"] = (
                    name_map.to_wire(message.name)
                    if message.role == "tool"
                    else message.name
                )
            if message.tool_call_id:
                item["tool_call_id"] = message.tool_call_id
            if message.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": call.id or f"call_{index}",
                        "type": "function",
                        "function": {
                            "name": name_map.to_wire(call.name),
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                    for index, call in enumerate(message.tool_calls)
                ]
            payload.append(item)
        return payload

    @staticmethod
    def _tool_payload(
        tools: list[ToolSchema], mapper: ToolNameMap | None = None
    ) -> list[dict[str, Any]]:
        name_map = mapper or ToolNameMap(tool.name for tool in tools)
        return [
            {
                "type": "function",
                "function": {
                    "name": name_map.to_wire(tool.name),
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        name_map = ToolNameMap.from_request(request)
        effective_max_tokens = (
            request.max_tokens
            if "max_tokens" in request.model_fields_set
            else (self.max_output_tokens or request.max_tokens)
        )
        body: dict[str, Any] = {
            "model": request.model or self.model,
            "messages": self._message_payload(request.messages, mapper=name_map),
            "stream": True,
            "temperature": request.temperature,
            "max_tokens": effective_max_tokens,
        }
        effective_thinking = (
            request.enable_thinking
            if request.enable_thinking is not None
            else self.enable_thinking
        )
        if effective_thinking is not None and (
            self.is_local or self.enable_thinking is not None
        ):
            body["chat_template_kwargs"] = {"enable_thinking": effective_thinking}
        effective_budget = (
            request.thinking_budget_tokens
            if request.thinking_budget_tokens is not None
            else self.thinking_budget_tokens
        )
        if self.is_local and effective_thinking is not False and effective_budget is not None:
            body["thinking_budget_tokens"] = effective_budget
        if request.response_schema is not None and self.is_local:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "schema": request.response_schema,
                    "strict": True,
                },
            }
        if request.tools:
            body["tools"] = self._tool_payload(request.tools, mapper=name_map)

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            async with client.stream(
                "POST", self.endpoint, json=body, headers=self._headers()
            ) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode("utf-8", "replace")
                    raise RuntimeError(
                        f"{self.name} request failed ({response.status_code}): {detail[:500]}"
                    )
                tool_accumulator: dict[int, dict[str, Any]] = {}
                finish_reason: str | None = None
                prompt_tokens: int | None = None
                completion_tokens: int | None = None
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    usage = chunk.get("usage")
                    if isinstance(usage, dict):
                        if usage.get("prompt_tokens") is not None:
                            prompt_tokens = int(usage["prompt_tokens"])
                        if usage.get("completion_tokens") is not None:
                            completion_tokens = int(usage["completion_tokens"])
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content")
                        if reasoning:
                            yield ProviderDelta(
                                type=DeltaType.REASONING, reasoning_text=reasoning
                            )
                        text = delta.get("content")
                        if text:
                            yield ProviderDelta(type=DeltaType.TEXT, text=text)
                        for call in delta.get("tool_calls") or []:
                            index = int(call.get("index", 0))
                            entry = tool_accumulator.setdefault(
                                index, {"id": "", "name": "", "arguments": ""}
                            )
                            if call.get("id"):
                                entry["id"] = call["id"]
                            function = call.get("function") or {}
                            if function.get("name"):
                                entry["name"] += function["name"]
                            if function.get("arguments"):
                                entry["arguments"] += function["arguments"]
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]

                for index in sorted(tool_accumulator):
                    entry = tool_accumulator[index]
                    arguments: dict[str, Any] = {}
                    raw_args = entry.get("arguments") or ""
                    if raw_args.strip():
                        try:
                            parsed = json.loads(raw_args)
                            arguments = parsed if isinstance(parsed, dict) else {"__invalid_json__": raw_args}
                        except json.JSONDecodeError:
                            logger.warning("Unparseable tool arguments: %s", raw_args[:200])
                            arguments = {"__invalid_json__": raw_args}
                    yield ProviderDelta(
                        type=DeltaType.TOOL_CALL,
                        tool_call=ToolCall(
                            id=entry.get("id") or new_id("call"),
                            name=name_map.to_canonical(entry.get("name") or ""),
                            arguments=arguments,
                        ),
                    )
                yield ProviderDelta(
                    type=DeltaType.DONE,
                    finish_reason=finish_reason or "stop",
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
