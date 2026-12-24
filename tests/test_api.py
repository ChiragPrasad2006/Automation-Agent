"""API surface tests: health, models, sessions, runs, websocket events."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

import pytest
from fastapi.testclient import TestClient

from backend.config import get_profiles, get_settings
from backend.core.state import ToolCall
from backend.main import create_app
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import ModelGateway


class EchoProvider(ModelProvider):
    """Answers with a tool call first, then plain text."""

    name = "echo"

    def __init__(self) -> None:
        self.calls = 0

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.calls += 1
        if self.calls == 1:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(
                    id="c1", name="system.get_time", arguments={}
                ),
            )
        else:
            yield ProviderDelta(type=DeltaType.TEXT, text="done")
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "api.db"))
    # get_settings()/get_profiles() are cached; drop them so the env above applies.
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    provider = EchoProvider()

    with TestClient(app) as test_client:
        gateway: ModelGateway = test_client.app.state.gateway
        for profile_id in gateway.profiles:
            gateway.router._providers[profile_id] = provider
        test_client.app.state.test_provider = provider
        yield test_client
    get_settings.cache_clear()
    get_profiles.cache_clear()


def test_health_endpoint_reports_ok(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["host"] == "127.0.0.1"


def test_vram_telemetry_endpoint_returns_a_snapshot(client: TestClient) -> None:
    response = client.get("/api/telemetry/vram")
    assert response.status_code == 200
    body = response.json()
    assert "used_mb" in body
    assert "gpus" in body


def test_models_endpoint_lists_configured_profiles(client: TestClient) -> None:
    response = client.get("/api/models")
    assert response.status_code == 200
    body = response.json()
    ids = [profile["id"] for profile in body["profiles"]]
    assert "qwen35_9b_q8_64k" in ids
    assert "gemini_cloud" in ids
    assert "deepseek_v41_flash_dsh" in ids


def test_switching_to_an_unknown_profile_returns_404(client: TestClient) -> None:
    response = client.post("/api/models/switch", json={"profile_id": "does-not-exist"})
    assert response.status_code == 404


def test_updating_agent_profile_rejects_unknown_model_profile(client: TestClient) -> None:
    bad = client.patch(
        "/api/agents/profiles",
        json={"id": "researcher", "profile_id": "does-not-exist"},
    )
    assert bad.status_code == 400
    assert "does-not-exist" in bad.json()["detail"]

    ok = client.patch(
        "/api/agents/profiles",
        json={"id": "researcher", "profile_id": "nvidia_minimax_m31_flash"},
    )
    assert ok.status_code == 200
    assert ok.json()["profile_id"] == "nvidia_minimax_m31_flash"


def test_session_crud_round_trip(client: TestClient) -> None:
    created = client.post("/api/sessions", json={"title": "First chat"})
    assert created.status_code == 200
    session_id = created.json()["id"]

    listed = client.get("/api/sessions").json()
    assert any(item["id"] == session_id for item in listed["sessions"])

    renamed = client.patch(f"/api/sessions/{session_id}", json={"title": "Renamed"})
    assert renamed.json()["title"] == "Renamed"

    deleted = client.delete(f"/api/sessions/{session_id}")
    assert deleted.status_code == 200
    assert client.get(f"/api/sessions/{session_id}").status_code == 404


def test_starting_a_run_for_a_missing_session_returns_404(client: TestClient) -> None:
    response = client.post(
        "/api/runs", json={"session_id": "nope", "message": "hello"}
    )
    assert response.status_code == 404


def test_run_executes_the_tool_and_completes(client: TestClient) -> None:
    session_id = client.post("/api/sessions", json={"title": "t"}).json()["id"]
    response = client.post(
        "/api/runs", json={"session_id": session_id, "message": "what time is it?"}
    )
    assert response.status_code == 200
    run_id = response.json()["run_id"]

    for _ in range(50):
        state = client.get(f"/api/runs/{run_id}").json()["state"]
        if state and state["status"] in {"COMPLETED", "FAILED", "WAITING_APPROVAL"}:
            break
        import time

        time.sleep(0.05)

    assert state["status"] == "COMPLETED"
    messages = client.get(f"/api/sessions/{session_id}/messages").json()["messages"]
    assert any(message["role"] == "tool" for message in messages)


def test_approving_an_unknown_run_returns_404(client: TestClient) -> None:
    response = client.post("/api/runs/does-not-exist/approve")
    assert response.status_code == 404


def test_websocket_streams_structured_events(client: TestClient) -> None:
    session_id = client.post("/api/sessions", json={"title": "ws"}).json()["id"]
    with client.websocket_connect(f"/ws/sessions/{session_id}") as websocket:
        first = websocket.receive_json()
        assert first["type"] == "ws.connected"

        client.post("/api/runs", json={"session_id": session_id, "message": "hello"})

        received: list[dict[str, Any]] = []
        for _ in range(40):
            try:
                message = websocket.receive_json()
            except Exception:  # noqa: BLE001
                break
            if message.get("type") == "ws.ping":
                continue
            received.append(message)
            if message.get("type") == "run.completed":
                break

    assert received, "no events received over the websocket"
    for event in received:
        assert set(event.keys()) >= {"type", "run_id", "timestamp", "payload"}
    assert any(event["type"] == "run.started" for event in received)
    assert any(event["type"] == "run.completed" for event in received)


def test_run_state_endpoint_returns_serialized_state(client: TestClient) -> None:
    session_id = client.post("/api/sessions", json={"title": "state"}).json()["id"]
    client.post("/api/runs", json={"session_id": session_id, "message": "hello"})
    import time

    state = None
    for _ in range(50):
        response = client.get(f"/api/sessions/{session_id}/state")
        if response.status_code == 200:
            state = response.json()
            break
        time.sleep(0.05)
    assert state is not None
    assert state["session_id"] == session_id
    json.dumps(state)


def test_create_app_with_custom_settings_loads_custom_profiles(tmp_path, monkeypatch) -> None:
    from backend.config import Settings

    # Isolate the developer's real local-model paths.  ``Settings`` reads the
    # repo ``.env`` file and ``load_profiles`` reads the process environment,
    # so a developer who has a real llama-server / GGUF path configured would
    # otherwise see this custom profile reported as ``configured`` and the
    # test would fail for a reason that has nothing to do with the code.
    monkeypatch.delenv("LLAMA_SERVER_PATH", raising=False)
    monkeypatch.delenv("LOCAL_GGUF_PATH", raising=False)

    custom_yaml = tmp_path / "custom_models.yaml"
    custom_yaml.write_text(
        """
default_profile: custom_local
profiles:
  - id: custom_local
    label: Custom Local
    kind: llama
    is_local: true
""".strip(),
        encoding="utf-8",
    )
    app = create_app(
        Settings(
            AGENT_DB_PATH=tmp_path / "custom.db",
            AGENT_MODELS_CONFIG=custom_yaml,
            AGENT_DEFAULT_PROFILE="custom_local",
            # Explicit empty values beat the .env file (init kwargs have the
            # highest priority in pydantic-settings).
            LLAMA_SERVER_PATH="",
            LOCAL_GGUF_PATH="",
        )
    )
    with TestClient(app) as test_client:
        body = test_client.get("/api/models").json()
        assert [p["id"] for p in body["profiles"]] == ["custom_local"]
        assert body["profiles"][0]["configured"] is False


def test_llama_profile_with_missing_binary_reports_unconfigured(tmp_path, monkeypatch) -> None:
    from backend.config import Settings

    custom_yaml = tmp_path / "custom_models.yaml"
    custom_yaml.write_text(
        """
default_profile: custom_local
profiles:
  - id: custom_local
    label: Custom Local
    kind: llama
    is_local: true
""".strip(),
        encoding="utf-8",
    )
    app = create_app(
        Settings(
            AGENT_DB_PATH=tmp_path / "missing_bin.db",
            AGENT_MODELS_CONFIG=custom_yaml,
            AGENT_DEFAULT_PROFILE="custom_local",
            LLAMA_SERVER_PATH=str(tmp_path / "does-not-exist-llama-server.exe"),
            LOCAL_GGUF_PATH=str(tmp_path / "does-not-exist.gguf"),
        )
    )
    with TestClient(app) as test_client:
        body = test_client.get("/api/models").json()
        assert body["profiles"][0]["configured"] is False
