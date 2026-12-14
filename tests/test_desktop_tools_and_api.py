"""Phase 5 tests for /api/desktop routes, desktop.* tools, policy and orchestrator."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from backend.config import ModelProfile, ProfileKind, Settings, get_profiles, get_settings
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.core.state import RunStatus, ToolCall
from backend.desktop.manager import DesktopControllerManager
from backend.main import create_app
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.security.policy import (
    TIER_EXECUTE,
    TIER_READ,
    PermissionManager,
    PermissionPolicy,
)
from backend.tools.builtin_phase1 import register_builtin_tools
from backend.tools.desktop_tools import DESKTOP_TOOL_NAMES, register_desktop_tools
from backend.tools.discovery import register_discovery_tools
from backend.tools.packs import PACK_DESKTOP, classify_prompt, get_pack
from backend.tools.registry import ToolRegistry


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def desktop_api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DESKTOP_DRY_RUN", "1")
    get_settings.cache_clear()
    get_profiles.cache_clear()
    settings = Settings(
        AGENT_DB_PATH=tmp_path / "desktop_api.db",
        AGENT_DESKTOP_PORT=_free_port(),
        DESKTOP_DRY_RUN=True,
        LLAMA_SERVER_PATH="",
        LOCAL_GGUF_PATH="",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        yield client
    get_settings.cache_clear()
    get_profiles.cache_clear()


def test_desktop_api_lifecycle_and_pack_activation(
    desktop_api_client: TestClient,
) -> None:
    # Disabled/stopped by default at boot.
    initial = desktop_api_client.get("/api/desktop/status")
    assert initial.status_code == 200
    assert initial.json()["status"] == "stopped"
    assert initial.json()["running"] is False
    assert "desktop" not in classify_prompt("click the Save button on the window")

    # Start the isolated dry-run controller.
    started = desktop_api_client.post("/api/desktop/start")
    assert started.status_code == 200
    body = started.json()
    assert body["status"] == "running"
    assert body["running"] is True
    assert body["dry_run"] is True
    assert body["pid"] > 0

    packs = desktop_api_client.get("/api/tools/packs").json()
    pack_names = [p["name"] for p in packs["packs"]]
    assert "desktop" in pack_names
    assert "desktop" in classify_prompt("click the Save button on the window")

    # Emergency stop trips the kill switch.
    estop = desktop_api_client.post("/api/desktop/emergency-stop")
    assert estop.status_code == 200
    assert estop.json()["status"] == "killed"
    assert estop.json()["killed"] is True

    # Reset clears it back to running.
    reset = desktop_api_client.post("/api/desktop/reset-kill-switch")
    assert reset.status_code == 200
    assert reset.json()["status"] == "running"
    assert reset.json()["killed"] is False

    # Stop terminates cleanly and marks pack unavailable.
    stopped = desktop_api_client.post("/api/desktop/stop")
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"
    assert stopped.json()["running"] is False
    assert "desktop" not in classify_prompt("click the Save button on the window")


def test_desktop_tools_pack_and_policy_tiers() -> None:
    registry = ToolRegistry()
    register_desktop_tools(registry, manager=None, publish_pack=True)

    pack = get_pack(PACK_DESKTOP)
    assert pack is not None
    assert set(DESKTOP_TOOL_NAMES).issubset(set(pack.tools))
    for name in DESKTOP_TOOL_NAMES:
        spec = registry.require(name)
        assert spec.pack == PACK_DESKTOP

    pm = PermissionManager()
    policy = pm.resolve()
    assert policy.tier_of("desktop.list_windows") == TIER_READ
    assert not policy.requires_approval("desktop.list_windows")
    assert policy.tier_of("desktop.capture_screen") == TIER_READ
    assert not policy.requires_approval("desktop.capture_screen")

    assert policy.tier_of("desktop.click_element") == TIER_EXECUTE
    assert policy.requires_approval("desktop.click_element")
    assert policy.tier_of("desktop.type_text") == TIER_EXECUTE
    assert policy.requires_approval("desktop.type_text")

    # Unknown desktop.* tools must fail-safe to TIER_EXECUTE, never TIER_READ.
    raw_policy = PermissionPolicy()
    assert raw_policy.tier_of("desktop.unknown_future_tool") == TIER_EXECUTE


async def test_desktop_safety_gate_when_stopped_or_killed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DESKTOP_DRY_RUN", "1")
    manager = DesktopControllerManager(
        port=_free_port(),
        dry_run=True,
        log_dir=tmp_path / "logs",
        artifact_dir=tmp_path / "artifacts",
    )
    registry = ToolRegistry()
    register_desktop_tools(registry, manager=manager, publish_pack=True)

    # Stopped controller returns a clean structured error without raising.
    res_stopped = await registry.execute("desktop.list_windows", {})
    assert "error" in res_stopped
    assert res_stopped["desktop_status"]["status"] == "stopped"

    await manager.start()
    try:
        await manager.emergency_stop()
        res_killed = await registry.execute(
            "desktop.click_element", {"name": "Save"}
        )
        assert "error" in res_killed
        assert "kill-switch" in res_killed["error"].lower()
    finally:
        await manager.stop()


async def test_orchestrator_pauses_and_resumes_desktop_click_element(
    repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DESKTOP_DRY_RUN", "1")
    manager = DesktopControllerManager(
        port=_free_port(),
        dry_run=True,
        log_dir=tmp_path / "logs",
        artifact_dir=tmp_path / "artifacts",
    )

    class ScriptedDesktopProvider(ModelProvider):
        name = "scripted"

        def __init__(self) -> None:
            self.turns = 0

        async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
            self.turns += 1
            if self.turns == 1:
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id="call_desktop_1",
                        name="desktop.click_element",
                        arguments={"name": "Save", "window_title": "Notepad"},
                    ),
                )
            else:
                yield ProviderDelta(type=DeltaType.TEXT, text="Clicked Save.")
            yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")

    registry = ToolRegistry()
    register_builtin_tools(registry)
    register_discovery_tools(registry)
    register_desktop_tools(registry, manager=manager, publish_pack=False)

    await manager.start()
    try:
        provider = ScriptedDesktopProvider()
        profiles = {
            "local": ModelProfile(
                id="local",
                label="Local (mock)",
                kind=ProfileKind.LLAMA,
                is_local=True,
                host="127.0.0.1",
                port=8081,
                model="mock-model",
            )
        }
        router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
        router._providers["local"] = provider
        gateway = ModelGateway(profiles, router)
        orchestrator = Orchestrator(
            gateway=gateway,
            registry=registry,
            repository=repository,
            event_bus=EventBus(),
            default_profile_id="local",
            permission_manager=PermissionManager(),
        )
        manager.attach_orchestrator(orchestrator)

        session = await repository.create_session("desktop-approval-test")
        state = await orchestrator.start_run(
            session_id=session["id"],
            user_message="click the Save button in Notepad window",
        )
        assert PACK_DESKTOP in state.enabled_packs

        paused = await orchestrator.run(state)
        assert paused.status is RunStatus.WAITING_APPROVAL
        assert paused.pending_approval is not None
        assert paused.pending_approval.tool_call.name == "desktop.click_element"

        reloaded = await repository.load_agent_state(paused.run_id)
        assert reloaded is not None
        assert reloaded.pending_approval is not None
        preview = reloaded.pending_approval.preview
        assert preview is not None
        assert preview["kind"] == "desktop"
        assert preview["action"] == "click_element"
        assert preview["target_window"] == "Notepad"
        assert preview["selector"] == {"name": "Save"}
        json.dumps(reloaded.model_dump(mode="json"))

        resumed = await orchestrator.approve(paused.run_id)
        assert resumed.status is RunStatus.COMPLETED
        tool_msgs = [m for m in resumed.messages if m.role == "tool"]
        payload = json.loads(tool_msgs[-1].content)
        assert payload["ok"] is True
        assert payload["action"] == "click_element"
        assert payload["detail"]["clicked"]["name"] == "Save"
    finally:
        await manager.stop()
