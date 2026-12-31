"""Run isolated local integrations without contacting a provider or Discord."""

import json
import sys
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import cli
from backend.config import Settings
from backend.core.state import PendingApproval, RunStatus, ToolCall
from backend.execution.win_job import IS_WINDOWS, WindowsJobObject
from backend.main import create_app
from backend.providers.privacy import SecretRedactor
from backend.security.secrets import InMemoryBackend, WindowsSecretStore
from backend.tools.packs import PACK_RESEARCH, classify_prompt
from backend.tools.registry import ToolRegistry, ToolValidationError
from backend.tools.research_tools import ResearchTools, register_research_tools


@pytest.fixture
def research(tmp_path):
    store = WindowsSecretStore(tmp_path / "vault", backend=InMemoryBackend())
    store.set("EXA_API_KEY", "opaque-test-value")
    settings = Settings(
        _env_file=None,
        RESEARCH_AGENT_PATH=str(tmp_path),
        RESEARCH_AGENT_PYTHON=sys.executable,
    )
    tools = ResearchTools(settings, store, SecretRedactor(), tmp_path / "artifacts")
    registry = ToolRegistry()
    register_research_tools(registry, tools)
    return registry, tools


async def test_research_subprocess_is_bounded_scrubbed_and_supervised(
    research, tmp_path, monkeypatch
):
    registry, tools = research
    monkeypatch.setenv("UNRELATED_TOKEN", "unrelated-value")
    (tmp_path / "research_agent.py").write_text("""
import json, os, sys
request = json.load(sys.stdin)
assert 'UNRELATED_TOKEN' not in os.environ
assert os.environ['EXA_API_KEY'] == 'opaque-test-value'
assert 'opaque-test-value' not in request['query']
print(json.dumps({'verdict':'CONDITIONAL', 'confidence':0.75,
    'primary_sources':['https://example.invalid/' + str(i) for i in range(7)],
    'key_findings':['fact' * 6000] * 8, 'private':os.environ['EXA_API_KEY']}))
""")
    assignments = []
    if IS_WINDOWS:
        original = WindowsJobObject.assign

        def assign(self, handle):
            assignments.append(handle)
            return original(self, handle)

        monkeypatch.setattr(WindowsJobObject, "assign", assign)
    result = await registry.execute(
        "research.verify_claim", {"claim": "Check opaque-test-value"}
    )
    if IS_WINDOWS:
        assert len(assignments) == 1
    assert result["untrusted_external_data"] is True and result["confidence"] == 0.75
    assert len(result["primary_sources"]) == 5 and len(json.dumps(result)) < 4000
    report = (tools.artifact_dir / (result["artifact_id"] + ".json")).read_text()
    assert (
        "opaque-test-value" not in report
        and len(json.loads(report)["key_findings"][0]) == 24000
    )
    assert registry.require("research.verify_claim").effective_tier == 0
    assert all(
        PACK_RESEARCH in classify_prompt(keyword)
        for keyword in (
            "verify claim",
            "primary source",
            "EvidenceLens",
            "deep research",
            "fact check",
        )
    )


async def test_research_missing_path_and_malformed_report(research, tmp_path):
    registry, tools = research
    for path in ("", str(tmp_path / "missing"), "[PATH_TO_RESEARCH_AGENT_REPO]"):
        tools.settings.research_agent_path = path
        response = await registry.execute("research.deep_brief", {"topic": "Topic"})
        assert (
            response["untrusted_external_data"]
            and "RESEARCH_AGENT_PATH" in response["error"]
        )
    tools.settings.research_agent_path = str(tmp_path)
    (tmp_path / "research_agent.py").write_text("print('malformed')")
    assert "error" in await tools.deep_brief("topic")
    assert not tools.artifact_dir.exists()
    with pytest.raises(ToolValidationError):
        await registry.execute(
            "research.verify_claim", {"claim": "x", "max_sources": 6}
        )


async def test_native_evidencelens_entrypoint(research, tmp_path):
    registry, _ = research
    package = tmp_path / "src" / "evidencelens"
    (package / "tools").mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "config.py").write_text("def Settings(_env_file): return {}")
    (package / "llm_client.py").write_text(
        "def HybridLLMClient(settings): return object()"
    )
    (package / "schemas.py").write_text("ResearchMode = str")
    (package / "tools/web.py").write_text(
        "class WebToolkit:\n def __init__(self, settings): pass\n async def aclose(self): pass"
    )
    (package / "pipeline.py").write_text("""
import json
async def run_full_research_pipeline(query, mode, client, toolkit):
    assert mode == 'DEEP' and query == 'sample'
    class Result:
        def model_dump_json(self):
            return json.dumps({'fast_result':{'brief':{'verified_claims':[
                {'source_url':'https://primary.invalid', 'source_tier':'TIER_1_PRIMARY', 'claim_text':'first'},
                {'source_url':'https://other.invalid', 'source_tier':'TIER_3_SECONDARY', 'claim_text':'second'}
            ]}}})
    return Result()
""")
    result = await registry.execute(
        "research.deep_brief", {"topic": "sample", "depth": "deep"}
    )
    assert result["primary_sources"] == ["https://primary.invalid"]
    assert result["key_findings"] == ["first", "second"]


@pytest.mark.parametrize(
    "command,method,path",
    [
        ("task init goal --project abc --pytest", "POST", "/api/harness/init"),
        ("task run task_x", "POST", "/api/harness/task_x/run-all"),
        ("task status task_x", "GET", "/api/harness/task_x/status"),
        ("cron list", "GET", "/api/automations/jobs"),
        ("cron pause job", "POST", "/api/automations/jobs/job/pause"),
        ("cron resume job", "POST", "/api/automations/jobs/job/resume"),
        ("cron run job", "POST", "/api/automations/jobs/job/run-now"),
        ("approvals list", "GET", "/api/operator/approvals"),
        ("approvals approve run", "POST", "/api/runs/run/approve"),
        ("approvals reject run", "POST", "/api/runs/run/reject"),
        ("status", "GET", "/api/operator/status"),
        ("kill", "POST", "/api/operator/kill"),
    ],
)
def test_cli_dispatch(command, method, path):
    def handle(request):
        assert (request.method, request.url.path) == (method, path)
        if path.endswith("/init"):
            assert json.loads(request.content)["pytest"] is True
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(
        transport=httpx.MockTransport(handle), base_url="http://127.0.0.1"
    ) as client:
        assert cli.dispatch(cli.parser().parse_args(command.split()), client).json()[
            "ok"
        ]


def test_daemon_only_binds_loopback(monkeypatch):
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    with pytest.raises(SystemExit):
        cli.main(["daemon", "--host", "0.0.0.0"])
    run.assert_not_called()
    assert cli.main(["daemon", "--port", "8181", "--discord"]) == 0
    assert run.call_args.kwargs == {"host": "127.0.0.1", "port": 8181}


def test_operator_rest_kill_and_restart_approval(tmp_path):
    settings = Settings(
        _env_file=None,
        AGENT_DB_PATH=tmp_path / "test.db",
        AGENT_DISCORD_ENABLED=False,
        AGENT_DESKTOP_ENABLED=False,
        AGENT_MCP_CONFIG=tmp_path / "no-mcp.yaml",
    )
    app = create_app(settings)

    async def seed():
        repo = app.state.repository
        session = await repo.create_session()
        agent = await app.state.orchestrator.start_run(session["id"], "test")
        agent.status = RunStatus.WAITING_APPROVAL
        agent.pending_approval = PendingApproval(
            tool_call=ToolCall(id="call", name="system.echo_with_approval"), tier=2
        )
        await repo.save_agent_state(agent)
        await app.state.automation_scheduler.create_job(name="job", prompt="manual")
        return agent.run_id

    with TestClient(app) as client:
        run_id = client.portal.call(seed)
    with TestClient(app) as client:
        assert not client.get("/api/integrations/discord/status").json()["connected"]
        assert (
            client.get("/api/operator/approvals").json()["approvals"][0]["run_id"]
            == run_id
        )
        assert client.get("/api/operator/status").json()["pending_approvals"] == 1
        response = client.post("/api/operator/kill").json()
        assert response["desktop_killed"] and response["errors"] == 0
        assert response["scheduler"]["paused_jobs"] == 1
        assert (
            client.get(f"/api/runs/{run_id}").json()["state"]["status"] == "CANCELLED"
        )
        assert client.get("/api/operator/approvals").json()["approvals"] == []
        assert client.get("/api/harness/invalid/status").status_code == 404


def test_oversized_sources_and_unicode_preserve_a_bounded_finding():
    from backend.tools.research_tools import compact_report

    brief = compact_report(
        {
            "primary_sources": ["https://example.invalid/" + "x" * 5000],
            "key_findings": ["\U0001f331" * 1000],
        },
        "research_sample",
        5,
    )
    assert len(json.dumps(brief)) < 4000
    assert brief["key_findings"][0]
    assert brief["primary_sources"] == []


async def test_research_reads_allowlisted_checkout_dotenv_and_strongest_point(
    research, tmp_path, monkeypatch
):
    registry, tools = research
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "TAVILY_API_KEY=checkout-tavily-secret\nUNRELATED_KEY=must-not-leak\n",
        encoding="utf-8",
    )
    (tmp_path / "research_agent.py").write_text("""
import json, os, sys
_ = json.load(sys.stdin)
assert os.environ.get('TAVILY_API_KEY') == 'checkout-tavily-secret'
assert 'UNRELATED_KEY' not in os.environ
print(json.dumps({
    'fast_result': {'brief': {
        'verified_claims': [],
        'strongest_point': 'PEP 634 shipped in Python 3.10.',
    }},
    'leak': os.environ['TAVILY_API_KEY'],
}))
""")
    result = await registry.execute(
        "research.verify_claim", {"claim": "PEP 634 in Python 3.10", "max_sources": 3}
    )
    assert result["untrusted_external_data"] is True
    assert result["verdict"] == "FAST"
    assert result["key_findings"] == ["PEP 634 shipped in Python 3.10."]
    saved = (tools.artifact_dir / (result["artifact_id"] + ".json")).read_text(
        encoding="utf-8"
    )
    assert "checkout-tavily-secret" not in saved
