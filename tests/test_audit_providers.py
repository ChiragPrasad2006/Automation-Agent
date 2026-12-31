"""Offline provider boundary and server lifecycle regressions."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.config import ModelProfile
from backend.core.state import ChatMessage, ToolCall
from backend.execution.command_runner import CommandResult, CommandRunner
from backend.providers import llama_manager
from backend.providers.base import ChatRequest, ProviderDelta, ToolSchema
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.providers.llama_manager import LlamaServerManager
from backend.providers.resource_scheduler import ResourceScheduler


@pytest.fixture
def profile(tmp_path):
    binary = tmp_path / "server.exe"
    binary.touch()
    model = tmp_path / "test.gguf"
    model.touch()
    return ModelProfile(
        id="test",
        label="Test",
        kind="llama",
        is_local=True,
        server_path=str(binary),
        model_path=str(model),
    )


def test_cloud_redacts_nested_schemas_and_history_without_mutating_request():
    cloud = ModelProfile(id="cloud", label="Cloud", kind="openai_compat")
    router = ProviderRouter({"cloud": cloud}, llama_manager=None)
    gateway = ModelGateway(router.profiles, router)
    literal = "sample-vault-value"
    router.redactor.register_secret(literal)
    request = ChatRequest(
        messages=[
            ChatMessage(
                role="assistant",
                tool_calls=[
                    ToolCall(
                        name="mcp.demo.read", id=literal, arguments={literal: [literal]}
                    )
                ],
            )
        ],
        tools=[
            ToolSchema(
                name="mcp.demo.read",
                description=literal,
                parameters={
                    "properties": {"field": {"description": literal, "enum": [literal]}}
                },
            )
        ],
    )
    original = request.model_dump()
    prepared = gateway.prepare_request(cloud, request)
    assert literal not in prepared.model_dump_json()
    assert prepared.tools[0].name == "mcp.demo.read"
    assert request.model_dump() == original


async def test_gateway_closes_provider_before_releasing_slot():
    cloud = ModelProfile(id="cloud", label="Cloud", kind="openai_compat")
    router = ProviderRouter({"cloud": cloud}, llama_manager=None)
    scheduler = ResourceScheduler()
    gateway = ModelGateway(router.profiles, router, resource_scheduler=scheduler)
    active_at_close = []

    async def stream_chat(request):
        try:
            yield ProviderDelta(text="first")
        finally:
            active_at_close.append(scheduler.snapshot()["active_cloud"])

    router._providers["cloud"] = SimpleNamespace(stream_chat=stream_chat)
    stream = gateway.stream_chat("cloud", ChatRequest())
    await anext(stream)
    await stream.aclose()
    assert active_at_close == [1]
    assert scheduler.snapshot()["active_cloud"] == 0


@pytest.mark.parametrize(
    "help_text,expected",
    [
        ("-lm, --load-mode MODE", ["--load-mode", "none"]),
        ("--mmap, --no-mmap", ["--no-mmap"]),
    ],
)
def test_loading_flags_are_probed_once(monkeypatch, profile, help_text, expected):
    run = Mock(return_value=CommandResult([], "", 0, "", help_text, 1))
    monkeypatch.setattr(CommandRunner, "run", run)
    manager = LlamaServerManager()
    for flags in (["--no-mmap"], ["--load-mode", "none"]):
        profile.args = flags
        command = manager.build_command(profile)
        assert command[3 : 3 + len(expected)] == expected
        assert command.count(expected[0]) == 1
    run.assert_called_once()
    assert run.call_args.args[0] == [profile.server_path, "--help"]
    assert run.call_args.kwargs["timeout"] == 15


@pytest.mark.parametrize("during_spawn", [True, False])
async def test_cancelled_start_closes_job(monkeypatch, profile, tmp_path, during_spawn):
    manager = LlamaServerManager(tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()
    job = Mock()

    async def launch(*args):
        if during_spawn:
            entered.set()
            await release.wait()
        return llama_manager._RunningServer(profile, 123, job=job)

    async def health(*args, **kwargs):
        entered.set()
        await release.wait()
        return True

    monkeypatch.setattr(manager, "_launch", launch)
    monkeypatch.setattr(manager, "wait_for_health", health)
    task = asyncio.create_task(manager.start(profile))
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    await asyncio.sleep(0)
    if during_spawn:
        task.cancel()
        await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    job.terminate.assert_called_once()
    job.close.assert_called_once()
    assert not manager.status.running


def test_windows_launch_scrubs_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_API_KEY", "sample-value")
    spawn = Mock(return_value=Mock(pid=123, process_handle=1))
    monkeypatch.setattr(llama_manager, "spawn_suspended", spawn)
    monkeypatch.setattr(llama_manager, "WindowsJobObject", Mock())
    monkeypatch.setattr(llama_manager, "resume", Mock())
    LlamaServerManager()._spawn_windows(["server.exe"], tmp_path / "log")
    assert "TEST_API_KEY" not in spawn.call_args.kwargs["env"]


def test_remote_endpoint_cannot_opt_out_of_redaction_with_local_label():
    profile = ModelProfile(
        id="remote",
        label="remote",
        kind="openai_compat",
        is_local=True,
        base_url="https://example.invalid/v1",
        api_key="opaque-env-value",
    )
    profiles = {profile.id: profile}
    gateway = ModelGateway(profiles, ProviderRouter(profiles, llama_manager=None))
    request = ChatRequest(messages=[ChatMessage(role="user", content=profile.api_key)])
    assert (
        profile.api_key
        not in gateway.prepare_request(profile, request).model_dump_json()
    )
