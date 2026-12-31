"""Phase 10 tests: MoE 32K thinking profile, reasoning streaming, and budget controls."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from backend.automation.harness import DEFAULT_REVIEWER, CookbookHarness
from backend.config import ModelProfile, Settings, load_profiles
from backend.core.events import EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.core.state import ChatMessage
from backend.execution.command_runner import CommandResult, CommandRunner
from backend.providers.base import ChatRequest, DeltaType, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.providers.llama_manager import LlamaServerManager
from backend.providers.resource_scheduler import ResourceDeferred, ResourceScheduler
from backend.storage.db import init_db
from backend.storage.repository import Repository
from backend.tools.registry import ToolRegistry


def test_qwen35_35b_a3b_think_32k_profile_and_command_building(tmp_path, monkeypatch):
    binary = tmp_path / "llama-server.exe"
    model = tmp_path / "Qwen3.5-35B-A3B-IQ4_XS.gguf"
    binary.touch()
    model.touch()
    monkeypatch.setenv("LLAMA_SERVER_PATH", str(binary))
    monkeypatch.setenv("LOCAL_MOE_GGUF_PATH", str(model))

    profiles = load_profiles(Settings(_env_file=None))
    profile = profiles["qwen35_35b_a3b_think_32k"]
    assert profile.enable_thinking is True
    assert profile.no_mmap is True
    assert profile.ctx_size == 32768
    assert profile.kv_cache == "q8_0/q8_0"
    assert profile.max_output_tokens == 8192
    assert profile.thinking_budget_tokens == 4096
    assert profile.fallback_profile_id == "qwen35_9b_q8_86k"
    assert profile.min_free_ram_mb == 11500
    assert profile.min_free_vram_mb == 6500
    # Existing 16K non-thinking profile stays untouched.
    assert profiles["qwen35_35b_a3b_iq4xs"].enable_thinking is False
    assert profiles["qwen35_35b_a3b_iq4xs"].ctx_size == 16384

    probe = Mock(
        return_value=CommandResult([], "", 0, "--load-mode MODE\n--n-cpu-moe N", "", 0)
    )
    monkeypatch.setattr(CommandRunner, "run", probe)
    command = LlamaServerManager(tmp_path).build_command(profile)
    assert "--n-cpu-moe" in command
    assert command[command.index("--n-cpu-moe") + 1] == "34"
    assert "--load-mode" in command
    assert command[command.index("--load-mode") + 1] == "none"
    assert "--reasoning" in command and command[command.index("--reasoning") + 1] == "on"
    assert command[command.index("--reasoning-format") + 1] == "deepseek"
    assert command[command.index("--reasoning-budget") + 1] == "4096"


async def test_openai_compat_separates_reasoning_content_from_text(monkeypatch):
    sse = "\n".join(
        [
            'data: {"choices":[{"delta":{"reasoning_content":"step 1 "}}]}',
            'data: {"choices":[{"delta":{"reasoning_content":"step 2"}}]}',
            'data: {"choices":[{"delta":{"content":"Final "}}]}',
            'data: {"choices":[{"delta":{"content":"answer"},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ]
    )
    bodies: list[dict] = []

    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text=sse)

    factory = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: factory(transport=httpx.MockTransport(handle), **kw),
    )

    profile = ModelProfile(
        id="think32k",
        label="Think 32K",
        kind="llama",
        is_local=True,
        enable_thinking=True,
        max_output_tokens=8192,
        thinking_budget_tokens=4096,
    )
    provider = ProviderRouter({"think32k": profile}, llama_manager=None).provider_for(
        profile
    )
    deltas = [
        d
        async for d in provider.stream_chat(
            ChatRequest(messages=[ChatMessage(role="user", content="Hi")])
        )
    ]
    reasoning = "".join(
        d.reasoning_text for d in deltas if d.type is DeltaType.REASONING
    )
    text = "".join(d.text for d in deltas if d.type is DeltaType.TEXT)
    assert reasoning == "step 1 step 2"
    assert text == "Final answer"
    assert "step 1" not in text
    assert bodies[0]["max_tokens"] == 8192
    assert bodies[0]["thinking_budget_tokens"] == 4096
    assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": True}


async def test_thinking_budget_suppressed_for_cloud_or_disabled_thinking(monkeypatch):
    bodies: list[dict] = []

    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]\n\n")

    factory = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: factory(transport=httpx.MockTransport(handle), **kw),
    )

    # Local with explicit enable_thinking=False must NOT send thinking_budget_tokens.
    local = ModelProfile(
        id="local",
        label="Local",
        kind="llama",
        is_local=True,
        enable_thinking=True,
        max_output_tokens=8192,
        thinking_budget_tokens=4096,
    )
    local_provider = ProviderRouter({"local": local}, llama_manager=None).provider_for(
        local
    )
    _ = [
        d
        async for d in local_provider.stream_chat(
            ChatRequest(max_tokens=2048, enable_thinking=False)
        )
    ]
    assert bodies[0]["max_tokens"] == 2048
    assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "thinking_budget_tokens" not in bodies[0]

    # Cloud profile must NOT send llama.cpp thinking_budget_tokens.
    cloud = ModelProfile(
        id="cloud",
        label="Cloud",
        kind="openai_compat",
        is_local=False,
        base_url="https://example.invalid/v1",
        api_key="test",
        enable_thinking=True,
        thinking_budget_tokens=4096,
    )
    cloud_provider = ProviderRouter({"cloud": cloud}, llama_manager=None).provider_for(
        cloud
    )
    _ = [d async for d in cloud_provider.stream_chat(ChatRequest())]
    assert "thinking_budget_tokens" not in bodies[1]


async def test_orchestrator_emits_reasoning_delta_separately_and_honors_profile_limits(
    tmp_path,
):
    repo = Repository(str(tmp_path / "db.sqlite"))
    await init_db(repo.db_path)
    bus = EventBus()
    profile = ModelProfile(
        id="think32k",
        label="Think 32K",
        kind="llama",
        is_local=True,
        ctx_size=32768,
        enable_thinking=True,
        max_output_tokens=8192,
        thinking_budget_tokens=4096,
    )
    captured: list[ChatRequest] = []

    class FakeProvider:
        name = "fake"

        async def stream_chat(self, request: ChatRequest):
            captured.append(request)
            yield ProviderDelta(type=DeltaType.REASONING, reasoning_text="let me think")
            yield ProviderDelta(type=DeltaType.TEXT, text="42")
            yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")

    router = ProviderRouter({"think32k": profile}, llama_manager=None)
    router._providers["think32k"] = FakeProvider()
    gateway = ModelGateway({"think32k": profile}, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repo,
        event_bus=bus,
        default_profile_id="think32k",
    )
    session = await repo.create_session(title="Think test", profile_id="think32k")
    queue = bus.subscribe(session["id"])
    state = await orchestrator.start_run(session["id"], "What is 6 * 7?")
    final = await orchestrator.run(state)

    assert captured[0].max_tokens == 8192
    assert captured[0].thinking_budget_tokens == 4096
    assert final.messages[-1].content == "42"
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    reasoning_events = [e for e in events if e.type is EventType.REASONING_DELTA]
    token_events = [e for e in events if e.type is EventType.TOKEN_DELTA]
    assert [e.payload["text"] for e in reasoning_events] == ["let me think"]
    assert [e.payload["text"] for e in token_events] == ["42"]


async def test_cookbook_json_keeps_thinking_disabled_and_schema_strict(tmp_path):
    repo = Repository(str(tmp_path / "db.sqlite"))
    await init_db(repo.db_path)
    captured: list[ChatRequest] = []

    class CapturingProvider:
        name = "cap"

        async def stream_chat(self, request: ChatRequest):
            captured.append(request)
            yield ProviderDelta(type=DeltaType.TEXT, text='{"ok": true}')

    profiles = {
        "think32k": ModelProfile(
            id="think32k",
            label="Think 32K",
            kind="llama",
            is_local=True,
            enable_thinking=True,
            max_output_tokens=8192,
            thinking_budget_tokens=4096,
        ),
        DEFAULT_REVIEWER: ModelProfile(
            id=DEFAULT_REVIEWER, label="Rev", kind="openai_compat", is_local=False
        ),
    }
    router = ProviderRouter(profiles, llama_manager=None)
    router._providers["think32k"] = CapturingProvider()
    gateway = ModelGateway(profiles, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repo,
        default_profile_id="think32k",
    )
    harness = CookbookHarness(
        orchestrator=orchestrator,
        repository=repo,
        scheduler=AsyncMock(),
        artifact_dir=tmp_path / "artifacts",
    )
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    from backend.providers.resource_scheduler import Priority

    result = await harness._json("think32k", "Return JSON", Priority.P1_INTERACTIVE, schema)
    assert result == '{"ok": true}'
    assert captured[0].enable_thinking is False
    assert captured[0].response_schema == schema
    assert captured[0].max_tokens == 2048


async def test_ram_guard_falls_back_from_think_32k_to_qwen35_9b_q8_86k():
    primary = ModelProfile(
        id="qwen35_35b_a3b_think_32k",
        label="Think 32K",
        kind="llama",
        is_local=True,
        min_free_ram_mb=11500,
        min_free_vram_mb=6500,
        fallback_profile_id="qwen35_9b_q8_86k",
    )
    fallback = ModelProfile(
        id="qwen35_9b_q8_86k", label="9B 86K", kind="llama", is_local=True
    )
    profiles = {primary.id: primary, fallback.id: fallback}
    router = ProviderRouter(profiles, llama_manager=None)

    class Fake:
        def __init__(self, name):
            self.name = name

        async def stream_chat(self, request):
            yield ProviderDelta(type=DeltaType.TEXT, text=self.name)

    router._providers = {k: Fake(k) for k in profiles}
    scheduler = ResourceScheduler(
        free_ram_probe=lambda: 8500, free_vram_probe=lambda: 7800
    )
    gateway = ModelGateway(profiles, router, resource_scheduler=scheduler)
    chunks = [
        d.text async for d in gateway.stream_chat(primary.id, ChatRequest(), priority=1)
    ]
    assert chunks == ["qwen35_9b_q8_86k"]
    assert gateway.breaker_for(primary.id).failures == 0
    # Without fallback, fails closed with ResourceDeferred.
    primary.fallback_profile_id = ""
    with pytest.raises(ResourceDeferred):
        _ = [
            d async for d in gateway.stream_chat(primary.id, ChatRequest(), priority=1)
        ]
