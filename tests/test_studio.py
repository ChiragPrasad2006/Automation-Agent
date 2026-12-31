from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from backend.api.routes import models, studio
from backend.config import Settings, load_profiles
from backend.integrations.discord_bot import DiscordBot
from backend.storage.db import init_db
from backend.storage.repository import Repository


def app_for_test():
    app = FastAPI()
    app.include_router(models.router)
    app.include_router(studio.router)
    app.state.llama_manager = SimpleNamespace(
        stop=AsyncMock(), status=SimpleNamespace(running=False)
    )
    app.state.vram = Mock()
    app.state.vram.snapshot.return_value = {"gpus": [{"index": 0, "free_mb": 7600}]}
    return app


def client(app, host="127.0.0.1"):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(host, 1234)),
        base_url="http://127.0.0.1",
    )


async def test_local_unload():
    app = app_for_test()
    async with client(app, "192.168.1.2") as c:
        assert (await c.post("/api/models/unload")).status_code == 403
    async with client(app) as c:
        assert (
            await c.post(
                "/api/models/unload", headers={"Origin": "https://example.org"}
            )
        ).status_code == 403
        app.state.llama_manager.stop.assert_not_awaited()
        assert (await c.post("/api/models/unload")).json() == {
            "running": False,
            "free_vram_mb": 7600,
        }
        app.state.llama_manager.stop.assert_awaited_once()
        app.state.vram.snapshot.return_value = {"gpus": []}
        assert (await c.post("/api/models/unload")).status_code == 503


def test_studio_profile():
    profile = load_profiles(Settings(_env_file=None))["qwen35_35b_a3b_think_32k"]
    assert profile.args.count("--n-cpu-moe") == 1
    assert profile.args[profile.args.index("--n-cpu-moe") + 1] == "29"
    assert (profile.min_free_ram_mb, profile.min_free_vram_mb) == (9500, 6500)
    assert profile.fallback_profile_id == "qwen35_9b_q8_86k"


@pytest.mark.parametrize("approve", [True, False])
async def test_durable_video_decision(tmp_path, approve):
    app = app_for_test()
    state = app.state
    db = tmp_path / "test.db"
    await init_db(db)
    state.repository = Repository(str(db))
    state.desktop_manager = SimpleNamespace(
        get_status=AsyncMock(
            return_value=SimpleNamespace(killed=False, status="stopped")
        )
    )
    state.automation_scheduler = SimpleNamespace(emergency_stopped=False)
    state.settings = SimpleNamespace(
        allowed_discord_user_id="11",
        allowed_discord_guild_id="12",
        discord_approvals_channel_id="13",
    )
    bot = state.discord_bot = DiscordBot(state)
    bot._ready.set()
    bot.send_video_review = AsyncMock(return_value="14")
    payload = dict(
        episode_id="ep1",
        sha256="a" * 64,
        title="Video",
        hashtags=["#video"],
        description="text",
        primary_sources=["https://example.com"],
        summary="story",
        duration_sec=18.4,
        untrusted_external_data=True,
    )
    async with client(app) as c:
        assert (await c.post("/api/studio/decision", json=payload)).status_code == 409
        for _ in range(2):
            result = (await c.post("/api/studio/review", json=payload)).json()
            assert result["status"] == "WAITING_APPROVAL"
        bot.send_video_review.assert_awaited_once()
        state.repository = Repository(str(db))
        (pending,) = await state.repository.pending_video_reviews()
        view = bot._video_view(pending["digest"])
        assert view.is_persistent()
        click = SimpleNamespace(
            guild_id=12,
            user=SimpleNamespace(id=99),
            channel_id=13,
            message=SimpleNamespace(id=14, edit=AsyncMock()),
            response=AsyncMock(),
            followup=AsyncMock(),
        )
        await view.decide(click, True)
        assert await state.repository.pending_video_reviews()
        click.user.id = 11
        await view.decide(click, approve)
        await view.decide(click, not approve)
        result = (await c.post("/api/studio/decision", json=payload)).json()
        assert result["status"] == ("APPROVED" if approve else "REJECTED")
        assert (
            await c.post("/api/studio/decision", json={**payload, "title": "changed"})
        ).status_code == 409


async def test_pinned_studio_dispatch_and_utc(tmp_path, monkeypatch):
    import hashlib
    from datetime import datetime, timezone
    from backend.automation import worker
    from backend.automation.models import AutomationJob
    from backend.automation.scheduler import AutomationScheduler

    monkeypatch.setattr(worker, "STUDIO_ROOT", tmp_path)
    source = tmp_path / "pipeline/runner.py"
    source.parent.mkdir()
    source.write_bytes(b"# reviewed")
    digest = hashlib.sha256(
        b"pipeline/runner.py\0" + hashlib.sha256(source.read_bytes()).digest()
    )
    repo = AsyncMock()
    repo.get_project.return_value = {"root": str(tmp_path)}
    target = worker.AutomationWorker(orchestrator=Mock(), repository=repo)
    target.runner = AsyncMock()
    target.runner.run_async.return_value.ok = True
    target._finish_terminal = AsyncMock()
    job = AutomationJob(
        id="studio",
        no_agent=True,
        profile_id="qwen35_35b_a3b_think_32k",
        timeout_minutes=300,
        prompt="studio-nightly-v1:" + digest.hexdigest(),
        no_agent_gate_script="scripts/episode_gate.py",
        trigger_type="cron",
        trigger_config={"cron": "30 20 * * *"},
        permissions={
            "write_files": True,
            "execute_commands": True,
            "desktop_control": True,
            "use_worktree": False,
        },
    )
    scheduler = AutomationScheduler(repository=repo, worker=target, scheduler=Mock())
    await scheduler._arm(job.to_dict())
    trigger = scheduler._scheduler.add_job.call_args.kwargs["trigger"]
    start = datetime(2026, 12, 31, tzinfo=timezone.utc)
    assert trigger.get_next_fire_time(None, start) == start.replace(hour=20, minute=30)
    output = '{"action":"start_or_resume","episode_id":"short-2026-12-31"}'
    await target._studio(job, "test", output)
    call = target.runner.run_async.call_args
    assert call.kwargs["timeout"] == 18000
    assert call.args[0][2:] == [
        "-m",
        "pipeline.runner",
        "--run-nightly",
        "--deadline-ist",
        "07:00",
        "--resume",
        "short-2026-12-31",
    ]
    with pytest.raises(ValueError):
        await target._studio(job, "test", output.replace("short-", "../"))
    source.write_bytes(b"# changed")
    with pytest.raises(ValueError, match="changed"):
        await target._studio(job, "test", output)
    assert target.runner.run_async.await_count == 1
