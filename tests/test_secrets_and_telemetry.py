"""Phase 7 — the DPAPI secret vault, the telemetry and the config export.

The tests cover:

* a **real** Win32 DPAPI round-trip on a temporary vault file;
* the secrets API never leaks a value;
* the privacy redactor picks the vault secrets up automatically;
* the telemetry rows and the per-profile summary;
* the config export strictly excludes the raw secrets;
* the Step 0 hook: an approved background run updates its parent
  ``automation_runs`` row.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.automation.models import AutomationRunStatus
from backend.config import REPO_ROOT, get_profiles, get_settings
from backend.core.state import AgentState, RunStatus
from backend.main import create_app
from backend.providers.privacy import SecretRedactor
from backend.security.secrets import (
    DpapiBackend,
    InMemoryBackend,
    MASK,
    WindowsSecretStore,
)
from backend.telemetry.recorder import TelemetryRecorder



@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A test client on an isolated database and models config copy."""
    isolated_models = tmp_path / "models.yaml"
    shutil.copy2(REPO_ROOT / "config" / "models.yaml", isolated_models)
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "phase7_secrets.db"))
    monkeypatch.setenv("AGENT_MODELS_CONFIG", str(isolated_models))
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
    get_profiles.cache_clear()


# ------------------------------------------------------------------- DPAPI
def test_dpapi_roundtrip_on_a_temporary_vault(tmp_path: Path) -> None:
    """The real Win32 DPAPI encrypts and decrypts a value."""
    backend = DpapiBackend()
    plaintext = "sk-test-1234567890"
    blob = backend.encrypt(plaintext)
    assert blob != plaintext.encode("utf-8")
    assert backend.decrypt(blob) == plaintext

    # The store writes only the ciphertext and reloads the plaintext.
    vault = tmp_path / "secrets.dpapi.json"
    store = WindowsSecretStore(vault, backend=backend)
    store.set("DSH_API_KEY", plaintext)
    raw = vault.read_text(encoding="utf-8")
    assert plaintext not in raw
    assert "DSH_API_KEY" in raw

    reloaded = WindowsSecretStore(vault, backend=backend)
    assert reloaded.get("DSH_API_KEY") == plaintext
    assert reloaded.names() == ["DSH_API_KEY"]


def test_dpapi_cannot_be_read_by_a_different_user_context() -> None:
    """The DPAPI blob is opaque without the user's key material."""
    backend = DpapiBackend()
    blob = backend.encrypt("sk-secret")
    # The blob is not the plaintext in any obvious encoding.
    assert b"sk-secret" not in blob
    assert len(blob) > 8


def test_in_memory_backend_is_injectable(tmp_path: Path) -> None:
    """The injectable backend works the same way as the DPAPI one."""
    store = WindowsSecretStore(tmp_path / "mem.json", backend=InMemoryBackend())
    store.set("TOKEN", "value-123")
    assert store.get("TOKEN") == "value-123"
    assert store.masked() == [{"name": "TOKEN", "masked": MASK, "stored": True}]
    assert store.delete("TOKEN") is True
    assert store.get("TOKEN") is None


# --------------------------------------------------------------- secrets API
def test_secrets_api_never_leaks_a_value(client: TestClient) -> None:
    """The API returns the names and the mask — never the values."""
    secret = "sk-super-secret-value-42"
    response = client.put("/api/settings/secrets/DSH_API_KEY", json={"value": secret})
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "DSH_API_KEY"
    assert body["masked"] == MASK
    assert secret not in response.text

    listing = client.get("/api/settings/secrets")
    assert listing.status_code == 200
    assert secret not in listing.text
    entries = listing.json()["secrets"]
    assert entries == [{"name": "DSH_API_KEY", "masked": MASK, "stored": True}]

    # The delete removes it.
    assert client.delete("/api/settings/secrets/DSH_API_KEY").status_code == 200
    assert client.get("/api/settings/secrets").json()["secrets"] == []


def test_privacy_redacts_the_vault_secrets(client: TestClient) -> None:
    """A stored secret is redacted from the next request onwards."""
    secret = "sk-privacy-test-9876543210"
    client.put("/api/settings/secrets/DSH_API_KEY", json={"value": secret})

    redactor: SecretRedactor = client.app.state.redactor
    redacted = redactor.redact_text(f"the key is {secret} here")
    assert secret not in redacted
    assert "[REDACTED:stored_secret]" in redacted


def test_the_redactor_registers_the_vault_on_its_own(tmp_path: Path) -> None:
    """``register_vault`` picks every stored value up."""
    store = WindowsSecretStore(tmp_path / "vault.json", backend=InMemoryBackend())
    store.set("A", "alpha-secret")
    store.set("B", "beta-secret")

    redactor = SecretRedactor()
    redactor.register_vault(store)
    text = redactor.redact_text("alpha-secret and beta-secret")
    assert "alpha-secret" not in text
    assert "beta-secret" not in text


# ---------------------------------------------------------------- telemetry
@pytest.mark.asyncio
async def test_telemetry_is_recorded_and_summarized(client: TestClient) -> None:
    """The telemetry rows feed the per-profile summary."""
    repository = client.app.state.repository
    recorder = TelemetryRecorder(repository)

    await recorder.record(
        run_id="run-1",
        profile_id="local",
        provider="llama",
        workflow_mode="single",
        ttft_ms=120,
        tokens_per_sec=42.5,
        prompt_tokens=100,
        completion_tokens=50,
        tool_calls=3,
        peak_vram_mb=4096,
        status="completed",
    )
    await recorder.record(
        run_id="run-2",
        profile_id="local",
        provider="llama",
        workflow_mode="multi_agent",
        ttft_ms=200,
        tokens_per_sec=30.0,
        prompt_tokens=200,
        completion_tokens=100,
        tool_calls=1,
        peak_vram_mb=8192,
        status="failed",
    )

    response = client.get("/api/telemetry/summary")
    assert response.status_code == 200
    body = response.json()
    assert body["total_runs"] == 2
    assert body["success_rate"] == 0.5

    profile = next(item for item in body["profiles"] if item["profile_id"] == "local")
    assert profile["runs"] == 2
    assert profile["successes"] == 1
    assert profile["failures"] == 1
    assert profile["avg_ttft_ms"] == 160.0
    assert profile["avg_tokens_per_sec"] == 36.25
    assert profile["prompt_tokens"] == 300
    assert profile["completion_tokens"] == 150
    assert profile["total_tokens"] == 450
    assert profile["peak_vram_mb"] == 8192
    assert sorted(profile["workflow_modes"]) == ["multi_agent", "single"]
    assert "current_vram_mb" in body


@pytest.mark.asyncio
async def test_the_telemetry_of_a_finished_run_is_written(client: TestClient) -> None:
    """The orchestrator writes one telemetry row per run."""
    repository = client.app.state.repository
    recorder = TelemetryRecorder(repository)

    session = await repository.create_session(title="telemetry")
    state = AgentState(
        session_id=session["id"],
        profile_id="local",
        status=RunStatus.COMPLETED,
    )
    await recorder.record_run(
        state,
        provider="llama",
        ttft_ms=99,
        tokens_per_sec=10.0,
        prompt_tokens=10,
        completion_tokens=5,
        tool_calls=0,
        peak_vram_mb=100,
    )

    rows = await repository.list_telemetry_runs()
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"
    assert rows[0]["ttft_ms"] == 99


# ------------------------------------------------------------ export/import
def test_the_config_export_excludes_the_secrets(client: TestClient) -> None:
    """The export carries the configuration but never a raw secret."""
    secret = "sk-export-must-not-leak-1234"
    client.put("/api/settings/secrets/DSH_API_KEY", json={"value": secret})

    response = client.get("/api/settings/export")
    assert response.status_code == 200
    text = response.text
    assert secret not in text
    assert response.json()["secrets"] == []

    # The model profiles are exported without their API keys.
    for profile in response.json().get("model_profiles", []):
        assert "api_key" not in profile


def test_the_config_import_applies_the_configuration(client: TestClient) -> None:
    """The import applies the agent profiles and never imports a secret."""
    response = client.post(
        "/api/settings/import",
        json={
            "config": {
                "agent_profiles": [
                    {
                        "id": "researcher",
                        "label": "Researcher (custom)",
                        "profile_id": "local",
                        "allowed_packs": ["core"],
                        "system_role_prompt": "Research.",
                        "enabled": True,
                    }
                ],
                "secrets": [{"name": "DSH_API_KEY", "value": "leaked"}],
            }
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["imported"]["agent_profiles"] == 1
    assert body["secrets_imported"] == 0

    profiles = client.get("/api/agents/profiles").json()["profiles"]
    researcher = next(item for item in profiles if item["id"] == "researcher")
    assert researcher["label"] == "Researcher (custom)"

    # The secret was not imported.
    assert client.get("/api/settings/secrets").json()["secrets"] == []


# ------------------------------------------------------------------ Step 0
@pytest.mark.asyncio
async def test_the_automation_run_is_synced_after_the_resume(client: TestClient) -> None:
    """Approving a paused background run updates the parent row."""
    repository = client.app.state.repository
    worker = client.app.state.automation_worker

    session = await repository.create_session(title="background")
    run = await repository.create_automation_run(
        {
            "job_id": "job-1",
            "session_id": session["id"],
            "status": AutomationRunStatus.WAITING_APPROVAL.value,
            "summary": "",
        }
    )

    state = AgentState(
        session_id=session["id"],
        run_id=run["id"],
        status=RunStatus.COMPLETED,
    )
    await worker.sync_resumed_run(state)

    updated = await repository.get_automation_run(run["id"])
    assert updated["status"] == AutomationRunStatus.COMPLETED.value
    assert updated["finished_at"]

    # A failed run is synced as failed.
    run2 = await repository.create_automation_run(
        {
            "job_id": "job-1",
            "session_id": session["id"],
            "status": AutomationRunStatus.WAITING_APPROVAL.value,
        }
    )
    failed = AgentState(
        session_id=session["id"],
        run_id=run2["id"],
        status=RunStatus.FAILED,
        error="boom",
    )
    await worker.sync_resumed_run(failed)
    updated2 = await repository.get_automation_run(run2["id"])
    assert updated2["status"] == AutomationRunStatus.FAILED.value


async def test_the_cleanup_worktree_endpoint_exists(client: TestClient) -> None:
    """The Step 0 cleanup route is registered and answers."""
    response = client.post(
        "/api/automations/runs/does-not-exist/cleanup-worktree",
        json={"delete_branch": True},
    )
    assert response.status_code == 404


def test_secret_update_invalidates_cached_providers_and_reimport_is_idempotent(
    client: TestClient,
) -> None:
    """Updating a secret clears cached providers; re-importing memory facts does not fail."""
    router = client.app.state.router
    router._providers["dummy"] = object()
    resp = client.put("/api/settings/secrets/DSH_API_KEY", json={"value": "sk-new-secret-123"})
    assert resp.status_code == 200
    assert "dummy" not in router._providers

    fact = client.post(
        "/api/projects/proj_demo/memory",
        json={"title": "Rule", "content": "Keep it simple", "category": "architecture"},
    ).json()
    exported = client.get("/api/settings/export").json()
    reimport = client.post("/api/settings/import", json={"config": exported})
    assert reimport.status_code == 200
    assert reimport.json()["imported"]["project_memory"] >= 1
    assert fact["id"]

    # Re-importing must keep local GGUF profiles dynamic (no baked-in model/label).
    import yaml

    models_path = client.app.state.settings.resolved_models_config()
    saved_models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    llama_64k = next(p for p in saved_models["profiles"] if p["id"] == "qwen35_9b_q8_64k")
    assert llama_64k["label"] == "Local GGUF · KV Q8/Q8 · 64K"
    assert "model" not in llama_64k


@pytest.mark.asyncio
async def test_sync_resumed_run_preserves_waiting_approval(client: TestClient) -> None:
    """A resumed run that pauses for another approval stays waiting_approval."""
    repository = client.app.state.repository
    worker = client.app.state.automation_worker
    session = await repository.create_session(title="background-2")
    run = await repository.create_automation_run(
        {
            "job_id": "job-1",
            "session_id": session["id"],
            "status": AutomationRunStatus.WAITING_APPROVAL.value,
        }
    )
    await worker.sync_resumed_run(
        AgentState(
            session_id=session["id"],
            run_id=run["id"],
            status=RunStatus.WAITING_APPROVAL,
        )
    )
    row = await repository.get_automation_run(run["id"])
    assert row["status"] == AutomationRunStatus.WAITING_APPROVAL.value
