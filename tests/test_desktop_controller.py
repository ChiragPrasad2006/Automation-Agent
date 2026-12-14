"""Phase 5 tests for the isolated desktop_controller service and supervisor."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.desktop.manager import DesktopControllerManager
from desktop_controller.driver import DryRunDesktopDriver
from desktop_controller.kill_switch import KillSwitch
from desktop_controller.server import create_controller_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        completed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in (completed.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@pytest.fixture
def controller_client(tmp_path: Path) -> TestClient:
    app = create_controller_app(
        driver=DryRunDesktopDriver(),
        kill_switch=KillSwitch(),
        ipc_token="secret-ipc-token",
        artifact_dir=tmp_path / "artifacts",
        dry_run=True,
        enable_hotkey=False,
    )
    with TestClient(app) as client:
        yield client


def test_bearer_token_auth_enforcement(tmp_path: Path) -> None:
    app = create_controller_app(
        driver=DryRunDesktopDriver(),
        kill_switch=KillSwitch(),
        ipc_token="expected-token",
        artifact_dir=tmp_path / "artifacts",
        dry_run=True,
        enable_hotkey=False,
    )
    with TestClient(app) as client:
        # /health is intentionally unauthenticated for supervisor polling.
        assert client.get("/health").status_code == 200
        # Protected endpoints reject missing or wrong bearer tokens.
        assert client.get("/windows").status_code == 401
        assert (
            client.get(
                "/windows",
                headers={"Authorization": "Bearer wrong-token"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/windows",
                headers={"Authorization": "Bearer expected-token"},
            ).status_code
            == 200
        )


def test_empty_ipc_token_fails_closed(tmp_path: Path) -> None:
    app = create_controller_app(
        driver=DryRunDesktopDriver(),
        kill_switch=KillSwitch(),
        ipc_token="",
        artifact_dir=tmp_path / "artifacts",
        dry_run=True,
        enable_hotkey=False,
    )
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/status").status_code == 401
        assert (
            client.get("/status", headers={"Authorization": "Bearer "}).status_code
            == 401
        )


def test_dry_run_endpoints_and_post_action_verification(
    controller_client: TestClient,
) -> None:
    headers = {"Authorization": "Bearer secret-ipc-token"}

    windows = controller_client.get("/windows", headers=headers).json()
    assert windows["count"] == 2

    active = controller_client.get("/windows/active", headers=headers).json()
    assert active["window"]["title"] == "Notepad - Untitled"

    tree = controller_client.get(
        "/ui-tree", params={"window_title": "Notepad"}, headers=headers
    ).json()
    assert tree["count"] >= 3
    assert any(el["name"] == "Save" for el in tree["elements"])

    shot = controller_client.post(
        "/screenshot", json={"window_only": True}, headers=headers
    )
    assert shot.status_code == 200
    shot_body = shot.json()
    assert Path(shot_body["path"]).exists()
    assert shot_body["width"] > 0 and shot_body["height"] > 0
    assert "base64" not in shot_body

    focused = controller_client.post(
        "/windows/focus",
        json={"title_contains": "Calculator", "settle_ms": 0},
        headers=headers,
    ).json()
    assert focused["ok"] is True
    assert focused["action"] == "focus_window"
    assert focused["active_window"]["title"] == "Calculator"
    assert isinstance(focused["ui_summary"], list)

    clicked = controller_client.post(
        "/action/click-element",
        json={"name": "Equals", "window_title": "Calculator", "settle_ms": 0},
        headers=headers,
    ).json()
    assert clicked["ok"] is True
    assert clicked["action"] == "click_element"
    assert clicked["detail"]["clicked"]["automation_id"] == "equalButton"

    typed = controller_client.post(
        "/action/type-text",
        json={"text": "hello", "press_enter": True, "settle_ms": 0},
        headers=headers,
    ).json()
    assert typed["ok"] is True
    assert typed["detail"]["typed_length"] == 5

    keys = controller_client.post(
        "/action/press-keys",
        json={"keys": ["CTRL", "S"], "settle_ms": 0},
        headers=headers,
    ).json()
    assert keys["ok"] is True
    assert keys["detail"]["keys"] == ["ctrl", "s"]

    mouse = controller_client.post(
        "/action/mouse",
        json={"operation": "click", "x": 120, "y": 240, "settle_ms": 0},
        headers=headers,
    ).json()
    assert mouse["ok"] is True
    assert mouse["action"] == "mouse.click"

    waited = controller_client.post(
        "/wait-for-state",
        json={"window_title": "Calculator", "element_name": "Equals", "timeout_sec": 1.0},
        headers=headers,
    ).json()
    assert waited["ok"] is True
    assert waited["matched"] is True


def test_kill_switch_blocks_mutations_until_reset(
    controller_client: TestClient,
) -> None:
    headers = {"Authorization": "Bearer secret-ipc-token"}

    stopped = controller_client.post("/emergency-stop", headers=headers).json()
    assert stopped["killed"] is True

    # Read endpoints remain accessible for diagnostics, while mutations return 423.
    assert controller_client.get("/windows", headers=headers).status_code == 200

    for path, body in (
        ("/windows/focus", {"title_contains": "Notepad", "settle_ms": 0}),
        ("/action/click-element", {"name": "Save", "settle_ms": 0}),
        ("/action/type-text", {"text": "blocked", "settle_ms": 0}),
        ("/action/press-keys", {"keys": ["ESC"], "settle_ms": 0}),
        ("/action/mouse", {"operation": "move", "x": 10, "y": 10, "settle_ms": 0}),
    ):
        resp = controller_client.post(path, json=body, headers=headers)
        assert resp.status_code == 423, f"{path} returned {resp.status_code}"
        assert "EmergencyStopped" in resp.json()["detail"]

    reset = controller_client.post("/reset-kill-switch", headers=headers).json()
    assert reset["killed"] is False

    resumed = controller_client.post(
        "/action/type-text",
        json={"text": "allowed", "settle_ms": 0},
        headers=headers,
    )
    assert resumed.status_code == 200


async def test_manager_real_subprocess_lifecycle_and_scrubbed_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DESKTOP_DRY_RUN", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-parent-key")
    port = _free_port()

    manager = DesktopControllerManager(
        port=port,
        dry_run=True,
        log_dir=tmp_path / "logs",
        artifact_dir=tmp_path / "artifacts",
        health_timeout=15.0,
    )
    env = manager._build_child_env("token", port)
    assert "GEMINI_API_KEY" not in env
    assert env["DESKTOP_IPC_TOKEN"] == "token"

    status = await manager.start()
    pid = status.pid or 0
    try:
        assert status.running is True
        assert status.status == "running"
        assert status.dry_run is True
        assert pid > 0
        assert manager.client is not None
        windows = await manager.client.list_windows()
        assert windows["count"] >= 1
    finally:
        stopped = await manager.stop()

    assert stopped.running is False
    assert stopped.status == "stopped"
    assert not _pid_exists(pid)
