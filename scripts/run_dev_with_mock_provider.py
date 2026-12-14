"""Runs the backend with a scripted Phase 2 provider so the UI can be exercised live.

Turn 1: read a file from the active project (tier 0).
Turn 2: propose a search/replace edit (tier 1) -> pauses with a unified diff.
Turn 3: propose a test run (tier 2) -> pauses with the command.
Turn 4: final summary.

Run with:  D:\\MLops\\.venv\\Scripts\\python.exe scripts\\run_dev_with_mock_provider.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import AsyncIterator

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from backend.core.state import ToolCall  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.providers.base import ChatRequest, DeltaType, ModelProvider, ProviderDelta  # noqa: E402


class ScriptedProvider(ModelProvider):
    """Drives the Phase 2 read -> edit -> test flow."""

    name = "scripted"

    def __init__(self) -> None:
        self.calls = 0

    async def stream_chat(self, request: ChatRequest) -> AsyncIterator[ProviderDelta]:
        self.calls += 1
        if self.calls == 1:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(
                    id="c1", name="filesystem.read_file", arguments={"path": "demo_app.py"}
                ),
            )
        elif self.calls == 2:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(
                    id="c2",
                    name="filesystem.edit_file",
                    arguments={
                        "path": "demo_app.py",
                        "edits": [
                            {"search": "    return a - b", "replace": "    return a + b"},
                        ],
                    },
                ),
            )
        elif self.calls == 3:
            yield ProviderDelta(
                type=DeltaType.TOOL_CALL,
                tool_call=ToolCall(
                    id="c3", name="tests.run", arguments={"target": "test_demo_app.py"}
                ),
            )
        else:
            for chunk in ("I found the bug, ", "fixed it, ", "and the tests pass."):
                yield ProviderDelta(type=DeltaType.TEXT, text=chunk)
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


def main() -> None:
    import uvicorn

    app = create_app()
    provider = ScriptedProvider()

    # A custom lifespan replaces on_event("startup"), so wrap the lifespan.
    original_lifespan = app.router.lifespan_context

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        async with original_lifespan(app) as state:
            gateway = app.state.gateway
            for profile_id in gateway.profiles:
                gateway.router._providers[profile_id] = provider
            yield state

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
