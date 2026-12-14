"""Shared pytest fixtures for the Phase 1 test suite."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.storage.db import init_db  # noqa: E402
from backend.storage.repository import Repository  # noqa: E402
from backend.tools.builtin_phase1 import register_builtin_tools  # noqa: E402
from backend.tools.packs import unregister_dynamic_pack  # noqa: E402
from backend.tools.registry import ToolRegistry  # noqa: E402


@pytest.fixture
async def repository(tmp_path: Path) -> Repository:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    return Repository(str(db_path))


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    register_builtin_tools(reg, profiles={}, vram_provider=None, llama_status=lambda: "stopped")
    return reg


@pytest.fixture(autouse=True)
def clean_mcp_packs():
    """Keep the dynamic MCP pack registry isolated between tests.

    A test that connects an MCP server registers a ``mcp.<server_id>`` pack.
    The pack lives in a process-wide registry, so it is removed again after
    the test — otherwise the pack would leak into the next test's
    ``tools.list_packs`` assertions.
    """
    yield
    from backend.security.policy import get_mcp_tier_registry
    from backend.tools.packs import dynamic_packs

    for name in list(dynamic_packs()):
        unregister_dynamic_pack(name)
    get_mcp_tier_registry().clear()


@pytest.fixture(autouse=True)
def isolate_git_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Stop git discovery at pytest's tmp_path so ancestor .git dirs cannot leak."""
    ceiling = os.pathsep.join([str(tmp_path), str(tmp_path.parent)])
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", ceiling)
