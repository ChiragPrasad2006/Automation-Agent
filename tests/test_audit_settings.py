"""Stage 1 checks for profile validation and portable settings exports."""

import shutil
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.api.routes.settings import _write_model_profiles
from backend.config import REPO_ROOT, get_profiles, get_settings
from backend.main import create_app


@pytest.fixture
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    models = tmp_path / "models.yaml"
    shutil.copy2(REPO_ROOT / "config" / "models.yaml", models)
    config = yaml.safe_load(models.read_text(encoding="utf-8"))
    local = next(p for p in config["profiles"] if p["id"] == "qwen35_9b_q8_64k")
    local["label"] = "Local GGUF"
    models.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("AGENT_MODELS_CONFIG", str(models))
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("LOCAL_GGUF_PATH", str(tmp_path / "sample-model.gguf"))
    monkeypatch.setenv("OLLAMA_MODEL", "sample-ollama")
    get_settings.cache_clear()
    get_profiles.cache_clear()
    try:
        with TestClient(create_app()) as client:
            yield client, models
    finally:
        get_settings.cache_clear()
        get_profiles.cache_clear()


def test_unknown_model_profile_rejected(isolated_client):
    client, _ = isolated_client
    response = client.patch(
        "/api/agents/profiles", json={"id": "researcher", "profile_id": "missing"}
    )
    assert response.status_code == 400
    assert "missing" in response.json()["detail"]


def test_export_import_preserves_generic_labels(isolated_client):
    client, models = isolated_client
    response = client.get("/api/settings/export")
    assert response.status_code == 200
    exported = response.json()
    profiles = {p["id"]: p for p in exported["model_profiles"]}
    assert profiles["qwen35_9b_q8_64k"]["label"] == "Local GGUF"
    assert profiles["ollama_local"]["label"] == "Ollama Local"
    assert all("api_key" not in p for p in profiles.values())
    assert (
        client.post("/api/settings/import", json={"config": exported}).status_code
        == 200
    )
    saved = yaml.safe_load(models.read_text(encoding="utf-8"))
    saved_profiles = {p["id"]: p for p in saved["profiles"]}
    assert saved_profiles["qwen35_9b_q8_64k"]["label"] == "Local GGUF"
    assert "model" not in saved_profiles["qwen35_9b_q8_64k"]
    assert saved_profiles["ollama_local"]["label"] == "Ollama Local"


def test_import_does_not_replace_unreadable_models_config(tmp_path: Path):
    models = tmp_path / "models.yaml"
    original = "profiles: [unterminated"
    models.write_text(original, encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        _write_model_profiles([{"id": "new"}], config_path=models)
    assert error.value.status_code == 400
    assert models.read_text(encoding="utf-8") == original
