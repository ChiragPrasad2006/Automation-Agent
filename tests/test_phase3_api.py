"""Phase 3 — the skills, packs and context-preview API surface."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend.config import get_profiles, get_settings
from backend.main import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "phase3_api.db"))
    # get_settings()/get_profiles() are cached; drop them so the env above applies.
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
    get_profiles.cache_clear()


def make_session(client: TestClient, title: str = "phase3") -> str:
    response = client.post("/api/sessions", json={"title": title})
    assert response.status_code == 200
    return response.json()["id"]


# ------------------------------------------------------------------- skills
def test_the_skills_endpoint_lists_the_global_skills(client: TestClient) -> None:
    response = client.get("/api/skills")
    assert response.status_code == 200
    body = response.json()

    names = [skill["name"] for skill in body["skills"]]
    assert "debugging" in names
    assert "python-development" in names
    assert "git-workflow" in names
    assert "code-review" in names
    assert body["count"] == len(body["skills"])
    assert all(skill["scope"] == "global" for skill in body["global"])


def test_a_skill_can_be_inspected(client: TestClient) -> None:
    response = client.get("/api/skills/debugging")
    assert response.status_code == 200
    body = response.json()

    assert body["name"] == "debugging"
    assert body["scope"] == "global"
    assert "root cause" in body["instructions"].lower()
    assert body["summary"]


def test_an_unknown_skill_returns_404(client: TestClient) -> None:
    assert client.get("/api/skills/does-not-exist").status_code == 404


# -------------------------------------------------------------------- packs
def test_the_packs_endpoint_lists_every_pack(client: TestClient) -> None:
    response = client.get("/api/tools/packs")
    assert response.status_code == 200
    body = response.json()

    names = [pack["name"] for pack in body["packs"]]
    assert names == ["automation", "core", "execution", "file_ops", "git", "meta", "research", "web"]
    assert body["count"] == len(names)
    research = next(pack for pack in body["packs"] if pack["name"] == "research")
    assert set(research["tools"]) == {"research.deep_brief", "research.verify_claim"}
    assert not research["always_loaded"] and not research["enabled"]

    git_pack = next(pack for pack in body["packs"] if pack["name"] == "git")
    assert "git.get_diff" in git_pack["tools"]
    assert git_pack["enabled"] is False
    assert git_pack["always_loaded"] is False

    core_pack = next(pack for pack in body["packs"] if pack["name"] == "core")
    assert core_pack["always_loaded"] is True


def test_a_pack_can_be_enabled_for_a_session(client: TestClient) -> None:
    session_id = make_session(client)

    response = client.post(
        f"/api/sessions/{session_id}/packs", json={"pack_name": "git"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["pack"] == "git"
    assert "git" in body["enabled_packs"]

    # The activation is sticky: it survives in the session row.
    session = client.get(f"/api/sessions/{session_id}").json()
    assert "git" in session["enabled_packs"]

    listed = client.get(f"/api/tools/packs?session_id={session_id}").json()
    git_pack = next(pack for pack in listed["packs"] if pack["name"] == "git")
    assert git_pack["enabled"] is True


def test_enabling_an_unknown_pack_returns_404(client: TestClient) -> None:
    session_id = make_session(client)
    response = client.post(
        f"/api/sessions/{session_id}/packs", json={"pack_name": "nope"}
    )
    assert response.status_code == 404


def test_enabling_a_pack_for_an_unknown_session_returns_404(client: TestClient) -> None:
    response = client.post(
        "/api/sessions/does-not-exist/packs", json={"pack_name": "git"}
    )
    assert response.status_code == 404


# ------------------------------------------------------------------- skills
def test_a_skill_can_be_loaded_into_a_session(client: TestClient) -> None:
    session_id = make_session(client)

    response = client.post(
        f"/api/sessions/{session_id}/skills", json={"skill_name": "debugging"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["skill"] == "debugging"
    assert "debugging" in body["loaded_skills"]
    assert body["instructions"]

    session = client.get(f"/api/sessions/{session_id}").json()
    assert session["loaded_skills"] == ["debugging"]


def test_loading_an_unknown_skill_returns_404(client: TestClient) -> None:
    session_id = make_session(client)
    response = client.post(
        f"/api/sessions/{session_id}/skills", json={"skill_name": "nope"}
    )
    assert response.status_code == 404


# ----------------------------------------------------------- context preview
def test_the_context_preview_reports_the_token_breakdown(client: TestClient) -> None:
    session_id = make_session(client)

    response = client.get(f"/api/sessions/{session_id}/context-preview")
    assert response.status_code == 200
    body = response.json()

    assert body["session_id"] == session_id
    assert "local coding and automation agent" in body["system_prompt"]
    assert body["tokens"]["max_context"] > 0
    assert body["tokens"]["total"] > 0
    assert "core_prompt" in body["token_breakdown"]
    assert "utilization_percent" in body["tokens"]
    assert isinstance(body["tool_schemas"], list)
    json.dumps(body)


def test_the_context_preview_reflects_the_enabled_packs_and_skills(
    client: TestClient,
) -> None:
    session_id = make_session(client)

    before = client.get(f"/api/sessions/{session_id}/context-preview").json()
    before_tools = [schema["name"] for schema in before["tool_schemas"]]
    assert "filesystem.read_file" in before_tools
    assert "tools.list_packs" in before_tools
    assert "git.get_diff" not in before_tools
    assert "terminal.execute" not in before_tools

    client.post(f"/api/sessions/{session_id}/packs", json={"pack_name": "git"})
    client.post(
        f"/api/sessions/{session_id}/skills", json={"skill_name": "code-review"}
    )

    body = client.get(f"/api/sessions/{session_id}/context-preview").json()

    assert "git" in body["enabled_packs"]
    assert body["loaded_skills"] == ["code-review"]
    assert "code-review" in body["system_prompt"]
    tool_names = [schema["name"] for schema in body["tool_schemas"]]
    assert "git.get_diff" in tool_names
    assert "terminal.execute" not in tool_names

    packs_listed = client.get(f"/api/tools/packs?session_id={session_id}").json()
    assert packs_listed["loaded_skills"] == ["code-review"]


def test_the_context_preview_of_an_unknown_session_returns_404(
    client: TestClient,
) -> None:
    assert client.get("/api/sessions/nope/context-preview").status_code == 404


def test_the_context_preview_is_redacted(client: TestClient) -> None:
    secret = "sk-ant-abcdefghijklmnopqrstuvwxyz012345"
    created = client.post(
        "/api/sessions",
        json={"title": "secret", "profile_id": secret},
    )
    assert created.status_code == 200
    session_id = created.json()["id"]

    body = client.get(f"/api/sessions/{session_id}/context-preview").json()
    serialized = json.dumps(body)
    assert secret not in serialized
    assert "[REDACTED" in serialized
