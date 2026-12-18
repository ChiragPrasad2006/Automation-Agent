"""Phase 8 — Multi-provider config, privacy routing, and benchmark tok/s telemetry."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import AsyncIterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import benchmark_models as bench  # noqa: E402
from backend.config import Settings, load_profiles  # noqa: E402
from backend.core.state import ChatMessage, ToolCall  # noqa: E402
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta  # noqa: E402
from backend.providers.gateway import ModelGateway, ProviderRouter  # noqa: E402
from backend.security.secrets import InMemoryBackend, WindowsSecretStore  # noqa: E402


def test_models_yaml_has_q8_only_and_phase8_providers() -> None:
    settings = Settings(AGENT_MODELS_CONFIG=REPO_ROOT / "config" / "models.yaml")
    profiles = load_profiles(settings)

    # Local llama.cpp profiles: only q8_0/q8_0 remain, hybrid q8_0/q4_0 removed.
    assert {"qwen35_9b_q8_64k", "qwen35_9b_q8_86k", "qwen35_9b_q8_96k"} <= set(profiles)
    assert "qwen35_9b_hybrid_86k" not in profiles
    assert "qwen35_9b_hybrid_96k" not in profiles
    for pid in ("qwen35_9b_q8_64k", "qwen35_9b_q8_86k", "qwen35_9b_q8_96k"):
        assert profiles[pid].kv_cache == "q8_0/q8_0"

    # Phase 8 OpenAI-compatible + Gemini profiles.
    assert "ollama_local" in profiles
    assert profiles["ollama_local"].is_local is True
    assert profiles["ollama_local"].openai_base_url == "http://127.0.0.1:11434/v1"

    assert "ofm_big_pickle" in profiles
    assert "ofm_deepseek_v41_flash" in profiles
    assert "ofm_tencent_hy4_flash" in profiles
    assert "deepseek_v41_flash_dsh" in profiles
    assert "nvidia_minimax_m31_flash" in profiles
    assert "gemini_cloud" in profiles

    for cloud_id in (
        "ofm_big_pickle",
        "ofm_deepseek_v41_flash",
        "ofm_tencent_hy4_flash",
        "nvidia_minimax_m31_flash",
        "deepseek_v41_flash_dsh",
        "gemini_cloud",
    ):
        assert profiles[cloud_id].is_local is False


def test_dpapi_vault_takes_precedence_over_env_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "nvapi-from-env")
    monkeypatch.setenv("OFM_API_KEY", "ofm-from-env")
    settings = Settings(AGENT_MODELS_CONFIG=REPO_ROOT / "config" / "models.yaml")
    profiles = load_profiles(settings)

    vault = WindowsSecretStore(tmp_path / "vault.json", backend=InMemoryBackend())
    vault.set("NVIDIA_NIM_API_KEY", "nvapi-from-vault")
    router = ProviderRouter(profiles, llama_manager=None, secret_store=vault)  # type: ignore[arg-type]

    assert router.resolve_api_key(profiles["nvidia_minimax_m31_flash"]) == "nvapi-from-vault"
    assert router.resolve_api_key(profiles["ofm_deepseek_v41_flash"]) == "ofm-from-env"


class _CaptureProvider(ModelProvider):
    name = "capture"

    def __init__(self) -> None:
        self.received: list[ChatRequest] = []

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.received.append(request)
        yield ProviderDelta(type=DeltaType.TEXT, text="ok")
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


async def test_cloud_providers_redact_secrets_while_ollama_stays_local(tmp_path: Path) -> None:
    settings = Settings(AGENT_MODELS_CONFIG=REPO_ROOT / "config" / "models.yaml")
    profiles = load_profiles(settings)
    vault = WindowsSecretStore(tmp_path / "vault.json", backend=InMemoryBackend())
    router = ProviderRouter(profiles, llama_manager=None, secret_store=vault)  # type: ignore[arg-type]
    gateway = ModelGateway(profiles, router)

    secret_msg = ChatRequest(
        messages=[ChatMessage(role="user", content="key is sk-abcdefghijklmnopqrstuvwxyz012345")]
    )

    for cloud_id in (
        "ofm_deepseek_v41_flash",
        "ofm_tencent_hy4_flash",
        "nvidia_minimax_m31_flash",
        "gemini_cloud",
    ):
        cap = _CaptureProvider()
        router._providers[cloud_id] = cap
        _ = [d async for d in gateway.stream_chat(cloud_id, secret_msg)]
        assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in cap.received[0].messages[0].content

    local_cap = _CaptureProvider()
    router._providers["ollama_local"] = local_cap
    _ = [d async for d in gateway.stream_chat("ollama_local", secret_msg)]
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" in local_cap.received[0].messages[0].content


class _UsageTelemetryProvider(ModelProvider):
    name = "usage_test"
    is_local = False

    def __init__(self) -> None:
        self.turns = 0

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.turns += 1
        await asyncio.sleep(0.03)
        if self.turns == 1:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(id="t1", name="system.get_time", arguments={}),
            )
            yield ProviderDelta(
                type=DeltaType.DONE,
                finish_reason="tool_calls",
                prompt_tokens=120,
                completion_tokens=40,
            )
        else:
            yield ProviderDelta(type=DeltaType.TEXT, text="done")
            yield ProviderDelta(
                type=DeltaType.DONE,
                finish_reason="stop",
                prompt_tokens=180,
                completion_tokens=160,
            )


async def test_benchmark_computes_real_tok_per_sec_from_provider_usage(
    tmp_path: Path,
) -> None:
    task = bench.Task(
        id="usage_probe",
        prompt="what time is it?",
        verify=[{"type": "answer_contains", "text": "done"}],
    )
    result = await bench.run_task(
        "nvidia_minimax_m31_flash",
        task,
        tmp_path,
        _UsageTelemetryProvider(),
    )
    assert result["passed"] is True
    assert result["completion_tokens"] == 200
    assert result["prompt_tokens"] == 300
    assert result["gen_ms"] > 0
    expected = round(200 / (result["gen_ms"] / 1000), 2)
    assert result["tokens_per_sec"] == pytest.approx(expected, rel=1e-2)


def test_local_gguf_and_ollama_labels_reflect_configured_model_and_kv_quant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LOCAL_GGUF_PATH", raising=False)
    monkeypatch.delenv("LLAMA_SERVER_PATH", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)

    empty_settings = Settings(
        AGENT_MODELS_CONFIG=REPO_ROOT / "config" / "models.yaml",
        LOCAL_GGUF_PATH="",
        LLAMA_SERVER_PATH="",
        OLLAMA_MODEL="qwen3.5:9b",
    )
    empty_profiles = load_profiles(empty_settings)
    assert empty_profiles["qwen35_9b_q8_64k"].label == "Local GGUF · KV Q8/Q8 · 64K"
    assert empty_profiles["qwen35_9b_q8_64k"].model == ""
    assert empty_profiles["qwen35_9b_q8_64k"].is_configured() is False
    assert empty_profiles["ollama_local"].label == "Ollama Local (qwen3.5:9b)"

    gguf_file = tmp_path / "Qwen3.5-9B-Q4_K_M.gguf"
    server_file = tmp_path / "llama-server.exe"
    gguf_file.write_bytes(b"GGUF")
    server_file.write_bytes(b"MZ")

    configured_settings = Settings(
        AGENT_MODELS_CONFIG=REPO_ROOT / "config" / "models.yaml",
        LOCAL_GGUF_PATH=str(gguf_file),
        LLAMA_SERVER_PATH=str(server_file),
        OLLAMA_MODEL="qwen3:8b",
    )
    configured_profiles = load_profiles(configured_settings)
    for pid, ctx_tag in (
        ("qwen35_9b_q8_64k", "64K"),
        ("qwen35_9b_q8_86k", "86K"),
        ("qwen35_9b_q8_96k", "96K"),
    ):
        prof = configured_profiles[pid]
        assert prof.model == "Qwen3.5-9B-Q4_K_M"
        assert prof.label == f"Qwen3.5-9B-Q4_K_M · KV Q8/Q8 · {ctx_tag}"
        assert prof.kv_cache == "q8_0/q8_0"
        assert prof.is_configured() is True
    assert configured_profiles["ollama_local"].label == "Ollama Local (qwen3:8b)"

