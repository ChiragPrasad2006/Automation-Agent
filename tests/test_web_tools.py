"""Phase 8 — Native web search and SSRF-guarded fetch tests."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.security.policy import TIER_READ, PermissionManager
from backend.tools.packs import PACK_WEB, classify_prompt, pack_for_tool
from backend.tools.registry import ToolRegistry
from backend.tools.web_tools import (
    SSRFError,
    WebFetchCache,
    register_web_tools,
    validate_fetch_url,
    web_fetch,
    web_search,
)


async def test_web_search_returns_structured_untrusted_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_ddgs(query: str, max_results: int) -> list[dict[str, str]]:
        assert query == "python tree sitter"
        assert max_results == 3
        return [
            {
                "title": "Tree-sitter Docs",
                "url": "https://tree-sitter.github.io/",
                "snippet": "Incremental parsing library",
            }
        ]

    monkeypatch.setattr("backend.tools.web_tools._ddgs_text_search", fake_ddgs)
    result = await web_search("python tree sitter", max_results=3)

    assert result["untrusted_external_data"] is True
    assert result["count"] == 1
    assert result["results"] == [
        {
            "title": "Tree-sitter Docs",
            "url": "https://tree-sitter.github.io/",
            "snippet": "Incremental parsing library",
        }
    ]


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:8000/api/health",
        "http://localhost:8080/",
        "http://sub.localhost/test",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/admin",
        "http://172.16.0.5/internal",
        "http://192.168.1.10/",
        "http://[::1]:8000/",
        "file:///C:/Windows/System32/drivers/etc/hosts",
        "ftp://example.com/resource",
    ],
)
def test_ssrf_guard_blocks_internal_and_non_http_urls(blocked_url: str) -> None:
    with pytest.raises(SSRFError):
        validate_fetch_url(blocked_url)


def test_ssrf_guard_blocks_hostname_resolving_to_private_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.10.0.4", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(SSRFError):
        validate_fetch_url("https://internal.corp.example/secret")


async def test_web_fetch_extracts_html_and_uses_ttl_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        html = (
            "<html><head><title>Example Docs</title>"
            "<style>.hidden{display:none}</style></head>"
            "<body><nav>Home | Menu</nav>"
            "<script>alert('xss')</script>"
            "<main><h1>Hello World</h1><p>Useful documentation text.</p></main>"
            "</body></html>"
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=html,
        )

    transport = httpx.MockTransport(handler)
    cache = WebFetchCache(ttl_seconds=900, db_path=tmp_path / "web_cache.db")

    first = await web_fetch(
        "https://example.com/docs",
        max_chars=12000,
        cache=cache,
        client_factory=lambda: httpx.AsyncClient(transport=transport),
    )
    assert first["cached"] is False
    assert first["untrusted_external_data"] is True
    assert first["title"] == "Example Docs"
    assert "Useful documentation text." in first["content"]
    assert "alert('xss')" not in first["content"]
    assert "Home | Menu" not in first["content"]
    assert calls == 1

    # Second call hits in-memory TTL cache without network I/O.
    second = await web_fetch(
        "https://example.com/docs",
        max_chars=12000,
        cache=cache,
        client_factory=lambda: httpx.AsyncClient(transport=transport),
    )
    assert second["cached"] is True
    assert second["untrusted_external_data"] is True
    assert second["content"] == first["content"]
    assert calls == 1

    # Fresh WebFetchCache instance reads from SQLite TTL cache.
    reopened = WebFetchCache(ttl_seconds=900, db_path=tmp_path / "web_cache.db")
    third = await web_fetch(
        "https://example.com/docs",
        max_chars=12000,
        cache=reopened,
        client_factory=lambda: httpx.AsyncClient(transport=transport),
    )
    assert third["cached"] is True
    assert calls == 1


async def test_web_fetch_blocks_redirect_to_loopback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/api/health"})

    transport = httpx.MockTransport(handler)
    cache = WebFetchCache(ttl_seconds=900, db_path=tmp_path / "redirect_cache.db")
    with pytest.raises(SSRFError):
        await web_fetch(
            "https://example.com/redir",
            cache=cache,
            client_factory=lambda: httpx.AsyncClient(
                transport=transport, follow_redirects=False
            ),
        )


def test_web_pack_classification_and_tier_registration() -> None:
    registry = ToolRegistry()
    register_web_tools(registry)
    assert pack_for_tool("web.search") == PACK_WEB
    assert pack_for_tool("web.fetch") == PACK_WEB
    assert registry.require("web.search").pack == PACK_WEB
    assert registry.require("web.fetch").pack == PACK_WEB

    policy = PermissionManager().resolve()
    assert policy.tier_of("web.search") == TIER_READ
    assert policy.tier_of("web.fetch") == TIER_READ

    assert PACK_WEB in classify_prompt("please search the web for FastAPI lifespan")
    assert PACK_WEB in classify_prompt("fetch url https://example.com/guide")
