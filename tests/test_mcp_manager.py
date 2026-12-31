"""Phase 4 — the MCP manager: discovery, registration, dispatch and teardown.

The tests spawn the real mock MCP server over a real ``stdio`` transport,
so the whole client path is exercised — no network, no ``npx``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from backend.core.events import EventBus, EventType
from backend.core.state import RunStatus, ToolCall
from backend.mcp.manager import McpManager
from backend.mcp.models import McpServerConfig, McpServerStatus, McpTransport
from backend.security.policy import PermissionManager, get_mcp_tier_registry
from backend.tools.packs import (
    get_pack,
    list_packs,
    tools_for_packs,
)
from backend.tools.registry import ToolRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]
MOCK_SERVER = REPO_ROOT / "tests" / "fixtures" / "mock_mcp_server.py"
PYTHON = sys.executable


def make_config(**overrides) -> McpServerConfig:
    """The configuration of the mock MCP server."""
    payload = {
        "server_id": "mock_test",
        "name": "Mock Test",
        "transport": McpTransport.STDIO,
        "command": PYTHON,
        "args": [str(MOCK_SERVER)],
        "enabled": False,
        "default_tier": 2,
    }
    payload.update(overrides)
    return McpServerConfig.from_dict(payload)


@pytest.fixture
def manager(registry: ToolRegistry) -> McpManager:
    """A manager wired to the mock server (not connected yet)."""
    mcp = McpManager(registry, config_path=REPO_ROOT / "config" / "mcp_servers.yaml")
    mcp._configs["mock_test"] = make_config()
    return mcp


# ------------------------------------------------------------------ discovery
async def test_connecting_discovers_the_tools_of_the_server(manager: McpManager) -> None:
    state = await manager.connect_server("mock_test")

    assert state.status is McpServerStatus.CONNECTED
    names = sorted(tool.mcp_tool_name for tool in state.discovered_tools)
    assert names == ["add_numbers", "echo_text"]
    assert state.connected_at

    await manager.shutdown_all()


async def test_the_discovered_tools_are_namespaced(manager: McpManager) -> None:
    await manager.connect_server("mock_test")

    descriptors = await manager.describe_tools("mock_test")
    namespaced = sorted(tool["namespaced_name"] for tool in descriptors)
    assert namespaced == ["mcp.mock_test.add_numbers", "mcp.mock_test.echo_text"]

    await manager.shutdown_all()


async def test_the_tools_are_registered_in_the_unified_registry(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")

    spec = manager.registry.get("mcp.mock_test.echo_text")
    assert spec is not None
    assert spec.source == "mcp"
    assert spec.server_id == "mock_test"
    assert spec.pack == "mcp.mock_test"
    assert spec.effective_tier == 2

    await manager.shutdown_all()


async def test_a_connected_server_publishes_a_dynamic_capability_pack(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")

    pack = get_pack("mcp.mock_test")
    assert pack is not None
    assert pack.available is True
    assert sorted(pack.tools) == [
        "mcp.mock_test.add_numbers",
        "mcp.mock_test.echo_text",
    ]
    assert "mcp.mock_test" in [item.name for item in list_packs()]
    assert tools_for_packs(["mcp.mock_test"]) == sorted(pack.tools)

    await manager.shutdown_all()


# ------------------------------------------------------------------- dispatch
async def test_a_tool_executes_through_the_unified_dispatcher(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")

    result = await manager.registry.execute(
        "mcp.mock_test.add_numbers", {"a": 2, "b": 3}
    )

    assert result["source"] == "mcp"
    assert result["server"] == "mock_test"
    assert result["untrusted_external_data"] is True
    payload = result["content"]
    texts = [block["text"] for block in payload["content"] if block["type"] == "text"]
    assert "5" in " ".join(texts)

    await manager.shutdown_all()


async def test_the_result_is_wrapped_in_the_untrusted_envelope(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")

    result = await manager.registry.execute(
        "mcp.mock_test.echo_text", {"text": "hello"}
    )

    assert result == {
        "source": "mcp",
        "server": "mock_test",
        "untrusted_external_data": True,
        "content": result["content"],
    }
    payload = result["content"]
    texts = [block["text"] for block in payload["content"] if block["type"] == "text"]
    assert "hello" in " ".join(texts)

    await manager.shutdown_all()


async def test_the_arguments_are_validated_against_the_discovered_schema(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")

    with pytest.raises(Exception):
        await manager.registry.execute(
            "mcp.mock_test.add_numbers", {"a": "not-a-number", "b": 3}
        )

    await manager.shutdown_all()


# ------------------------------------------------------------ tier overrides
async def test_a_disabled_tool_is_not_registered(manager: McpManager) -> None:
    config = make_config(
        tool_overrides={"echo_text": {"enabled": False, "tier": 0}}
    )
    manager._configs["mock_test"] = config

    await manager.connect_server("mock_test")

    assert manager.registry.get("mcp.mock_test.echo_text") is None
    assert manager.registry.get("mcp.mock_test.add_numbers") is not None
    assert "mcp.mock_test.echo_text" not in tools_for_packs(["mcp.mock_test"])

    await manager.shutdown_all()


async def test_a_per_tool_tier_override_wins_over_the_server_default(
    manager: McpManager,
) -> None:
    config = make_config(
        default_tier=2,
        tool_overrides={"echo_text": {"enabled": True, "tier": 0}},
    )
    manager._configs["mock_test"] = config

    await manager.connect_server("mock_test")

    echo = manager.registry.get("mcp.mock_test.echo_text")
    add = manager.registry.get("mcp.mock_test.add_numbers")
    assert echo is not None and add is not None
    assert echo.effective_tier == 0
    assert add.effective_tier == 2

    await manager.shutdown_all()


async def test_the_mcp_tiers_reach_the_permission_manager(
    manager: McpManager,
) -> None:
    config = make_config(
        default_tier=2,
        tool_overrides={"echo_text": {"enabled": True, "tier": 0}},
    )
    manager._configs["mock_test"] = config

    await manager.connect_server("mock_test")

    policy = PermissionManager().resolve()
    assert policy.tier_of("mcp.mock_test.add_numbers") == 2
    assert policy.tier_of("mcp.mock_test.echo_text") == 0
    assert policy.requires_approval("mcp.mock_test.add_numbers") is True
    assert policy.requires_approval("mcp.mock_test.echo_text") is False

    await manager.shutdown_all()


async def test_a_project_can_deny_an_mcp_tool(manager: McpManager) -> None:
    await manager.connect_server("mock_test")

    policy = PermissionManager(
        project_overrides={"denied": ["mcp.mock_test.echo_text"]}
    ).resolve()

    assert policy.is_denied("mcp.mock_test.echo_text") is True
    assert policy.is_denied("mcp.mock_test.add_numbers") is False

    await manager.shutdown_all()


# ------------------------------------------------------------------ teardown
async def test_disconnecting_unregisters_the_tools_and_the_pack(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")
    assert manager.registry.get("mcp.mock_test.echo_text") is not None

    state = await manager.disconnect_server("mock_test")

    assert state.status is McpServerStatus.DISCONNECTED
    assert manager.registry.get("mcp.mock_test.echo_text") is None
    assert manager.registry.get("mcp.mock_test.add_numbers") is None
    pack = get_pack("mcp.mock_test")
    assert pack is not None
    assert pack.available is False
    assert pack.tools == ()


async def test_disconnecting_terminates_the_child_process(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")
    client = manager._clients["mock_test"]
    session = client._session
    assert session is not None

    await manager.disconnect_server("mock_test")

    # The SDK's stdio transport closes the child's stdin/stdout, which makes
    # the mock server exit; the transport is fully torn down afterwards.
    assert client._session is None
    assert client._runner is None
    assert client.state.status is McpServerStatus.DISCONNECTED


async def test_the_tiers_are_forgotten_after_a_disconnect(
    manager: McpManager,
) -> None:
    await manager.connect_server("mock_test")
    assert "mcp.mock_test.echo_text" in get_mcp_tier_registry().tiers()

    await manager.disconnect_server("mock_test")

    assert "mcp.mock_test.echo_text" not in get_mcp_tier_registry().tiers()


# --------------------------------------------------------------------- events
async def test_connecting_and_disconnecting_publish_status_events(
    registry: ToolRegistry,
) -> None:
    bus = EventBus()
    queue = bus.subscribe("session-1")
    mcp = McpManager(
        registry,
        event_bus=bus,
        config_path=REPO_ROOT / "config" / "mcp_servers.yaml",
    )
    mcp._configs["mock_test"] = make_config()

    await mcp.connect_server("mock_test")
    await mcp.disconnect_server("mock_test")

    events = []
    while not queue.empty():
        events.append(queue.get_nowait())

    types = [event.type for event in events]
    assert EventType.MCP_SERVER_STATUS in types
    assert types.count(EventType.MCP_SERVER_STATUS) == 2
    statuses = [
        event.payload["status"]
        for event in events
        if event.type is EventType.MCP_SERVER_STATUS
    ]
    assert statuses == ["connected", "disconnected"]


# ------------------------------------------------------------------- the env
def test_the_child_environment_is_scrubbed(manager: McpManager) -> None:
    from backend.mcp.client import build_scrubbed_env

    config = make_config(env_refs=["GITHUB_PERSONAL_ACCESS_TOKEN"])
    env = build_scrubbed_env(config, environ={"PATH": "C:/bin", "SECRET": "leak"})

    assert env["PATH"] == "C:/bin"
    assert "SECRET" not in env
    assert "GITHUB_PERSONAL_ACCESS_TOKEN" not in env


def test_only_the_referenced_environment_variables_are_forwarded(
    manager: McpManager,
) -> None:
    from backend.mcp.client import build_scrubbed_env

    config = make_config(env_refs=["GITHUB_PERSONAL_ACCESS_TOKEN"])
    env = build_scrubbed_env(
        config,
        environ={
            "PATH": "C:/bin",
            "GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_secret",
            "OTHER_SECRET": "nope",
        },
    )

    assert env["GITHUB_PERSONAL_ACCESS_TOKEN"] == "ghp_secret"
    assert "OTHER_SECRET" not in env


# --------------------------------------------------------------- the pre-classifier
def test_the_pre_classifier_only_hints_at_a_connected_server(
    manager: McpManager,
) -> None:
    from backend.tools.packs import classify_prompt

    # Nothing is connected — no MCP pack may be hinted at.  (The native
    # ``git`` pack is a separate, pre-existing keyword match.)
    assert "mcp.github" not in classify_prompt("open the github issue")


async def test_the_pre_classifier_activates_a_connected_mcp_pack(
    manager: McpManager,
) -> None:
    from backend.tools.packs import classify_prompt

    manager._configs["playwright"] = McpServerConfig.from_dict(
        {
            "server_id": "playwright",
            "name": "Playwright",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "@playwright/mcp@latest"],
            "default_tier": 2,
        }
    )

    # The pack does not exist yet — the server is not connected.
    assert "mcp.playwright" not in classify_prompt("browse the webpage")

    await manager.connect_server("playwright")
    assert "mcp.playwright" in classify_prompt("browse the webpage")

    await manager.shutdown_all()


# ------------------------------------------------------------------ the orchestrator
async def test_the_orchestrator_pauses_for_an_mcp_tool_and_resumes(
    repository,
    registry: ToolRegistry,
) -> None:
    """A Tier 2 MCP tool pauses the run and resumes after the approval."""
    from tests.test_orchestrator_loop import build_orchestrator, make_session

    manager = McpManager(
        registry,
        config_path=REPO_ROOT / "config" / "mcp_servers.yaml",
    )
    manager._configs["mock_test"] = make_config()
    await manager.connect_server("mock_test")

    turns = [
        (
            "",
            [
                ToolCall(
                    id="c1",
                    name="mcp.mock_test.add_numbers",
                    arguments={"a": 2, "b": 3},
                )
            ],
        ),
        ("The sum is 5.", []),
    ]
    orchestrator, provider = build_orchestrator(repository, turns, registry=registry)

    session_id = await make_session(repository)
    state = await orchestrator.start_run(
        session_id=session_id, user_message="add 2 and 3"
    )
    await orchestrator.run(state)

    # The Tier 2 MCP tool pauses the run.
    assert state.status is RunStatus.WAITING_APPROVAL
    assert state.pending_approval is not None
    assert state.pending_approval.tier == 2
    assert state.pending_approval.server_id == "mock_test"
    assert state.pending_approval.mcp_tool_name == "add_numbers"
    assert state.pending_approval.tool_call.name == "mcp.mock_test.add_numbers"
    assert provider.calls == 1

    # Approving runs the tool and finishes the run.
    state = await orchestrator.approve(state.run_id)
    assert state.status is RunStatus.COMPLETED

    tool_messages = [m for m in state.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    payload = json.loads(tool_messages[0].content)
    assert payload["source"] == "mcp"
    assert payload["server"] == "mock_test"
    assert payload["untrusted_external_data"] is True

    await manager.shutdown_all()


async def test_disconnect_does_not_reap_another_stdio_server(manager):
    manager._configs["second"] = make_config(server_id="second")
    try:
        for server in ("mock_test", "second"):
            state = await manager.connect_server(server)
            assert state.status is McpServerStatus.CONNECTED, state.last_error
        await manager.disconnect_server("second")
        tools = await manager._clients["mock_test"].list_tools()
        assert {tool.mcp_tool_name for tool in tools} == {"add_numbers", "echo_text"}
    finally:
        await manager.shutdown_all()
