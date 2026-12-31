"""Offline tests of the private Discord operator adapter."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.automation.worker import AutomationWorker
from backend.core.events import AgentEvent, EventBus, EventType
from backend.core.orchestrator import Orchestrator
from backend.core.state import (
    AgentState,
    AutomationContext,
    PendingApproval,
    RunStatus,
    ToolCall,
)
from backend.integrations.discord_bot import DiscordBot, authorize_interaction
from backend.providers.privacy import SecretRedactor
from backend.security.secrets import InMemoryBackend, WindowsSecretStore
from backend.tools.registry import ToolRegistry


def interaction(user=11, guild=22):
    return SimpleNamespace(
        user=SimpleNamespace(id=user),
        guild_id=guild,
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def make_state(tmp_path, orchestrator=None):
    settings = SimpleNamespace(
        discord_bot_token="",
        allowed_discord_user_id="11",
        allowed_discord_guild_id="22",
        discord_reports_channel_id="33",
        discord_approvals_channel_id="44",
    )
    return SimpleNamespace(
        settings=settings,
        orchestrator=orchestrator or SimpleNamespace(event_sink=None),
        event_bus=EventBus(),
        redactor=SecretRedactor(),
        secret_store=WindowsSecretStore(
            tmp_path / "vault.json", backend=InMemoryBackend()
        ),
        operator=SimpleNamespace(
            **{
                name: AsyncMock(return_value={"ok": True})
                for name in ("status", "kill", "cron", "approvals", "run", "task")
            }
        ),
    )


@pytest.mark.parametrize(
    "user,guild,allowed",
    [(11, 22, True), (12, 22, False), (11, 23, False), (11, None, False)],
)
def test_authorization_requires_both_ids(user, guild, allowed):
    assert authorize_interaction(interaction(user, guild), "11", "22") is allowed
    assert not authorize_interaction(interaction(user, guild), "", "22")


@pytest.mark.parametrize(
    "action", ["status", "kill", "cron", "approvals", "run", "task"]
)
async def test_commands_are_guarded_and_dispatched(tmp_path, action):
    state = make_state(tmp_path)
    bot = DiscordBot(state)
    denied = interaction(user=12)
    await bot.command(denied, action)
    getattr(state.operator, action).assert_not_awaited()
    denied.response.send_message.assert_awaited_once()
    allowed = interaction()
    await bot.command(allowed, action)
    getattr(state.operator, action).assert_awaited_once()
    allowed.followup.send.assert_awaited_once()


async def test_vault_start_stop_and_private_slash_registration(tmp_path, monkeypatch):
    state = make_state(tmp_path)
    state.secret_store.set("DISCORD_BOT_TOKEN", "test-vault-token")
    bot = DiscordBot(state)
    client = bot._make_client()
    assert {
        c.name
        for c in client.tree.get_commands(guild=__import__("discord").Object(id=22))
    } == {"status", "kill", "run", "task", "cron", "approvals", "research"}
    closed = asyncio.Event()
    fake = SimpleNamespace(
        start=AsyncMock(side_effect=lambda token: closed.wait()),
        close=AsyncMock(side_effect=closed.set),
    )

    # Use an async start so the connection remains active until close.
    async def start(token):
        assert token == "test-vault-token"
        await closed.wait()

    fake.start = AsyncMock(side_effect=start)
    monkeypatch.setattr(bot, "_make_client", lambda: fake)
    await bot.start()
    await asyncio.sleep(0)
    assert bot.status()["configured"]
    fake.start.assert_awaited_once_with("test-vault-token")
    assert state.orchestrator.event_sink is not None
    await bot.stop()
    assert state.orchestrator.event_sink is None
    assert not state.event_bus.session_ids()


@pytest.mark.parametrize(
    "field,value",
    [
        ("discord_bot_token", "[STORE_IN_DPAPI_VAULT]"),
        ("allowed_discord_user_id", "[YOUR_DISCORD_SNOWFLAKE_ID]"),
        ("allowed_discord_guild_id", "0"),
        ("discord_reports_channel_id", "not-a-number"),
        ("discord_approvals_channel_id", ""),
    ],
)
async def test_invalid_configuration_never_connects(
    tmp_path, monkeypatch, field, value
):
    state = make_state(tmp_path)
    state.settings.discord_bot_token = "test-token"
    setattr(state.settings, field, value)
    bot = DiscordBot(state)
    factory = AsyncMock()
    monkeypatch.setattr(bot, "_make_client", factory)
    await bot.start()
    assert not bot.status()["configured"]
    factory.assert_not_called()
    await bot.stop()


async def test_cron_action_and_structured_redaction(tmp_path):
    state = make_state(tmp_path)
    bot = DiscordBot(state)
    await bot.command(interaction(), "cron", action="pause", job_id="job")
    state.operator.cron.assert_awaited_once_with(action="pause", job_id="job")
    output = bot._redact(
        {
            "arguments": {
                "password": "plain-value",
                "nested": [{"api_key": "other-value"}],
            }
        }
    )
    assert "plain-value" not in output and "other-value" not in output


async def test_notifications_are_redacted_and_silent_is_suppressed(
    tmp_path, monkeypatch
):
    state = make_state(tmp_path)
    bot = DiscordBot(state)
    queue = state.event_bus.subscribe("automation")
    bot._notifications = queue
    bot._ready.set()
    state.redactor.register_secret("sensitive-value")
    bot._send = AsyncMock()
    task = asyncio.create_task(bot._consume_notifications())
    for note in (
        {"kind": "info", "title": "[SILENT]", "message": "skip"},
        {"kind": "approval_required", "title": "duplicate"},
        {"kind": "info", "title": "Report", "message": "visible"},
    ):
        await queue.put(
            AgentEvent(
                type=EventType.AUTOMATION_NOTIFICATION,
                run_id="r",
                payload={"notification": note},
            )
        )
    for status, summary in (
        ("queued", ""),
        ("silent", "[SILENT]"),
        ("completed", "Done"),
        ("completed", "Done"),
    ):
        await queue.put(
            AgentEvent(
                type=EventType.AUTOMATION_RUN_UPDATE,
                run_id="r",
                payload={"run": {"id": "r", "status": status, "summary": summary}},
            )
        )
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert bot._send.await_count == 2
    bot._send.assert_any_await("33", "Report\nvisible")
    bot._send.assert_any_await("33", "Run r · completed\nDone")
    assert "sensitive-value" not in bot._redact("sensitive-value")
    assert all(len(chunk) <= 1900 for chunk in bot._chunks("x" * 5000))


@pytest.mark.parametrize("approve", [True, False])
async def test_button_resumes_real_persisted_automation(
    repository, tmp_path, monkeypatch, approve
):
    orchestrator = Orchestrator(
        gateway=None, registry=ToolRegistry(), repository=repository
    )
    AutomationWorker(
        orchestrator=orchestrator,
        repository=repository,
        artifact_dir=tmp_path / "artifacts",
    )
    state = make_state(tmp_path, orchestrator)
    bot = DiscordBot(state)
    session = await repository.create_session(title="Discord test")
    await repository.create_automation_job({"id": "job", "name": "test"})
    await repository.create_automation_run(
        {
            "id": "auto",
            "job_id": "job",
            "session_id": session["id"],
            "status": "waiting_approval",
        }
    )
    pending = PendingApproval(
        tool_call=ToolCall(id="call", name="example.tool"), tier=2
    )
    agent = AgentState(
        run_id="agent",
        session_id=session["id"],
        status=RunStatus.WAITING_APPROVAL,
        pending_approval=pending,
        automation=AutomationContext(policy={}, root="", priority=3),
    )
    await repository.create_run(agent.run_id, agent.session_id, "")
    await repository.save_agent_state(agent)

    async def finish(current):
        current.status = RunStatus.COMPLETED
        await repository.save_agent_state(current)
        return current

    monkeypatch.setattr(orchestrator, "run", finish)
    monkeypatch.setattr(
        orchestrator,
        "build_execution_context",
        AsyncMock(
            return_value=SimpleNamespace(
                policy=SimpleNamespace(is_denied=lambda _: False)
            )
        ),
    )
    execute = AsyncMock()
    monkeypatch.setattr(orchestrator, "_execute_tool", execute)
    assert (
        await bot.decide(interaction(user=12), "agent", "call", approve)
        == "Unauthorized"
    )
    assert "no longer" in await bot.decide(interaction(), "agent", "wrong", approve)
    view = bot._approval_view("agent", "call")
    click = interaction()
    await view.children[0 if approve else 1].callback(click)
    assert "COMPLETED" in click.followup.send.await_args.args[0]
    assert all(item.disabled for item in view.children)
    assert execute.await_count == int(approve)
    assert (await repository.load_agent_state("agent")).status is RunStatus.COMPLETED
    assert (await repository.get_automation_run("auto"))["status"] == "completed"
