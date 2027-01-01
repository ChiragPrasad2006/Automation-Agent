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
    assert profile.no_mmap is True
    assert (profile.min_free_ram_mb, profile.min_free_vram_mb) == (9500, 6500)
    assert profile.resident_min_free_ram_mb == 512
    assert profile.max_post_load_swap_growth_mb == 1024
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


async def test_model_switch_allow_fallback_on_deferred():
    from backend.providers.resource_scheduler import ResourceDeferred

    profiles = load_profiles(Settings(_env_file=None))
    primary = profiles["qwen35_35b_a3b_think_32k"]
    fallback = profiles["qwen35_9b_q8_86k"]

    def check_capacity(profile):
        if profile.id == primary.id:
            raise ResourceDeferred("qwen35_35b_a3b_think_32k: 8090 MB free RAM, need 9500 MB")

    async def swap(profile):
        return SimpleNamespace(
            running=True,
            profile_id=profile.id,
            pid=4321,
            health="running",
            base_url="http://127.0.0.1:8081",
            error=None,
            log_path=None,
        )

    app = app_for_test()
    app.state.gateway = SimpleNamespace(
        profiles=profiles,
        resource_scheduler=None,
        check_capacity=check_capacity,
    )
    app.state.router = SimpleNamespace(invalidate=Mock())
    app.state.llama_manager = SimpleNamespace(
        stop=AsyncMock(),
        status=SimpleNamespace(running=False, profile_id=""),
        swap=AsyncMock(side_effect=swap),
    )
    app.state.settings = Settings(_env_file=None)

    async with client(app) as c:
        strict = await c.post("/api/models/switch", json={"profile_id": primary.id})
        assert strict.status_code == 503
        assert "8090 MB free RAM" in strict.json()["detail"]
        app.state.llama_manager.swap.assert_not_awaited()

        relaxed = await c.post(
            "/api/models/switch",
            json={"profile_id": primary.id, "allow_fallback": True},
        )
        assert relaxed.status_code == 200
        body = relaxed.json()
        assert body["profile_id"] == fallback.id
        assert body["fallback_from"] == primary.id
        assert "8090 MB free RAM" in body["fallback_reason"]
        assert body["llama_status"]["running"] is True
        app.state.llama_manager.swap.assert_awaited_once_with(fallback)


async def test_35b_resident_ram_floor_and_swap_delta_guard(tmp_path, monkeypatch):
    import asyncio
    from backend.providers.llama_manager import LlamaServerManager, _RunningServer
    from backend.providers.resource_scheduler import ResourceDeferred, ResourceScheduler

    profile = load_profiles(Settings(_env_file=None))["qwen35_35b_a3b_think_32k"]
    ram = 910
    swap = 200
    resources = ResourceScheduler(
        free_ram_probe=lambda: ram,
        free_vram_probe=lambda: 7000,
        swap_used_probe=lambda: swap,
    )
    # 910 MB free passes the 512 MB resident startup floor (previously aborted at 1024 MB).
    resources.require_capacity(profile, resident=True)
    ram = 400
    with pytest.raises(ResourceDeferred):
        resources.require_capacity(profile, resident=True)

    ram = 10000
    manager = LlamaServerManager(tmp_path, resources=resources, poll_interval=0.01)
    job = Mock()
    monkeypatch.setattr(manager, "build_command", lambda p: ["mock-server"])
    monkeypatch.setattr(
        manager, "_launch", AsyncMock(return_value=_RunningServer(profile, 1, job=job))
    )
    monkeypatch.setattr(manager, "wait_for_health", AsyncMock(return_value=True))
    assert (await manager.start(profile)).running
    # Small swap wobble stays up; rapid post-load swap growth triggers unload.
    swap = 400
    await asyncio.sleep(0.03)
    assert manager.status.running
    swap = 1500
    await asyncio.wait_for(manager._monitor, timeout=2)
    assert not manager.status.running
    assert "post-load swap grew" in (manager.status.error or "")
    job.terminate.assert_called_once()
    job.close.assert_called_once()


async def test_review_empty_sources_and_smoke_review_gate(tmp_path):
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
    bot.send_video_review = AsyncMock(return_value="21")
    base = dict(
        episode_id="ep_tier",
        sha256="b" * 64,
        title="Tiered Video",
        hashtags=["#short"],
        description="desc",
        primary_sources=[],
        summary="original story",
        duration_sec=18.0,
        untrusted_external_data=True,
    )
    async with client(app) as c:
        ok = await c.post("/api/studio/review", json=base)
        assert ok.status_code == 200
        assert ok.json()["status"] == "WAITING_APPROVAL"
        sent_msg = bot.send_video_review.call_args.args[1]
        assert "(none — original format lane)" in sent_msg

        sec_payload = {
            **base,
            "episode_id": "ep_sec",
            "sha256": "c" * 64,
            "secondary_sources": ["https://news.example/a", "https://report.example/b"],
        }
        sec_ok = await c.post("/api/studio/review", json=sec_payload)
        assert sec_ok.status_code == 200
        sec_msg = bot.send_video_review.call_args.args[1]
        assert "Secondary sources" in sec_msg
        assert "https://news.example/a" in sec_msg
        assert "https://report.example/b" in sec_msg
        assert "(none — original format lane)" not in sec_msg

        smoke_payload = {**base, "episode_id": "ep_smoke", "duration_sec": 5.312}
        assert (await c.post("/api/studio/review", json=smoke_payload)).status_code == 422
        assert (await c.post("/api/studio/decision", json=smoke_payload)).status_code == 422
        smoke_ok = await c.post("/api/studio/smoke-review", json=smoke_payload)
        assert smoke_ok.status_code == 200
        assert smoke_ok.json()["status"] == "WAITING_APPROVAL"
        smoke_msg = bot.send_video_review.call_args.args[1]
        assert smoke_msg.startswith("[SMOKE TEST — DO NOT PUBLISH]\n")

        notice = dict(
            episode_id="ep2", folder="D:\\ai-studio\\episodes\\ep2\\assets\\",
            filenames=["characters.png", "bg_001.png", "keyframe_001.png"],
            resume_command=r".\.venv\Scripts\python.exe -m pipeline.runner --manual --resume ep2 --assets-cleaned",
        )
        bot._send = AsyncMock(return_value=True)
        assert (await c.post("/api/studio/asset-cleanup", json=notice)).json() == {"sent": True}
        channel, text = bot._send.call_args.args
        assert channel == "13"
        assert all(value in text for value in [notice["folder"], *notice["filenames"], notice["resume_command"]])
        for change in [{"filenames": ["../evil.png"]}, {"resume_command": "run something else"}]:
            assert (await c.post("/api/studio/asset-cleanup", json={**notice, **change})).status_code == 422
        bot._send.assert_awaited_once()
        doc = {**base, "episode_id": "dossier", "duration_sec": 115.25}
        for endpoint in ("review", "decision"):
            assert (await c.post("/api/studio/" + endpoint, json=doc)).status_code == 422
        result = await c.post("/api/studio/longform-review", json=doc)
        assert result.json()["status"] == "WAITING_APPROVAL"
        assert r"series\dossier\exports\dossier_documentary.mp4" in bot.send_video_review.call_args.args[1]
        short = {**doc, "duration_sec": 59.0}
        assert studio.LongformReview(**short).digest() != studio.Review(**short).digest()
        state.automation_scheduler.emergency_stopped = True
        assert (await c.post("/api/studio/longform-review", json=doc)).status_code == 409
        assert (await c.post("/api/studio/asset-cleanup", json=notice)).status_code == 409
