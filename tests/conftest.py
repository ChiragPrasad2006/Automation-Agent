"""Shared pytest fixtures for the Phase 1 test suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.storage.db import init_db  # noqa: E402
from backend.storage.repository import Repository  # noqa: E402
from backend.tools.builtin_phase1 import register_builtin_tools  # noqa: E402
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
