"""Phase 10 tests: Full EvidenceLens REST, CLI, Discord, Cookbook, and consistency checks."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import cli
from backend.agents.registry import AgentProfileRegistry
from backend.automation.harness import DEFAULT_REVIEWER, CookbookHarness
from backend.config import ModelProfile, Settings
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.integrations.discord_bot import DiscordBot
from backend.main import create_app
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.providers.privacy import SecretRedactor
from backend.security.secrets import InMemoryBackend, WindowsSecretStore
from backend.storage.db import init_db
from backend.storage.repository import Repository
from backend.tools.packs import PACK_RESEARCH
from backend.tools.phase2 import register_phase2_tools
from backend.tools.registry import ToolRegistry
from backend.tools.research_tools import (
    ResearchTools,
    compact_report,
    normalize_depth,
    register_research_tools,
)


def test_normalize_depth_and_unverified_citations():
    assert normalize_depth("fast") == "quick"
    assert normalize_depth("QUICK") == "quick"
    assert normalize_depth("standard") == "standard"
    assert normalize_depth("deep") == "deep"
    with pytest.raises(ValueError):
        normalize_depth("ultra")

    brief = compact_report(
        {
            "fast_result": {
                "brief": {
                    "verified_claims": [
                        {
                            "claim_text": "Pattern matching shipped in Python 3.10.",
                            "source_url": "https://peps.python.org/pep-0634/",
                            "source_tier": "TIER_1_PRIMARY",
                            "quote_verified": True,
                        }
                    ],
                    "strongest_point": (
                        "See PEP 634, PEP 999, RFC 9110, and https://unfetched.invalid/doc."
                    ),
                    "acknowledged_limitations": ["Scope limited to CPython."],
                }
            }
        },
        "research_test123",
        5,
    )
    assert brief["untrusted_external_data"] is True
    assert brief["primary_sources"] == ["https://peps.python.org/pep-0634/"]
    assert brief["primary_source_details"][0]["domain"] == "peps.python.org"
    assert brief["claims"][0]["verdict"] == "VERIFIED"
    assert brief["caveats"] == ["Scope limited to CPython."]
    assert "PEP 634" not in brief["unverified_citations"]
    assert "PEP 999" in brief["unverified_citations"]
    assert "RFC 9110" in brief["unverified_citations"]
    assert "https://unfetched.invalid/doc" in brief["unverified_citations"]


def test_research_rest_endpoints_and_path_traversal_guard(tmp_path):
    (tmp_path / "research_agent.py").write_text(
        """
import json, os, sys
req = json.load(sys.stdin)
print(json.dumps({
    'verdict': 'PRO',
    'confidence': 0.88,
    'primary_sources': [{'url': 'https://peps.python.org/pep-0634/', 'title': 'PEP 634'}],
    'key_findings': ['Verified for depth=' + req['depth']],
    'strongest_point': 'PEP 634 confirms structural pattern matching.',
    'secret_leak': os.environ.get('GEMINI_API_KEY', ''),
}))
""",
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        AGENT_DB_PATH=tmp_path / "test.db",
        AGENT_DISCORD_ENABLED=False,
        AGENT_DESKTOP_ENABLED=False,
        AGENT_MCP_CONFIG=tmp_path / "no-mcp.yaml",
        RESEARCH_AGENT_PATH=str(tmp_path),
        RESEARCH_AGENT_PYTHON=sys.executable,
        GEMINI_API_KEY="gemini-secret-test-value",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        # POST /api/research/verify with depth="fast" -> mapped to "quick"
        res = client.post(
            "/api/research/verify",
            json={"claim": "PEP 634 shipped in 3.10", "max_sources": 3, "depth": "fast"},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["untrusted_external_data"] is True
        assert data["verdict"] == "PRO"
        assert data["key_findings"] == ["Verified for depth=quick"]
        assert data["unverified_citations"] == []
        artifact_id = data["artifact_id"]

        # POST /api/research/brief
        res_brief = client.post(
            "/api/research/brief", json={"topic": "SQLite WAL", "depth": "standard"}
        )
        assert res_brief.status_code == 200
        assert res_brief.json()["verdict"] == "PRO"

        # GET /api/research/reports
        listing = client.get("/api/research/reports")
        assert listing.status_code == 200
        assert listing.json()["count"] == 2
        ids = {r["artifact_id"] for r in listing.json()["reports"]}
        assert artifact_id in ids

        # GET /api/research/reports/{id} — redacted and untrusted
        detail = client.get(f"/api/research/reports/{artifact_id}")
        assert detail.status_code == 200
        assert detail.json()["untrusted_external_data"] is True
        assert "gemini-secret-test-value" not in detail.text

        # Reject traversal / invalid IDs and missing reports
        assert client.get("/api/research/reports/not_valid").status_code == 400
        assert client.get("/api/research/reports/research_missing").status_code == 404
        assert (
            app.state.research_tools._safe_artifact_path(artifact_id).is_file()
        )
        with pytest.raises(ValueError):
            app.state.research_tools._safe_artifact_path("../secrets")


@pytest.mark.parametrize(
    "command,method,path",
    [
        ("research verify PEP634 --depth fast --max-sources 3", "POST", "/api/research/verify"),
        ("research brief SQLiteWAL --depth standard", "POST", "/api/research/brief"),
        ("research list", "GET", "/api/research/reports"),
        ("research show research_abc123", "GET", "/api/research/reports/research_abc123"),
    ],
)
def test_research_cli_dispatch(command, method, path):
    def handle(request):
        assert (request.method, request.url.path) == (method, path)
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(
        transport=httpx.MockTransport(handle), base_url="http://127.0.0.1"
    ) as client:
        assert cli.dispatch(cli.parser().parse_args(command.split()), client).json()[
            "ok"
        ]


def test_researcher_specialist_config_includes_research_pack():
    registry = AgentProfileRegistry()
    researcher = registry.get("researcher")
    assert researcher is not None
    assert PACK_RESEARCH in researcher.allowed_packs
    assert "research.verify_claim" in researcher.system_role_prompt
    assert "research.deep_brief" in researcher.system_role_prompt


async def test_cookbook_enable_research_allows_pack_in_worker_policy(tmp_path):
    repo = Repository(str(tmp_path / "db.sqlite"))
    await init_db(repo.db_path)
    root = tmp_path / "proj"
    root.mkdir()
    project = await repo.create_project(str(root))
    registry = register_phase2_tools(ToolRegistry())
    store = WindowsSecretStore(tmp_path / "vault", backend=InMemoryBackend())
    register_research_tools(
        registry,
        ResearchTools(Settings(_env_file=None), store, SecretRedactor(), tmp_path / "art"),
    )
    profiles = {
        "local": ModelProfile(id="local", label="L", kind="openai_compat", is_local=True),
        DEFAULT_REVIEWER: ModelProfile(
            id=DEFAULT_REVIEWER, label="R", kind="openai_compat", is_local=False
        ),
    }
    router = ProviderRouter(profiles, llama_manager=None)
    gateway = ModelGateway(profiles, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=registry,
        repository=repo,
        default_profile_id="local",
    )
    harness = CookbookHarness(
        orchestrator=orchestrator,
        repository=repo,
        scheduler=AsyncMock(),
        artifact_dir=tmp_path / "art",
    )
    default_policy = harness._policy(project, pytest=False, enable_research=False)
    assert default_policy.is_denied("research.verify_claim")
    research_policy = harness._policy(project, pytest=False, enable_research=True)
    assert not research_policy.is_denied("research.verify_claim")
    assert not research_policy.is_denied("research.deep_brief")


async def test_discord_research_command_is_authorized_and_formatted(tmp_path):
    research_payload = {
        "untrusted_external_data": True,
        "artifact_id": "research_abc123",
        "verdict": "PRO",
        "confidence": 0.91,
        "key_findings": ["Fact one", "Fact two"],
        "primary_sources": ["https://peps.python.org/pep-0634/"],
        "unverified_citations": ["RFC 9999"],
    }
    settings = SimpleNamespace(
        discord_bot_token="",
        allowed_discord_user_id="11",
        allowed_discord_guild_id="22",
        discord_reports_channel_id="33",
        discord_approvals_channel_id="44",
    )
    operator = SimpleNamespace(
        research=AsyncMock(return_value=research_payload),
    )
    state = SimpleNamespace(
        settings=settings,
        orchestrator=SimpleNamespace(event_sink=None),
        event_bus=EventBus(),
        redactor=SecretRedactor(),
        secret_store=WindowsSecretStore(
            tmp_path / "vault.json", backend=InMemoryBackend()
        ),
        operator=operator,
    )
    bot = DiscordBot(state)

    def make_interaction(user=11, guild=22):
        return SimpleNamespace(
            user=SimpleNamespace(id=user),
            guild_id=guild,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    denied = make_interaction(user=99)
    await bot.command(denied, "research", query="PEP 634", mode="verify", depth="fast")
    operator.research.assert_not_awaited()
    denied.response.send_message.assert_awaited_once()

    allowed = make_interaction()
    await bot.command(allowed, "research", query="PEP 634", mode="verify", depth="fast")
    operator.research.assert_awaited_once_with(
        query="PEP 634", mode="verify", depth="fast"
    )
    sent = allowed.followup.send.await_args.args[0]
    assert "Verdict: PRO (confidence 0.91)" in sent
    assert "Warning — unverified citations: RFC 9999" in sent
    assert "https://peps.python.org/pep-0634/" in sent
    assert len(sent) <= 1900
