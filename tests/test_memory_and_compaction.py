"""Phase 7 — the durable project memory and the session compaction.

The tests cover the four things that matter:

* the project memory CRUD and the approval gating — a **proposed** fact is
  never injected into the pinned context;
* the pinned injection is deterministic and prefix-stable;
* ``POST /api/sessions/{id}/compact`` reclaims the context budget;
* the ``memory.propose_fact`` tool is approval-bound.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import get_profiles, get_settings
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.main import create_app
from backend.memory.manager import ProjectMemoryManager
from backend.memory.models import MemoryCategory, MemoryStatus
from backend.security.policy import TIER_MODIFY, TIER_READ
from backend.tools.memory_tools import register_memory_tools
from backend.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A test client on an isolated database."""
    monkeypatch.setenv("AGENT_DB_PATH", str(tmp_path / "phase7_memory.db"))
    get_settings.cache_clear()
    get_profiles.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
    get_profiles.cache_clear()


async def make_project(repository, root: str = "C:/projects/demo") -> str:
    """A registered project."""
    project = await repository.create_project(root=root, name="demo")
    return project["id"]


async def make_manager(repository) -> ProjectMemoryManager:
    return ProjectMemoryManager(repository)


async def test_memory_crud_and_approval_gating(repository) -> None:
    """A fact is proposed first and only an approved one is injected."""
    manager = await make_manager(repository)
    project_id = await make_project(repository)

    fact = await manager.propose(
        project_id=project_id,
        title="The gateway owns the redaction",
        content="Never redact in the provider — redact in the gateway.",
        category=MemoryCategory.ARCHITECTURE,
    )
    assert fact.status is MemoryStatus.PROPOSED

    # A proposed fact is not part of the injected set.
    approved = await manager.approved(project_id)
    assert approved == []

    # It becomes visible only after the approval.
    approved_fact = await manager.approve(fact.id)
    assert approved_fact is not None
    assert approved_fact.status is MemoryStatus.APPROVED
    assert [item.id for item in await manager.approved(project_id)] == [fact.id]

    # The edit and the delete work on the approved fact.
    updated = await manager.update(fact.id, {"content": "Redact in the gateway."})
    assert updated is not None and updated.content == "Redact in the gateway."
    assert await manager.delete(fact.id) is True
    assert await manager.get(fact.id) is None


async def test_pinned_block_is_deterministic_and_sorted(repository) -> None:
    """The pinned block is sorted by (category, id) and renders the same bytes."""
    manager = await make_manager(repository)
    project_id = await make_project(repository)

    for title, category in (
        ("z fact", MemoryCategory.ARCHITECTURE),
        ("a fact", MemoryCategory.CONVENTION),
        ("m fact", MemoryCategory.ARCHITECTURE),
    ):
        fact = await manager.propose(
            project_id=project_id,
            title=title,
            content=f"content of {title}",
            category=category,
        )
        await manager.approve(fact.id)

    facts = await manager.approved(project_id)
    block = manager.pinned_block(facts)

    # The categories are grouped, and the order inside a category follows the
    # fact id — never the insertion order.
    categories = [item["category"] for item in block]
    assert categories == sorted(categories)
    assert len(block) == 3

    # The same facts always render the same block.
    assert manager.pinned_block(await manager.approved(project_id)) == block

    # The block carries no identifier and no timestamp — a timestamp in the
    # pinned prefix would change it on every write.
    for item in block:
        assert set(item) == {"category", "title", "content"}


async def test_only_approved_facts_are_pinned_into_the_context(repository) -> None:
    """The orchestrator pins the approved facts and nothing else."""
    manager = await make_manager(repository)
    project_id = await make_project(repository)
    orchestrator = Orchestrator(
        gateway=None,  # type: ignore[arg-type]
        registry=ToolRegistry(),
        repository=repository,
        event_bus=EventBus(),
        memory_manager=manager,
    )

    session = await repository.create_session(title="pinned", project_id=project_id)
    await manager.propose(
        project_id=project_id, title="proposed", content="not visible"
    )
    approved = await manager.propose(
        project_id=project_id, title="approved", content="visible"
    )
    await manager.approve(approved.id)

    await orchestrator.pin_session_project(session["id"])
    pinned = orchestrator._pinned_project[session["id"]]

    block = pinned.get("memory") or []
    titles = [item["title"] for item in block]
    assert "approved" in titles
    assert "proposed" not in titles

    # The pinning is stable: a second pin renders the same block.
    first = list(pinned["memory"])
    await orchestrator.refresh_pinned_memory(session["id"])
    assert orchestrator._pinned_project[session["id"]]["memory"] == first


async def test_memory_tools_are_registered_with_the_right_tiers(repository) -> None:
    """``memory.propose_fact`` is approval-bound, ``memory.list_facts`` is auto."""
    registry = ToolRegistry()
    register_memory_tools(registry, manager=await make_manager(repository))

    propose = registry.get("memory.propose_fact")
    listing = registry.get("memory.list_facts")
    assert propose is not None and listing is not None

    # The proposal needs an approval (the legacy tier) and sits at Tier 1
    # (modify) in the formal model.
    assert propose.permission_tier == TIER_MODIFY
    assert listing.permission_tier == TIER_READ

    # The default policy puts the proposal at Tier 1, so it needs an
    # approval — and no project can auto-approve it.
    from backend.security.policy import PermissionManager

    policy = PermissionManager().resolve()
    assert policy.tier_of("memory.propose_fact") == TIER_MODIFY
    assert policy.requires_approval("memory.propose_fact") is True
    assert policy.requires_approval("memory.list_facts") is False

    auto = PermissionManager(
        project_overrides={"auto_approve": ["memory.propose_fact"]}
    ).resolve()
    assert auto.requires_approval("memory.propose_fact") is True


async def test_memory_tools_write_a_proposed_fact(repository) -> None:
    """The tool stores a *proposed* fact — it never approves one itself."""
    manager = await make_manager(repository)
    project_id = await make_project(repository)
    registry = ToolRegistry()
    register_memory_tools(registry, manager=manager)

    session = await repository.create_session(title="tools", project_id=project_id)
    await repository.update_session(session["id"], project_id=project_id)

    from backend.tools.context import build_context

    context = build_context(
        project_root="C:/projects/demo",
        project_id=project_id,
        session_id=session["id"],
        memory_manager=manager,
    )

    result = await registry.execute(
        "memory.propose_fact",
        {
            "title": "The tests live in tests/",
            "content": "Every test file is named test_*.py.",
            "category": "convention",
        },
        context=context,
    )

    assert "fact" in result
    assert result["fact"]["status"] == MemoryStatus.PROPOSED.value
    assert result["status"] == MemoryStatus.PROPOSED.value

    # The fact is not in the injected set.
    assert await manager.approved(project_id) == []


async def test_session_compaction_reclaims_the_budget(client) -> None:
    """The compaction summarizes the older turns and drops the rows."""
    repository = client.app.state.repository
    session = await repository.create_session(title="long")
    session_id = session["id"]
    for index in range(14):
        await repository.add_message(
            session_id=session_id,
            role="user" if index % 2 == 0 else "assistant",
            content=f"message {index}",
        )

    response = client.post(
        f"/api/sessions/{session_id}/compact",
        json={"keep_recent": 4, "use_model": False},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["compacted"] is True
    assert body["source"] == "extractive"
    assert body["compacted_messages"] == 10
    assert body["kept_messages"] == 4
    assert "message 0" in body["summary"]

    # The compacted rows are gone, the kept ones are still there.
    messages = await repository.list_messages(session_id)
    assert len(messages) == 5  # four kept turns plus the summary message
    assert messages[-1]["role"] == "system"
    assert "Summary of the earlier conversation" in messages[-1]["content"]

    # The summary is stored on the session.
    stored = await repository.get_session(session_id)
    assert stored["compacted_summary"]


async def test_session_compaction_of_a_short_session_does_nothing(client) -> None:
    """A session that is already short is left alone."""
    repository = client.app.state.repository
    session = await repository.create_session(title="short")
    session_id = session["id"]
    await repository.add_message(session_id=session_id, role="user", content="hi")

    response = client.post(
        f"/api/sessions/{session_id}/compact",
        json={"keep_recent": 8, "use_model": False},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["compacted"] is False
    assert body["summary"] == ""
    assert len(await repository.list_messages(session_id)) == 1


async def test_compacted_summary_is_injected_into_next_run(repository) -> None:
    """The compacted summary message is preserved in the next run's model prompt."""
    from typing import AsyncIterator
    from backend.config import ModelProfile, ProfileKind
    from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta
    from backend.providers.gateway import ModelGateway, ProviderRouter

    class CapturingProvider(ModelProvider):
        name = "capturing"

        def __init__(self) -> None:
            self.requests: list[ChatRequest] = []

        async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
            self.requests.append(request)
            yield ProviderDelta(type=DeltaType.TEXT, text="ack")
            yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")

    profiles = {
        "local": ModelProfile(
            id="local",
            label="Local",
            kind=ProfileKind.LLAMA,
            is_local=True,
            model="mock",
        )
    }
    provider = CapturingProvider()
    router = ProviderRouter(profiles, llama_manager=None)  # type: ignore[arg-type]
    router._providers["local"] = provider
    gateway = ModelGateway(profiles, router)
    orchestrator = Orchestrator(
        gateway=gateway,
        registry=ToolRegistry(),
        repository=repository,
        event_bus=EventBus(),
        default_profile_id="local",
    )
    session = await repository.create_session(title="compacted")
    await repository.add_message(
        session_id=session["id"],
        role="system",
        content="Summary of the earlier conversation:\nUser: decided on SQLite",
    )
    state = await orchestrator.start_run(
        session_id=session["id"], user_message="what did we decide?"
    )
    await orchestrator.run(state)

    sent = provider.requests[0].messages
    assert any("decided on SQLite" in m.content for m in sent)
