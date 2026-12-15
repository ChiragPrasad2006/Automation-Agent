"""Native web search and SSRF-guarded web fetch tools (Phase 8).

Registered under sticky capability pack ``PACK_WEB = "web"`` at Tier 0 (Read).
Every output carries ``untrusted_external_data: True`` so downstream layers
treat fetched web content strictly as untrusted data, never instructions.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from backend.tools.packs import PACK_WEB
from backend.tools.registry import TIER_AUTO, ToolRegistry

WEB_TOOL_NAMES: tuple[str, ...] = (
    "web.search",
    "web.fetch",
)

DEFAULT_CACHE_TTL_SECONDS = 15 * 60.0
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_USER_AGENT = "Automation-Agent/1.0 (+local-first)"
_WHITESPACE_LINES_RE = re.compile(r"\n{3,}")


class SSRFError(ValueError):
    """Raised when a URL targets a forbidden scheme or internal network address."""


class WebSearchArgs(BaseModel):
    query: str = Field(min_length=1, description="Search query string")
    max_results: int = Field(
        default=5, ge=1, le=20, description="Maximum number of search results to return"
    )


class WebFetchArgs(BaseModel):
    url: str = Field(min_length=1, description="HTTP or HTTPS URL to fetch")
    max_chars: int = Field(
        default=12000,
        ge=100,
        le=100000,
        description="Maximum number of extracted text characters to return",
    )


# ----------------------------------------------------------------- SSRF guard
def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if ``ip`` is loopback, link-local, private, or otherwise non-public."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if _is_blocked_ip(ip.ipv4_mapped):
            return True
    return bool(
        ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_fetch_url(url: str) -> str:
    """Validate that ``url`` is public HTTP(S) and resolves only to public IPs."""
    raw = str(url or "").strip()
    if not raw:
        raise SSRFError("URL must not be empty")

    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SSRFError(f"Unsupported URL scheme {parsed.scheme!r}; only http/https allowed")

    hostname = (parsed.hostname or "").strip().rstrip(".").lower()
    if not hostname:
        raise SSRFError("URL is missing a hostname")
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise SSRFError(f"Blocked loopback hostname: {hostname!r}")

    # Fast-path IP literals before calling DNS so offline/literal probes fail immediately.
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_blocked_ip(literal_ip):
            raise SSRFError(f"Blocked non-public IP address: {literal_ip}")
        return raw

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"Could not resolve hostname {hostname!r}: {exc}") from exc

    resolved_ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ips.append(ipaddress.ip_address(ip_str))
        except ValueError:
            continue

    if not resolved_ips:
        raise SSRFError(f"Hostname {hostname!r} resolved to no IP addresses")
    for ip in resolved_ips:
        if _is_blocked_ip(ip):
            raise SSRFError(f"Blocked non-public resolved IP {ip} for {hostname!r}")
    return raw


# ------------------------------------------------------------------ TTL cache
class WebFetchCache:
    """Thread-safe in-memory + optional SQLite TTL cache for fetched pages."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        db_path: Path | str | None = None,
    ) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.db_path = Path(db_path) if db_path is not None else None
        self._lock = threading.Lock()
        self._memory: dict[str, tuple[float, str, str]] = {}
        if self.db_path is not None:
            self._init_db()

    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS web_fetch_cache (
                    url TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, url: str, *, now: float | None = None) -> tuple[str, str] | None:
        ts = time.time() if now is None else now
        with self._lock:
            mem = self._memory.get(url)
            if mem is not None:
                expires_at, title, content = mem
                if expires_at > ts:
                    return title, content
                self._memory.pop(url, None)

            if self.db_path is not None:
                with self._connect() as conn:
                    row = conn.execute(
                        "SELECT title, content, expires_at FROM web_fetch_cache WHERE url = ?",
                        (url,),
                    ).fetchone()
                    if row is not None:
                        title, content, expires_at = str(row[0]), str(row[1]), float(row[2])
                        if expires_at > ts:
                            self._memory[url] = (expires_at, title, content)
                            return title, content
                        conn.execute("DELETE FROM web_fetch_cache WHERE url = ?", (url,))
                        conn.commit()
        return None

    def set(
        self,
        url: str,
        title: str,
        content: str,
        *,
        now: float | None = None,
    ) -> None:
        ts = time.time() if now is None else now
        expires_at = ts + self.ttl_seconds
        with self._lock:
            self._memory[url] = (expires_at, title, content)
            if self.db_path is not None:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO web_fetch_cache (url, title, content, expires_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(url) DO UPDATE SET
                            title = excluded.title,
                            content = excluded.content,
                            expires_at = excluded.expires_at
                        """,
                        (url, title, content, expires_at),
                    )
                    conn.commit()

    def clear(self) -> None:
        with self._lock:
            self._memory.clear()
            if self.db_path is not None and self.db_path.exists():
                with self._connect() as conn:
                    conn.execute("DELETE FROM web_fetch_cache")
                    conn.commit()


_DEFAULT_CACHE: WebFetchCache | None = None


def configure_web_cache(
    *,
    ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    db_path: Path | str | None = None,
) -> WebFetchCache:
    """Configure and return the process-wide web fetch cache."""
    global _DEFAULT_CACHE
    _DEFAULT_CACHE = WebFetchCache(ttl_seconds=ttl_seconds, db_path=db_path)
    return _DEFAULT_CACHE


def get_web_cache() -> WebFetchCache:
    """Return the process-wide web fetch cache (creating an in-memory one on demand)."""
    global _DEFAULT_CACHE
    if _DEFAULT_CACHE is None:
        _DEFAULT_CACHE = WebFetchCache()
    return _DEFAULT_CACHE


# ------------------------------------------------------------ HTML extraction
def extract_text_from_html(html: str) -> tuple[str, str]:
    """Extract page title and clean text, stripping script/style/nav/noscript."""
    soup = BeautifulSoup(html or "", "html.parser")
    title = ""
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split()).strip()
    for tag in soup(["script", "style", "nav", "noscript"]):
        tag.decompose()
    raw_text = soup.get_text(separator="\n")
    lines = [" ".join(line.split()) for line in raw_text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    cleaned = _WHITESPACE_LINES_RE.sub("\n\n", cleaned).strip()
    return title, cleaned


def _extract_response_content(body: str, content_type: str) -> tuple[str, str]:
    ctype = (content_type or "").lower()
    if "html" in ctype or (not ctype and "<html" in body[:500].lower()):
        return extract_text_from_html(body)
    return "", body.strip()


# ---------------------------------------------------------------------- tools
def _ddgs_text_search(query: str, max_results: int) -> list[dict[str, str]]:
    from ddgs import DDGS

    raw = DDGS().text(query, max_results=max_results) or []
    results: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "title": str(item.get("title") or "").strip(),
                "url": str(item.get("href") or item.get("url") or "").strip(),
                "snippet": str(item.get("body") or item.get("snippet") or "").strip(),
            }
        )
    return results


async def web_search(query: str, max_results: int = 5) -> dict[str, Any]:
    """Search the web using DuckDuckGo (``ddgs``) and return structured results."""
    results = await asyncio.to_thread(_ddgs_text_search, query, int(max_results))
    return {
        "query": query,
        "results": results[:max_results],
        "count": len(results[:max_results]),
        "untrusted_external_data": True,
    }


async def web_fetch(
    url: str,
    max_chars: int = 12000,
    *,
    cache: WebFetchCache | None = None,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> dict[str, Any]:
    """Fetch an external URL with SSRF protection, HTML stripping, and TTL cache."""
    current_url = await asyncio.to_thread(validate_fetch_url, url)
    active_cache = cache or get_web_cache()

    cached_hit = active_cache.get(current_url)
    if cached_hit is not None:
        title, full_text = cached_hit
        sliced = full_text[:max_chars]
        return {
            "url": current_url,
            "title": title,
            "content": sliced,
            "truncated": len(full_text) > max_chars,
            "cached": True,
            "untrusted_external_data": True,
        }

    def _default_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=DEFAULT_TIMEOUT_SECONDS,
            follow_redirects=False,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        )

    factory = client_factory or _default_client
    async with factory() as client:
        for _hop in range(MAX_REDIRECTS + 1):
            response = await client.get(current_url)
            if response.is_redirect and "location" in response.headers:
                next_url = urljoin(current_url, response.headers["location"])
                current_url = await asyncio.to_thread(validate_fetch_url, next_url)
                continue
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            title, full_text = _extract_response_content(response.text, content_type)
            active_cache.set(url.strip(), title, full_text)
            if current_url != url.strip():
                active_cache.set(current_url, title, full_text)
            sliced = full_text[:max_chars]
            return {
                "url": current_url,
                "title": title,
                "content": sliced,
                "truncated": len(full_text) > max_chars,
                "cached": False,
                "untrusted_external_data": True,
            }

    raise SSRFError(f"Too many redirects fetching {url!r}")


def register_web_tools(
    registry: ToolRegistry,
    *,
    cache_db_path: Path | str | None = None,
) -> ToolRegistry:
    """Register ``web.search`` and ``web.fetch`` under ``PACK_WEB`` (Tier 0)."""
    if cache_db_path is not None:
        configure_web_cache(db_path=cache_db_path)

    registry.register(
        name="web.search",
        description=(
            "Search the public web for up-to-date information or documentation. "
            "Returns [{title, url, snippet}] tagged as untrusted external data."
        ),
        args_model=WebSearchArgs,
        handler=web_search,
        tier=TIER_AUTO,
        tags=["web", "read", "search"],
        pack=PACK_WEB,
    )
    registry.register(
        name="web.fetch",
        description=(
            "Fetch and extract clean text from an HTTP/HTTPS URL (strips scripts, "
            "styles and nav; SSRF-guarded; 15-minute TTL cache)."
        ),
        args_model=WebFetchArgs,
        handler=web_fetch,
        tier=TIER_AUTO,
        tags=["web", "read", "fetch"],
        pack=PACK_WEB,
    )
    return registry


__all__ = [
    "DEFAULT_CACHE_TTL_SECONDS",
    "SSRFError",
    "WEB_TOOL_NAMES",
    "WebFetchArgs",
    "WebFetchCache",
    "WebSearchArgs",
    "configure_web_cache",
    "extract_text_from_html",
    "get_web_cache",
    "register_web_tools",
    "validate_fetch_url",
    "web_fetch",
    "web_search",
]
