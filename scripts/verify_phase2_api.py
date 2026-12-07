"""Verify the Phase 2 REST surface: projects, settings, checkpoints, rollback."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

os.environ["AGENT_DB_PATH"] = str(Path(tempfile.gettempdir()) / "local_agent_phase2_api.db")

from fastapi.testclient import TestClient  # noqa: E402

from backend.config import get_profiles, get_settings  # noqa: E402
from backend.main import create_app  # noqa: E402


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        timeout=60,
    )


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="phase2_api_"))
    project = tmp / "demo"
    project.mkdir()
    git(project, "init")
    git(project, "config", "user.email", "agent@example.com")
    git(project, "config", "user.name", "Agent")
    (project / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "requirements.txt").write_text("fastapi>=0.115\n", encoding="utf-8")
    git(project, "add", ".")
    git(project, "commit", "-m", "initial")

    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()

    with TestClient(app) as client:
        # --- register ------------------------------------------------------
        created = client.post("/api/projects", json={"root": str(project)})
        assert created.status_code == 200, created.text
        body = created.json()
        project_id = body["id"]
        print(f"registered project: {project_id} ({body['name']})")
        assert body["languages"] == ["Python"], body["languages"]
        assert "FastAPI" in body["frameworks"], body["frameworks"]
        assert body["is_git_repo"] is True
        assert body["python_env"]["interpreter"], body["python_env"]
        assert body["tiers"]["filesystem.edit_file"]["tier"] == 1
        assert body["tiers"]["terminal.execute"]["tier"] == 2
        assert body["tiers"]["filesystem.delete_file"]["tier"] == 3

        # --- listing -------------------------------------------------------
        listed = client.get("/api/projects").json()
        assert listed["count"] == 1
        assert listed["projects"][0]["id"] == project_id

        # --- registering the same folder twice is idempotent ----------------
        again = client.post("/api/projects", json={"root": str(project)}).json()
        assert again["id"] == project_id

        # --- unknown folder ------------------------------------------------
        missing = client.post("/api/projects", json={"root": str(tmp / "nope")})
        assert missing.status_code == 404, missing.text

        # --- settings ------------------------------------------------------
        patched = client.patch(
            f"/api/projects/{project_id}/settings",
            json={
                "python_interpreter": sys.executable,
                "auto_approve": ["filesystem.edit_file"],
                "secret_allowlist": ["config.pem"],
            },
        )
        assert patched.status_code == 200, patched.text
        settings_body = patched.json()
        assert settings_body["settings"]["python_interpreter"] == sys.executable
        assert "filesystem.edit_file" in settings_body["permissions"]["auto_approve"]
        assert settings_body["tiers"]["filesystem.edit_file"]["requires_approval"] is False
        # Tier 3 can never be auto-approved.
        assert settings_body["tiers"]["filesystem.delete_file"]["requires_approval"] is True

        # --- rescan --------------------------------------------------------
        (project / "extra.py").write_text("X = 1\n", encoding="utf-8")
        rescanned = client.post(f"/api/projects/{project_id}/rescan").json()
        assert rescanned["id"] == project_id

        # --- session binding -----------------------------------------------
        session = client.post(
            "/api/sessions", json={"title": "project session", "project_id": project_id}
        ).json()
        assert session["project_id"] == project_id
        filtered = client.get(f"/api/sessions?project_id={project_id}").json()
        assert filtered["count"] == 1
        assert filtered["sessions"][0]["id"] == session["id"]

        # --- checkpoints ----------------------------------------------------
        checkpoints = client.get(f"/api/projects/{project_id}/checkpoints").json()
        assert checkpoints["count"] == 0

        from backend.projects.git_manager import GitManager

        manager = GitManager(project)
        checkpoint = manager.create_shadow_checkpoint(label="api checkpoint")
        stored = client.post(
            "/api/projects/{}/checkpoints".format(project_id),
            json={},
        )
        # Checkpoints are created by the agent, not over REST.
        assert stored.status_code in (404, 405), stored.text

        # Seed one through the repository so the rollback route can be tested.
        import asyncio

        from backend.storage.repository import Repository

        repository: Repository = client.app.state.repository

        async def seed() -> dict:
            return await repository.create_checkpoint(
                project_id=project_id,
                run_id="run_manual",
                label="api checkpoint",
                commit_sha=checkpoint.commit_sha,
                files=checkpoint.files,
            )

        row = asyncio.run(seed())
        listed = client.get(f"/api/projects/{project_id}/checkpoints").json()
        assert listed["count"] == 1
        assert listed["checkpoints"][0]["id"] == row["id"]

        # Mutate the file, then roll back.
        (project / "main.py").write_text("VALUE = 999\n", encoding="utf-8")
        rolled = client.post(
            f"/api/projects/{project_id}/checkpoints/{row['id']}/rollback"
        )
        assert rolled.status_code == 200, rolled.text
        assert rolled.json()["rolled_back"] is True
        assert (project / "main.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        print("rollback restored the original file")

        # Rolling back an unknown checkpoint is a 404.
        unknown = client.post(
            f"/api/projects/{project_id}/checkpoints/ckpt_missing/rollback"
        )
        assert unknown.status_code == 404, unknown.text

        # --- delete ---------------------------------------------------------
        deleted = client.delete(f"/api/projects/{project_id}")
        assert deleted.status_code == 200
        assert client.get(f"/api/projects/{project_id}").status_code == 404
        assert client.get("/api/projects").json()["count"] == 0

    print("\nPASS: Phase 2 REST surface verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
