"""End-to-end smoke test against a live backend.

Starts the app in-process, injects a scripted provider and drives a full run:
tool call -> tool execution -> approval pause -> approve -> completion,
asserting the WebSocket event stream carries every expected event.

Run with:  D:\\MLops\\.venv\\Scripts\\python.exe scripts\\verify_e2e_flow.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, AsyncIterator

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

os.environ["AGENT_DB_PATH"] = str(Path(tempfile.gettempdir()) / "local_agent_e2e.db")

from fastapi.testclient import TestClient  # noqa: E402

from backend.config import get_profiles, get_settings  # noqa: E402
from backend.core.state import ToolCall  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta  # noqa: E402


class ScriptedProvider(ModelProvider):
    """Turn 1: call the clock tool. Turn 2: call the approval-gated echo."""

    name = "scripted"

    def __init__(self) -> None:
        self.calls = 0

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.calls += 1
        if self.calls == 1:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(id="c1", name="system.get_time", arguments={}),
            )
        elif self.calls == 2:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(
                    id="c2", name="system.echo_with_approval", arguments={"message": "ping"}
                ),
            )
        else:
            yield ProviderDelta(type=DeltaType.TEXT, text="All done.")
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


def main() -> int:
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    provider = ScriptedProvider()

    with TestClient(app) as client:
        gateway = client.app.state.gateway
        for profile_id in gateway.profiles:
            gateway.router._providers[profile_id] = provider

        session_id = client.post("/api/sessions", json={"title": "e2e"}).json()["id"]
        print(f"session: {session_id}")

        with client.websocket_connect(f"/ws/sessions/{session_id}") as websocket:
            hello = websocket.receive_json()
            assert hello["type"] == "ws.connected", hello

            run = client.post(
                "/api/runs", json={"session_id": session_id, "message": "run the tools"}
            ).json()
            run_id = run["run_id"]
            print(f"run: {run_id}")

            events: list[dict[str, Any]] = []
            while True:
                message = websocket.receive_json()
                if message.get("type") == "ws.ping":
                    continue
                events.append(message)
                if message["type"] == "approval.required":
                    break

            types = [event["type"] for event in events]
            print("events:", types)
            for required in ("run.started", "step.started", "tool.proposed", "tool.executed"):
                assert required in types, f"missing {required}: {types}"
            for event in events:
                assert set(event) >= {"type", "run_id", "timestamp", "payload"}, event

            state = client.get(f"/api/runs/{run_id}").json()["state"]
            assert state["status"] == "WAITING_APPROVAL", state["status"]
            print("status after pause:", state["status"])

            approved = client.post(f"/api/runs/{run_id}/approve")
            assert approved.status_code == 200, approved.text
            print("approve ->", approved.json())

            while True:
                message = websocket.receive_json()
                if message.get("type") == "ws.ping":
                    continue
                events.append(message)
                if message["type"] in {"run.completed", "run.failed"}:
                    break

            types = [event["type"] for event in events]
            print("all events:", types)
            assert "run.resumed" in types
            assert "run.completed" in types, types

            messages = client.get(f"/api/sessions/{session_id}/messages").json()["messages"]
            roles = [message["role"] for message in messages]
            print("message roles:", roles)
            assert roles.count("tool") == 2, roles

            tool_messages = [m for m in messages if m["role"] == "tool"]
            echo_payload = json.loads(tool_messages[1]["content"])
            assert echo_payload == {"approved_echo": "ping"}, echo_payload

            print("\nPASS: full run flow verified (tool -> approval pause -> approve -> completion)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
