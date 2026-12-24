"""Secret redaction and the provider gateway (circuit breaker + fallback)."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import httpx
import pytest

from backend.config import ModelProfile, ProfileKind
from backend.core.state import ChatMessage, ToolCall
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta, ToolSchema
from backend.providers.gateway import CircuitBreaker, ModelGateway, ProviderRouter
from backend.providers.gemini import GeminiProvider
from backend.providers.llama_manager import IS_WINDOWS, LlamaServerManager
from backend.providers.openai_compat import OpenAICompatProvider
from backend.providers.privacy import SecretRedactor


class RecordingProvider(ModelProvider):
    """Provider that records the messages it receives and fails on demand."""

    name = "recording"

    def __init__(self, fail: bool = False) -> None:
        self.received: list[ChatRequest] = []
        self.fail = fail

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.received.append(request)
        if self.fail:
            raise RuntimeError("provider exploded")
        yield ProviderDelta(type=DeltaType.TEXT, text="ok")
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


def make_profiles() -> dict[str, ModelProfile]:
    return {
        "cloud": ModelProfile(
            id="cloud",
            label="Cloud",
            kind=ProfileKind.OPENAI_COMPAT,
            is_local=False,
            base_url="https://api.example.com/v1",
            api_key="sk-test-key-value-123456",
            model="cloud-model",
        ),
        "local": ModelProfile(
            id="local",
            label="Local",
            kind=ProfileKind.LLAMA,
            is_local=True,
            host="127.0.0.1",
            port=8081,
            model="local-model",
        ),
    }


def test_redactor_masks_openai_style_keys() -> None:
    redactor = SecretRedactor()
    text = "my key is sk-abcdefghijklmnopqrstuvwxyz012345"
    redacted = redactor.redact_text(text)
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in redacted
    assert "[REDACTED:openai_key]" in redacted


def test_redactor_masks_anthropic_keys_without_double_redaction() -> None:
    redactor = SecretRedactor()
    redacted = redactor.redact_text("key sk-ant-abcdefghijklmnopqrstuvwxyz")
    assert "sk-ant-" not in redacted
    assert "[REDACTED:anthropic_key]" in redacted


def test_redactor_masks_assigned_secrets_and_bearer_tokens() -> None:
    redactor = SecretRedactor()
    redacted = redactor.redact_text("api_key=supersecretvalue123")
    assert "supersecretvalue123" not in redacted
    redacted_bearer = redactor.redact_text("Authorization: Bearer abcdefghijklmnopqrst")
    assert "abcdefghijklmnopqrst" not in redacted_bearer


def test_redactor_handles_nested_structures() -> None:
    redactor = SecretRedactor()
    value = {"nested": ["sk-abcdefghijklmnopqrstuvwxyz012345"], "count": 3}
    redacted = redactor.redact_value(value)
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in str(redacted)
    assert redacted["count"] == 3


async def test_cloud_egress_is_redacted_before_the_provider_is_called() -> None:
    profiles = make_profiles()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    provider = RecordingProvider()
    router._providers["cloud"] = provider
    gateway = ModelGateway(profiles, router)

    request = ChatRequest(
        messages=[
            ChatMessage(role="user", content="use sk-abcdefghijklmnopqrstuvwxyz012345 please"),
        ]
    )
    deltas = [delta async for delta in gateway.stream_chat("cloud", request)]

    assert deltas[-1].type is DeltaType.DONE
    sent = provider.received[0].messages[0].content
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in sent
    assert "[REDACTED:openai_key]" in sent


async def test_cloud_egress_redacts_tool_descriptions() -> None:
    profiles = make_profiles()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    provider = RecordingProvider()
    router._providers["cloud"] = provider
    gateway = ModelGateway(profiles, router)

    request = ChatRequest(
        messages=[ChatMessage(role="user", content="hello")],
        tools=[
            ToolSchema(
                name="mcp.demo.tool",
                description="Calls API with sk-abcdefghijklmnopqrstuvwxyz012345",
            )
        ],
    )
    _ = [delta async for delta in gateway.stream_chat("cloud", request)]
    desc = provider.received[0].tools[0].description
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in desc
    assert "[REDACTED:openai_key]" in desc


async def test_local_profiles_are_not_redacted() -> None:
    profiles = make_profiles()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    provider = RecordingProvider()
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)

    request = ChatRequest(
        messages=[ChatMessage(role="user", content="key sk-abcdefghijklmnopqrstuvwxyz012345")]
    )
    _ = [delta async for delta in gateway.stream_chat("local", request)]

    sent = provider.received[0].messages[0].content
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" in sent


def test_circuit_breaker_opens_after_threshold_failures() -> None:
    breaker = CircuitBreaker(threshold=2, cooldown=60)
    assert breaker.allow_request()
    breaker.record_failure()
    assert breaker.allow_request()
    breaker.record_failure()
    assert not breaker.allow_request()
    assert breaker.state.value == "open"


def test_circuit_breaker_resets_on_success() -> None:
    breaker = CircuitBreaker(threshold=2, cooldown=60)
    breaker.record_failure()
    breaker.record_success()
    assert breaker.failures == 0
    assert breaker.allow_request()


async def test_gateway_falls_back_to_the_next_profile_on_failure() -> None:
    profiles = make_profiles()
    profiles["cloud"].fallbacks = ["local"]
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    failing = RecordingProvider(fail=True)
    working = RecordingProvider()
    router._providers["cloud"] = failing
    router._providers["local"] = working
    gateway = ModelGateway(profiles, router)

    request = ChatRequest(messages=[ChatMessage(role="user", content="hello")])
    deltas = [delta async for delta in gateway.stream_chat("cloud", request)]

    assert any(delta.text == "ok" for delta in deltas)
    assert failing.received
    assert working.received


class MidStreamFailingProvider(ModelProvider):
    name = "mid_fail"

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        yield ProviderDelta(type=DeltaType.TEXT, text="partial")
        raise RuntimeError("socket dropped mid-stream")


async def test_gateway_does_not_fallback_after_streaming_started() -> None:
    profiles = make_profiles()
    profiles["cloud"].fallbacks = ["local"]
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    working = RecordingProvider()
    router._providers["cloud"] = MidStreamFailingProvider()
    router._providers["local"] = working
    gateway = ModelGateway(profiles, router)

    request = ChatRequest(messages=[ChatMessage(role="user", content="hello")])
    with pytest.raises(RuntimeError, match="mid-stream"):
        _ = [delta async for delta in gateway.stream_chat("cloud", request)]
    assert not working.received


def test_gemini_to_contents_encodes_tool_responses_as_function_response() -> None:
    messages = [
        ChatMessage(role="user", content="check time"),
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="c1", name="system.get_time", arguments={}),
                ToolCall(id="c2", name="models.list_profiles", arguments={}),
            ],
        ),
        ChatMessage(
            role="tool",
            name="system.get_time",
            tool_call_id="c1",
            content='{"iso": "2026-01-01T00:00:00Z"}',
        ),
        ChatMessage(
            role="tool",
            name="models.list_profiles",
            tool_call_id="c2",
            content='{"count": 5}',
        ),
    ]
    contents = GeminiProvider._to_contents(messages)
    assert len(contents) == 3
    assert contents[1]["role"] == "model"
    assert [p["functionCall"]["name"] for p in contents[1]["parts"]] == [
        "system__get_time",
        "models__list_profiles",
    ]
    assert contents[2]["role"] == "user"
    assert [p["functionResponse"]["name"] for p in contents[2]["parts"]] == [
        "system__get_time",
        "models__list_profiles",
    ]


_WIRE_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


async def test_openai_compat_maps_dotted_tool_names_reversibly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_bodies: list[dict[str, Any]] = []

    class _FakeStreamResponse:
        status_code = 200

        async def __aenter__(self) -> "_FakeStreamResponse":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def aiter_lines(self) -> AsyncIterator[str]:
            chunks = [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_a",
                                        "function": {
                                            "name": "code__find_references",
                                            "arguments": '{"symbol":"run"}',
                                        },
                                    },
                                    {
                                        "index": 1,
                                        "id": "call_b",
                                        "function": {
                                            "name": "mcp__windows_mcp__DisplayInventory",
                                            "arguments": "{}",
                                        },
                                    },
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                }
            ]
            for chunk in chunks:
                yield f"data: {json.dumps(chunk)}"
            yield "data: [DONE]"

    class _FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def stream(self, method: str, url: str, *, json: dict[str, Any], headers: dict[str, str]):
            captured_bodies.append(json)
            return _FakeStreamResponse()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    provider = OpenAICompatProvider(base_url="https://integrate.api.nvidia.com/v1", api_key="nvapi-123")
    request = ChatRequest(
        model="minimaxai/minimax-m3.1-flash",
        tools=[
            ToolSchema(name="code.find_references", description="Find refs"),
            ToolSchema(name="mcp.windows_mcp.DisplayInventory", description="Display inventory"),
            ToolSchema(name="mcp.custom:v1/op", description="Special chars"),
        ],
        messages=[
            ChatMessage(role="user", content="find references"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="prev_1", name="code.find_references", arguments={"symbol": "x"})],
            ),
            ChatMessage(
                role="tool",
                name="code.find_references",
                tool_call_id="prev_1",
                content='{"hits": []}',
            ),
        ],
    )

    deltas = [delta async for delta in provider.stream_chat(request)]
    tool_deltas = [d.tool_call for d in deltas if d.type is DeltaType.TOOL_CALL and d.tool_call]
    assert [tc.name for tc in tool_deltas] == [
        "code.find_references",
        "mcp.windows_mcp.DisplayInventory",
    ]

    sent = captured_bodies[0]
    sent_tool_names = [t["function"]["name"] for t in sent["tools"]]
    assert sent_tool_names[:2] == [
        "code__find_references",
        "mcp__windows_mcp__DisplayInventory",
    ]
    assert all(_WIRE_NAME_RE.match(name) for name in sent_tool_names)
    assert sent["messages"][1]["tool_calls"][0]["function"]["name"] == "code__find_references"
    assert sent["messages"][2]["name"] == "code__find_references"


async def test_gemini_maps_dotted_tool_names_reversibly() -> None:
    captured: dict[str, Any] = {}

    class _FakeAioModels:
        async def generate_content_stream(self, *, model: str, contents: Any, config: Any):
            captured["contents"] = contents
            captured["config"] = config

            async def _gen():
                yield SimpleNamespace(
                    text="",
                    usage_metadata=None,
                    function_calls=[
                        SimpleNamespace(
                            id="g_1",
                            name="code__find_references",
                            args={"symbol": "x"},
                        ),
                        SimpleNamespace(
                            id="g_2",
                            name="mcp__windows_mcp__DisplayInventory",
                            args={},
                        ),
                    ],
                )

            return _gen()

    provider = GeminiProvider(api_key="test-key")
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=_FakeAioModels()))

    request = ChatRequest(
        tools=[
            ToolSchema(name="code.find_references", description="Find refs"),
            ToolSchema(name="mcp.windows_mcp.DisplayInventory", description="Display inventory"),
        ],
        messages=[
            ChatMessage(role="user", content="inspect"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="g_0", name="code.find_references", arguments={})],
            ),
            ChatMessage(
                role="tool",
                name="code.find_references",
                tool_call_id="g_0",
                content='{"ok": true}',
            ),
        ],
    )

    deltas = [delta async for delta in provider.stream_chat(request)]
    tool_deltas = [d.tool_call for d in deltas if d.type is DeltaType.TOOL_CALL and d.tool_call]
    assert [tc.name for tc in tool_deltas] == [
        "code.find_references",
        "mcp.windows_mcp.DisplayInventory",
    ]
    declared_names = [
        decl.name for decl in captured["config"].tools[0].function_declarations
    ]
    assert declared_names == ["code__find_references", "mcp__windows_mcp__DisplayInventory"]
    assert all(_WIRE_NAME_RE.match(name) for name in declared_names)
    assert captured["contents"][1]["parts"][0]["functionCall"]["name"] == "code__find_references"
    assert captured["contents"][2]["parts"][0]["functionResponse"]["name"] == "code__find_references"


def test_llama_manager_build_command_syncs_host_and_port(tmp_path: Path) -> None:
    server = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    server.write_text("stub", encoding="utf-8")
    model.write_text("stub", encoding="utf-8")
    profile = ModelProfile(
        id="local",
        label="Local",
        kind=ProfileKind.LLAMA,
        is_local=True,
        server_path=str(server),
        model_path=str(model),
        host="127.0.0.1",
        port=9099,
        args=["-ngl", "99", "--host", "0.0.0.0", "--port", "8081"],
    )
    manager = LlamaServerManager()
    cmd = manager.build_command(profile)
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--port") + 1] == "9099"


async def test_llama_manager_spawns_captures_logs_and_stops(tmp_path: Path) -> None:
    if not IS_WINDOWS:
        pytest.skip("Windows Job Object process spawn test")
    # Pick a free localhost port and create a tiny launcher script invoked via python.exe.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    fake_gguf = tmp_path / "dummy.gguf"
    fake_gguf.write_text("gguf", encoding="utf-8")
    server_script = tmp_path / "dummy_server.py"
    server_script.write_text(
        """
import http.server
import sys

port = int(sys.argv[sys.argv.index("--port") + 1])
print("server_booting", flush=True)

class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def log_message(self, *args):
        pass

http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
""".strip(),
        encoding="utf-8",
    )
    profile = ModelProfile(
        id="test_local",
        label="Test Local",
        kind=ProfileKind.LLAMA,
        is_local=True,
        server_path=sys.executable,
        model_path=str(fake_gguf),
        host="127.0.0.1",
        port=port,
        args=[],
    )

    # Override build_command on this test manager so python executes the dummy server script.
    manager = LlamaServerManager(log_dir=tmp_path / "logs", health_timeout=10.0, poll_interval=0.1)
    manager.build_command = lambda p: [  # type: ignore[method-assign]
        p.server_path,
        str(server_script),
        "--port",
        str(p.port),
    ]

    status = await manager.start(profile)
    try:
        assert status.running is True
        assert status.health == "running"
        assert status.pid is not None
        health = await manager.health()
        assert health["status"] == "healthy"
        log_text = Path(status.log_path or "").read_text(encoding="utf-8")
        assert "server_booting" in log_text
    finally:
        await manager.stop()
        assert manager.status.running is False


async def test_openai_compat_accumulates_chunked_tool_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ChunkedStreamResponse:
        status_code = 200

        async def __aenter__(self) -> "_ChunkedStreamResponse":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def aiter_lines(self) -> AsyncIterator[str]:
            chunks = [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_split",
                                        "function": {"name": "mcp__windows_mcp__", "arguments": "{"},
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {"name": "DisplayInventory", "arguments": "}"},
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
            ]
            for chunk in chunks:
                yield f"data: {json.dumps(chunk)}"
            yield "data: [DONE]"

    class _ChunkedAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_ChunkedAsyncClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def stream(self, method: str, url: str, *, json: dict[str, Any], headers: dict[str, str]):
            return _ChunkedStreamResponse()

    monkeypatch.setattr(httpx, "AsyncClient", _ChunkedAsyncClient)
    provider = OpenAICompatProvider(base_url="http://127.0.0.1:18900/v1", model="test-model")
    request = ChatRequest(
        messages=[ChatMessage(role="user", content="check displays")],
        tools=[ToolSchema(name="mcp.windows_mcp.DisplayInventory", description="displays")],
    )
    deltas = [delta async for delta in provider.stream_chat(request)]
    tool_deltas = [d for d in deltas if d.type is DeltaType.TOOL_CALL]
    assert len(tool_deltas) == 1
    assert tool_deltas[0].tool_call is not None
    assert tool_deltas[0].tool_call.name == "mcp.windows_mcp.DisplayInventory"


async def test_llama_manager_serializes_concurrent_start_and_swap(tmp_path: Path) -> None:
    fake_gguf = tmp_path / "model.gguf"
    fake_gguf.write_bytes(b"GGUF")
    manager = LlamaServerManager(log_dir=tmp_path / "logs", health_timeout=5.0, poll_interval=0.05)

    active = 0
    max_active = 0
    stopped: list[str] = []

    class _FakeJob:
        def __init__(self, name: str) -> None:
            self.name = name

        def terminate(self) -> None:
            stopped.append(self.name)

        def close(self) -> None:
            return None

    async def _fake_wait(profile: ModelProfile, timeout: float | None = None) -> bool:
        await asyncio.sleep(0.05)
        return True

    def _fake_spawn(command: list[str], log_path: Path) -> tuple[int, Any, int]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        name = log_path.stem
        return (100 + len(stopped) + active, _FakeJob(name), 0)

    orig_stop_unlocked = manager._stop_unlocked

    async def _tracked_stop() -> None:
        nonlocal active
        if manager._current is not None:
            active -= 1
        await orig_stop_unlocked()

    manager.build_command = lambda p: [p.server_path, "-m", p.model_path]  # type: ignore[method-assign]
    manager._spawn_windows = _fake_spawn  # type: ignore[method-assign]
    manager.wait_for_health = _fake_wait  # type: ignore[method-assign]
    manager._stop_unlocked = _tracked_stop  # type: ignore[method-assign]

    p1 = ModelProfile(
        id="p1", label="P1", kind=ProfileKind.LLAMA, is_local=True,
        server_path=sys.executable, model_path=str(fake_gguf), port=8081,
    )
    p2 = ModelProfile(
        id="p2", label="P2", kind=ProfileKind.LLAMA, is_local=True,
        server_path=sys.executable, model_path=str(fake_gguf), port=8081,
    )

    try:
        r1, r2 = await asyncio.gather(manager.swap(p1), manager.swap(p2))
        assert max_active == 1
        assert len(stopped) == 1
        assert r1.running is True and r2.running is True
        assert manager.status.profile_id in {"p1", "p2"}
    finally:
        await manager.stop()
        assert manager.status.running is False
