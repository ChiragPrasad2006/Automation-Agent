"""Phase 4 — the MCP server management API surface."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import get_profiles, get_settings
from backend.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
MOCK_SERVER = REPO_ROOT / "tests" / "fixtures" / "mock_mcp_server.py"
PYTHON = sys.executable


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "phase4_api.db"))
    # get_settings()/get_profiles() are cached; drop them so the env above applies.
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
    get_profiles.cache_clear()


def mock_server_payload(**overrides) -> dict:
    """The body of a mock MCP server (a stdio server running the fixture)."""
    payload = {
        "server_id": "mock_test",
        "name": "Mock Test",
        "transport": "stdio",
        "command": PYTHON,
        "args": [str(MOCK_SERVER)],
        "enabled": False,
        "default_tier": 2,
    }
    payload.update(overrides)
    return payload


# ------------------------------------------------------------------- listing
def test_the_servers_endpoint_lists_the_shipped_templates(
    client: TestClient,
) -> None:
    response = client.get("/api/mcp/servers")
    assert response.status_code == 200
    body = response.json()

    ids = [server["server_id"] for server in body["servers"]]
    assert "context7" in ids
    assert "playwright" in ids
    assert "github" in ids
    assert body["count"] == len(body["servers"])


def test_the_shipped_templates_are_disabled_and_never_leak_a_token(
    client: TestClient,
) -> None:
    body = client.get("/api/mcp/servers").json()
    servers = {server["server_id"]: server for server in body["servers"]}

    assert servers["context7"]["enabled"] is False
    assert servers["playwright"]["enabled"] is False
    assert servers["github"]["enabled"] is False
    assert servers["github"]["status"] == "disconnected"
    # The env reference is masked, never the raw name.
    assert servers["github"]["env_refs"] != ["GITHUB_PERSONAL_ACCESS_TOKEN"]
    assert servers["github"]["env_refs"]


def test_a_secret_in_the_arguments_is_never_echoed_back(
    client: TestClient,
) -> None:
    payload = mock_server_payload(
        args=["-y", "@modelcontextprotocol/server-github", "--token", "ghp_supersecret"]
    )
    assert client.post("/api/mcp/servers", json=payload).status_code == 200

    body = client.get("/api/mcp/servers").json()
    server = next(
        item for item in body["servers"] if item["server_id"] == "mock_test"
    )
    assert "ghp_supersecret" not in server["args"]
    assert "***" in server["args"]


def test_a_secret_in_the_url_query_is_never_echoed_back(
    client: TestClient,
) -> None:
    payload = mock_server_payload(
        server_id="remote",
        transport="http",
        command="",
        url="https://example.com/mcp?token=ghp_supersecret&scope=read",
    )
    assert client.post("/api/mcp/servers", json=payload).status_code == 200

    body = client.get("/api/mcp/servers").json()
    server = next(item for item in body["servers"] if item["server_id"] == "remote")
    assert "ghp_supersecret" not in server["url"]
    assert "scope=read" in server["url"]


def test_an_unknown_server_returns_404(client: TestClient) -> None:
    assert client.get("/api/mcp/servers/nope/tools").status_code == 404
    assert client.post("/api/mcp/servers/nope/connect").status_code == 404
    assert client.post("/api/mcp/servers/nope/disconnect").status_code == 404
    assert client.post("/api/mcp/servers/nope/reconnect").status_code == 404
    assert client.delete("/api/mcp/servers/nope").status_code == 404


# ---------------------------------------------------------------------- CRUD
def test_a_custom_server_can_be_added_and_deleted(client: TestClient) -> None:
    response = client.post("/api/mcp/servers", json=mock_server_payload())
    assert response.status_code == 200
    body = response.json()
    assert body["server_id"] == "mock_test"
    assert body["transport"] == "stdio"
    assert body["status"] == "disconnected"
    assert body["tool_count"] == 0
    assert body["pack"] == "mcp.mock_test"

    listed = client.get("/api/mcp/servers").json()
    assert any(server["server_id"] == "mock_test" for server in listed["servers"])

    deleted = client.delete("/api/mcp/servers/mock_test")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True

    listed = client.get("/api/mcp/servers").json()
    assert not any(server["server_id"] == "mock_test" for server in listed["servers"])


def test_a_duplicate_server_id_is_rejected(client: TestClient) -> None:
    assert client.post("/api/mcp/servers", json=mock_server_payload()).status_code == 200
    assert client.post("/api/mcp/servers", json=mock_server_payload()).status_code == 409


def test_a_stdio_server_without_a_command_is_rejected(client: TestClient) -> None:
    payload = mock_server_payload()
    payload["command"] = ""
    assert client.post("/api/mcp/servers", json=payload).status_code == 400


def test_an_http_server_without_a_url_is_rejected(client: TestClient) -> None:
    payload = mock_server_payload(server_id="remote", transport="http", command="")
    assert client.post("/api/mcp/servers", json=payload).status_code == 400


def test_a_server_can_be_patched(client: TestClient) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())

    response = client.patch(
        "/api/mcp/servers/mock_test",
        json={"name": "Renamed", "default_tier": 0, "enabled": False},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Renamed"
    assert body["default_tier"] == 0

    listed = client.get("/api/mcp/servers").json()
    stored = next(
        server for server in listed["servers"] if server["server_id"] == "mock_test"
    )
    assert stored["name"] == "Renamed"
    assert stored["default_tier"] == 0


def test_patching_an_unknown_server_returns_404(client: TestClient) -> None:
    assert client.patch("/api/mcp/servers/nope", json={"name": "x"}).status_code == 404


def test_an_invalid_tier_is_rejected(client: TestClient) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())
    response = client.patch("/api/mcp/servers/mock_test", json={"default_tier": 9})
    assert response.status_code == 422


# ----------------------------------------------------------- connect / tools
def test_a_server_can_be_connected_inspected_and_disconnected(
    client: TestClient,
) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())

    connected = client.post("/api/mcp/servers/mock_test/connect")
    assert connected.status_code == 200
    assert connected.json()["status"] == "connected"
    assert connected.json()["tool_count"] == 2

    tools = client.get("/api/mcp/servers/mock_test/tools")
    assert tools.status_code == 200
    body = tools.json()
    assert body["count"] == 2
    names = sorted(tool["mcp_tool_name"] for tool in body["tools"])
    assert names == ["add_numbers", "echo_text"]
    namespaced = sorted(tool["namespaced_name"] for tool in body["tools"])
    assert namespaced == [
        "mcp.mock_test.add_numbers",
        "mcp.mock_test.echo_text",
    ]
    echo = next(tool for tool in body["tools"] if tool["mcp_tool_name"] == "echo_text")
    assert echo["registered"] is True
    assert echo["enabled"] is True
    assert echo["tier"] == 2
    assert echo["input_schema"]["properties"]["text"]["type"] == "string"

    disconnected = client.post("/api/mcp/servers/mock_test/disconnect")
    assert disconnected.status_code == 200
    assert disconnected.json()["status"] == "disconnected"

    tools = client.get("/api/mcp/servers/mock_test/tools").json()
    assert all(tool["registered"] is False for tool in tools["tools"])


def test_a_server_can_be_reconnected(client: TestClient) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())

    assert client.post("/api/mcp/servers/mock_test/connect").json()["status"] == "connected"
    reconnected = client.post("/api/mcp/servers/mock_test/reconnect")
    assert reconnected.status_code == 200
    assert reconnected.json()["status"] == "connected"
    assert reconnected.json()["tool_count"] == 2

    client.post("/api/mcp/servers/mock_test/disconnect")


def test_a_per_tool_override_can_be_updated_through_the_api(
    client: TestClient,
) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())
    client.post("/api/mcp/servers/mock_test/connect")

    response = client.patch(
        "/api/mcp/servers/mock_test",
        json={
            "tool_overrides": {
                "echo_text": {"enabled": True, "tier": 0},
                "add_numbers": {"enabled": False, "tier": 2},
            }
        },
    )
    assert response.status_code == 200

    tools = client.get("/api/mcp/servers/mock_test/tools").json()
    by_name = {tool["mcp_tool_name"]: tool for tool in tools["tools"]}
    assert by_name["echo_text"]["tier"] == 0
    assert by_name["echo_text"]["enabled"] is True
    assert by_name["add_numbers"]["enabled"] is False

    client.post("/api/mcp/servers/mock_test/disconnect")


def test_a_connected_server_appears_as_a_toggleable_pack(
    client: TestClient,
) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())
    client.post("/api/mcp/servers/mock_test/connect")

    packs = client.get("/api/tools/packs").json()
    names = [pack["name"] for pack in packs["packs"]]
    assert "mcp.mock_test" in names

    mock_pack = next(pack for pack in packs["packs"] if pack["name"] == "mcp.mock_test")
    assert mock_pack["available"] is True
    assert sorted(mock_pack["tools"]) == [
        "mcp.mock_test.add_numbers",
        "mcp.mock_test.echo_text",
    ]

    client.post("/api/mcp/servers/mock_test/disconnect")


def test_a_disconnected_server_pack_is_marked_unavailable(
    client: TestClient,
) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())
    client.post("/api/mcp/servers/mock_test/connect")
    client.post("/api/mcp/servers/mock_test/disconnect")

    packs = client.get("/api/tools/packs").json()
    mock_pack = next(
        pack for pack in packs["packs"] if pack["name"] == "mcp.mock_test"
    )
    assert mock_pack["available"] is False
    assert mock_pack["tools"] == []


def test_deleting_a_connected_server_unregisters_its_pack(
    client: TestClient,
) -> None:
    client.post("/api/mcp/servers", json=mock_server_payload())
    client.post("/api/mcp/servers/mock_test/connect")

    deleted = client.delete("/api/mcp/servers/mock_test")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True

    packs = client.get("/api/tools/packs").json()
    assert not any(pack["name"] == "mcp.mock_test" for pack in packs["packs"])
