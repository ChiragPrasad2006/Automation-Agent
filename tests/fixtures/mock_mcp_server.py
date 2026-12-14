"""A tiny standalone MCP server used by the Phase 4 tests.

It speaks the real MCP protocol over ``stdio`` using the official ``mcp``
SDK, so the tests exercise the *actual* client code path — no network, no
``npx`` and no external dependency.

Two tools are exposed:

``echo_text(text: str)``          returns the text it was given
``add_numbers(a: int, b: int)``    returns the sum of the two numbers

Run it directly with::

    .\\.venv\\Scripts\\python.exe tests/fixtures/mock_mcp_server.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make the repository importable when the file is executed as a script.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mcp.server.mcpserver import MCPServer  # noqa: E402

server = MCPServer(name="mock-test", version="1.0.0")


@server.tool(name="echo_text", description="Echo the given text back to the caller.")
def echo_text(text: str) -> str:
    """Return the text unchanged."""
    return text


@server.tool(name="add_numbers", description="Add two integers and return the sum.")
def add_numbers(a: int, b: int) -> int:
    """Return ``a + b``."""
    return int(a) + int(b)


def main() -> None:
    """Serve the tools over stdio until the parent closes the pipe."""
    import asyncio

    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
