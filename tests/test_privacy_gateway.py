"""Secret redaction and the provider gateway (circuit breaker + fallback)."""

from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import AsyncIterator

import pytest

from backend.config import ModelProfile, ProfileKind
from backend.core.state import ChatMessage, ToolCall
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import CircuitBreaker, ModelGateway, ProviderRouter
from backend.providers.gemini import GeminiProvider
from backend.providers.llama_manager import IS_WINDOWS, LlamaServerManager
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
        "system.get_time",
        "models.list_profiles",
    ]
    assert contents[2]["role"] == "user"
    assert [p["functionResponse"]["name"] for p in contents[2]["parts"]] == [
        "system.get_time",
        "models.list_profiles",
    ]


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
