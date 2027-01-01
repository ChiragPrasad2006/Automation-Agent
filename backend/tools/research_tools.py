"""Bounded, untrusted EvidenceLens results from a dedicated child process."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from backend.config import Settings
from backend.core.state import new_id
from backend.execution.command_runner import CommandRunner
from backend.providers.privacy import SecretRedactor
from backend.security.secrets import WindowsSecretStore
from backend.tools.packs import PACK_RESEARCH
from backend.tools.registry import TIER_AUTO, ToolRegistry

PROVIDER_KEYS = (
    "NVIDIA_NIM_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "EXA_API_KEY",
    "TAVILY_API_KEY",
)
SETUP = (
    "Set RESEARCH_AGENT_PATH to a Research-Agent checkout and RESEARCH_AGENT_PYTHON "
    "to its Python interpreter with EvidenceLens dependencies installed."
)
UNTRUSTED = {"untrusted_external_data": True}

_ARTIFACT_ID_RE = re.compile(r"^research_[A-Za-z0-9_-]{1,64}$")
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_PEP_RE = re.compile(r"\bPEP[\s-]?(\d{1,5})\b", re.IGNORECASE)
_RFC_RE = re.compile(r"\bRFC[\s-]?(\d{1,5})\b", re.IGNORECASE)
_META_ERROR_RE = re.compile(
    r"UnsafeURLError|returned status for this invocation|HTTPStatusError|"
    r"Traceback|Could not resolve hostname|page_not_fetched|tool_call|"
    r"evidencelens\.pages\.dev|"
    r"no primary evidence could be fetched|due to tool failure",
    re.IGNORECASE,
)

ResearchDepth = Literal["fast", "quick", "standard", "deep"]


def normalize_depth(depth: str) -> str:
    """Map CLI/UI 'fast' alias onto EvidenceLens ResearchMode.QUICK."""
    value = str(depth or "standard").strip().lower()
    if value == "fast":
        return "quick"
    if value in {"quick", "standard", "deep"}:
        return value
    raise ValueError(f"Unsupported research depth: {depth!r}")


def _domain_of(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _source_detail(item: Any) -> dict[str, str] | None:
    if isinstance(item, dict):
        url = str(item.get("url") or item.get("source_url") or "").strip()
        if not url:
            return None
        title = str(item.get("title") or "").strip() or _domain_of(url) or url
        domain = str(item.get("domain") or "").strip() or _domain_of(url)
        return {"title": title[:200], "url": url, "domain": domain[:120]}
    url = str(item or "").strip()
    if not url:
        return None
    domain = _domain_of(url)
    return {"title": domain or url[:120], "url": url, "domain": domain[:120]}


def _find_unverified_citations(
    strongest_point: str, primary_sources: list[str]
) -> list[str]:
    """Flag URLs, PEPs, or RFCs mentioned in strongest_point absent from primary_sources."""
    if not strongest_point:
        return []
    normalized_sources = [str(u).rstrip("/.,;:").lower() for u in primary_sources]
    unverified: list[str] = []

    def _source_matches_url(candidate: str) -> bool:
        norm = candidate.rstrip("/.,;:").lower()
        return any(src == norm or src.startswith(norm) or norm.startswith(src) for src in normalized_sources)

    for match in _URL_RE.finditer(strongest_point):
        url = match.group(0).rstrip(".,;:)")
        if not _source_matches_url(url) and url not in unverified:
            unverified.append(url)

    for match in _PEP_RE.finditer(strongest_point):
        num = match.group(1)
        label = f"PEP {num}"
        padded = num.zfill(4)
        if not any(
            f"pep-{padded}" in src
            or f"pep-{num}" in src
            or f"pep{padded}" in src
            or f"pep{num}" in src
            for src in normalized_sources
        ):
            if label not in unverified:
                unverified.append(label)

    for match in _RFC_RE.finditer(strongest_point):
        num = match.group(1)
        label = f"RFC {num}"
        if not any(
            f"rfc{num}" in src or f"rfc-{num}" in src for src in normalized_sources
        ):
            if label not in unverified:
                unverified.append(label)

    return unverified


class VerifyClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    claim: str = Field(min_length=1, max_length=2000)
    max_sources: int = Field(default=5, ge=1, le=5)
    depth: ResearchDepth = "standard"


class DeepBrief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=2000)
    depth: ResearchDepth = "standard"


def compact_report(
    report: dict[str, Any], artifact_id: str, limit: int
) -> dict[str, Any]:
    """Keep verified primary URLs distinct from secondary and dropped claims."""
    judge = (report.get("judge_result") or {}).get("verdict") or {}
    gate = report.get("gate_result") or {}
    fast = (report.get("fast_result") or {}).get("brief")
    raw_sources = list(report.get("primary_sources") or [])
    sources: list[str] = []
    source_details: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _add_source(item: Any) -> None:
        detail = _source_detail(item)
        if detail and detail["url"] not in seen_urls:
            seen_urls.add(detail["url"])
            sources.append(detail["url"])
            source_details.append(detail)

    for item in raw_sources:
        _add_source(item)

    findings = report.get("key_findings") or []
    findings = [findings] if isinstance(findings, str) else list(findings)
    if judge.get("winning_side_summary"):
        findings.insert(0, judge["winning_side_summary"])

    claims: list[dict[str, Any]] = []
    caveats: list[str] = []
    strongest_point = str(report.get("strongest_point") or "").strip()

    for brief in (fast, gate.get("pro_brief"), gate.get("con_brief")):
        if not brief:
            continue
        if not strongest_point and brief.get("strongest_point"):
            strongest_point = str(brief["strongest_point"]).strip()
        for lim in brief.get("acknowledged_limitations") or []:
            text = str(lim).strip()
            if text and text not in caveats:
                caveats.append(text[:300])
        for claim in brief.get("verified_claims") or []:
            url = str(claim.get("source_url") or "").strip()
            if claim.get("source_tier") == "TIER_1_PRIMARY" and url:
                _add_source(
                    {
                        "url": url,
                        "title": claim.get("source_title") or claim.get("title") or "",
                    }
                )
            claim_text = str(claim.get("claim_text") or "").strip()
            if claim_text:
                findings.append(claim_text)
                claims.append(
                    {
                        "claim": claim_text[:300],
                        "verdict": str(
                            claim.get("verdict")
                            or (
                                "VERIFIED"
                                if claim.get("quote_verified")
                                else "SUPPORTED"
                            )
                        )[:40],
                        "confidence": (
                            claim["confidence"]
                            if isinstance(claim.get("confidence"), (int, float))
                            and 0 <= claim["confidence"] <= 1
                            else None
                        ),
                        "source_urls": [url] if url else [],
                    }
                )
        if (
            not findings
            and brief.get("strongest_point")
            and not _META_ERROR_RE.search(str(brief["strongest_point"]))
        ):
            findings.append(brief["strongest_point"])

    for gap in judge.get("open_gaps") or []:
        text = str(gap).strip()
        if text and text not in caveats:
            caveats.append(text[:300])

    if isinstance(report.get("claims"), list) and not claims:
        for item in report["claims"][:5]:
            if isinstance(item, dict):
                claims.append(
                    {
                        "claim": str(item.get("claim") or item.get("claim_text") or "")[:300],
                        "verdict": str(item.get("verdict") or "UNKNOWN")[:40],
                        "confidence": (
                            item["confidence"]
                            if isinstance(item.get("confidence"), (int, float))
                            and 0 <= item["confidence"] <= 1
                            else None
                        ),
                        "source_urls": [
                            str(u) for u in (item.get("source_urls") or []) if u
                        ][:3],
                    }
                )
    if isinstance(report.get("caveats"), list):
        for item in report["caveats"]:
            text = str(item).strip()
            if text and text not in caveats:
                caveats.append(text[:300])

    confidence = judge.get("confidence", report.get("confidence"))
    verdict = (
        judge.get("outcome") or report.get("verdict") or ("FAST" if fast else "UNKNOWN")
    )
    unverified = _find_unverified_citations(strongest_point, sources)

    result: dict[str, Any] = {
        **UNTRUSTED,
        "artifact_id": artifact_id,
        "verdict": str(verdict)[:100],
        "confidence": confidence
        if isinstance(confidence, (float, int)) and 0 <= confidence <= 1
        else None,
        "primary_sources": sources[:limit],
        "primary_source_details": source_details[:limit],
        "key_findings": [str(item)[:500] for item in findings[:5]],
        "claims": claims[:5],
        "strongest_point": strongest_point[:500],
        "caveats": caveats[:5],
        "unverified_citations": unverified[:10],
    }
    # Enforce the limit on the actual serialized envelope, including JSON escapes.
    while len(json.dumps(result)) >= 4000:
        if result["claims"]:
            result["claims"].pop()
        elif result["caveats"]:
            result["caveats"].pop()
        elif result["primary_source_details"]:
            result["primary_source_details"].pop()
        elif result["strongest_point"]:
            result["strongest_point"] = ""
        elif result["unverified_citations"]:
            result["unverified_citations"].pop()
        elif len(result["key_findings"]) > 1:
            result["key_findings"].pop()
        elif result["primary_sources"]:
            result["primary_sources"].pop()
        elif result["key_findings"]:
            result["key_findings"][0] = result["key_findings"][0][
                : len(result["key_findings"][0]) // 2
            ]
        else:
            break
    return result


def _read_allowlisted_dotenv(dotenv_path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    """Read only explicitly allowlisted provider keys from a checkout .env file."""
    found: dict[str, str] = {}
    if not dotenv_path.is_file() or dotenv_path.is_symlink():
        return found
    allowed = set(keys)
    try:
        for raw in dotenv_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            name = key.strip()
            if name not in allowed:
                continue
            cleaned = value.strip().strip('"').strip("'")
            if cleaned and not (cleaned.startswith("[") and cleaned.endswith("]")):
                found[name] = cleaned
    except OSError:
        return {}
    return found


class ResearchTools:
    def __init__(
        self,
        settings: Settings,
        store: WindowsSecretStore,
        redactor: SecretRedactor,
        artifact_dir: Path,
    ) -> None:
        self.settings = settings
        self.store = store
        self.redactor = redactor
        self.artifact_dir = artifact_dir

    async def verify_claim(
        self, claim: str, max_sources: int = 5, depth: str = "standard"
    ) -> dict[str, Any]:
        return await self._run(
            "Verify this claim against primary sources: " + claim,
            normalize_depth(depth),
            max_sources,
        )

    async def deep_brief(self, topic: str, depth: str = "standard") -> dict[str, Any]:
        return await self._run(topic, normalize_depth(depth), 5)

    def _safe_artifact_path(self, artifact_id: str) -> Path:
        if not _ARTIFACT_ID_RE.fullmatch(str(artifact_id or "")):
            raise ValueError("Invalid research artifact ID")
        root = self.artifact_dir.resolve()
        candidate = (root / f"{artifact_id}.json").resolve()
        if os.path.commonpath([str(root), str(candidate)]) != str(root):
            raise ValueError("Research artifact path escapes artifact directory")
        return candidate

    def list_reports(self, limit: int = 50) -> list[dict[str, Any]]:
        """List persisted research_*.json artifacts (metadata only, redacted)."""
        if not self.artifact_dir.is_dir():
            return []
        files = sorted(
            (
                p
                for p in self.artifact_dir.glob("research_*.json")
                if p.is_file() and not p.is_symlink() and _ARTIFACT_ID_RE.fullmatch(p.stem)
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[: max(1, min(limit, 200))]
        entries: list[dict[str, Any]] = []
        for path in files:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                brief = compact_report(raw, path.stem, 5)
                stat = path.stat()
                entries.append(
                    self.redactor.redact_value(
                        {
                            "artifact_id": path.stem,
                            "verdict": brief["verdict"],
                            "confidence": brief["confidence"],
                            "primary_source_count": len(brief["primary_sources"]),
                            "unverified_citations": brief["unverified_citations"],
                            "created_at": datetime.fromtimestamp(
                                stat.st_mtime, tz=timezone.utc
                            ).isoformat(),
                            **UNTRUSTED,
                        }
                    )
                )
            except (OSError, ValueError, TypeError):
                continue
        return entries

    def get_report(self, artifact_id: str) -> dict[str, Any]:
        """Read a single persisted research report safely and redact secrets."""
        path = self._safe_artifact_path(artifact_id)
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError(f"Unknown research report: {artifact_id}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Invalid research report payload")
        report = self.redactor.redact_value(raw)
        brief = compact_report(report, artifact_id, 5)
        return {
            **report,
            "artifact_id": artifact_id,
            "summary": brief,
            **UNTRUSTED,
        }

    async def _run(self, query: str, depth: str, limit: int) -> dict[str, Any]:
        path = self.settings.research_agent_path.strip()
        if not path or path.startswith("["):
            return {**UNTRUSTED, "error": SETUP}
        root = Path(path).expanduser().resolve()
        python = Path(
            self.settings.research_agent_python or sys.executable
        ).expanduser()
        if not python.is_file() or not root.is_dir():
            return {**UNTRUSTED, "error": SETUP}
        if (root / "src/evidencelens/pipeline.py").is_file():
            args = [str(Path(__file__).with_name("evidencelens_entry.py")), str(root)]
        elif (root / "research_agent.py").is_file():
            # Alternate checkout protocol: stdin JSON request, stdout JSON report.
            args = [str(root / "research_agent.py")]
        else:
            return {**UNTRUSTED, "error": SETUP}
        checkout_env = _read_allowlisted_dotenv(root / ".env", PROVIDER_KEYS)
        env = {
            key: self.store.resolve(
                key,
                getattr(self.settings, key.lower(), "")
                or os.getenv(key, "")
                or checkout_env.get(key, ""),
            )
            for key in PROVIDER_KEYS
        }
        self.redactor.register_secrets(env.values())
        request = {
            "query": self.redactor.redact_text(query),
            "depth": depth,
            "max_sources": limit,
        }
        try:
            # Isolate .env discovery and temporary command logs from both repositories.
            with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
                work = Path(directory)
                result = await CommandRunner(
                    work, max_inline_bytes=8 * 1024**2
                ).run_async(
                    [str(python.resolve()), "-I", *args],
                    cwd=work,
                    timeout=300,
                    env_overrides={k: v for k, v in env.items() if v},
                    allow_secrets=True,
                    stdin_text=json.dumps(request),
                )
                if result.timed_out:
                    return {
                        **UNTRUSTED,
                        "error": "EvidenceLens timed out after 300 seconds.",
                    }
                if not result.ok:
                    return {
                        **UNTRUSTED,
                        "error": f"EvidenceLens exited with {result.exit_code}. "
                        "Check its dependencies and provider keys in the vault.",
                    }
                output = work / "report.json"
                if output.exists():
                    if output.is_symlink() or output.stat().st_size > 8 * 1024**2:
                        raise ValueError("Invalid report size or path")
                    raw = output.read_text(encoding="utf-8")
                else:
                    raw = result.stdout
                report = self.redactor.redact_value(json.loads(raw))
                if not isinstance(report, dict) or not any(
                    key in report
                    for key in (
                        "verdict",
                        "judge_result",
                        "fast_result",
                        "key_findings",
                    )
                ):
                    raise ValueError("Missing research output")
                artifact_id = new_id("research")
                brief = compact_report(report, artifact_id, limit)
                self.artifact_dir.mkdir(parents=True, exist_ok=True)
                payload = json.dumps(
                    {
                        **report,
                        "unverified_citations": brief["unverified_citations"],
                        **UNTRUSTED,
                    },
                    ensure_ascii=False,
                    allow_nan=False,
                )
                with (self.artifact_dir / f"{artifact_id}.json").open("xb") as f:
                    f.write(payload.encode("utf-8"))
                return brief
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            return {
                **UNTRUSTED,
                "error": "Could not read an EvidenceLens JSON report. " + SETUP,
            }


def register_research_tools(registry: ToolRegistry, tools: ResearchTools) -> None:
    registry.register(
        "research.verify_claim",
        "Check a claim against primary sources using EvidenceLens.",
        VerifyClaim,
        tools.verify_claim,
        tier=TIER_AUTO,
        permission_tier=0,
        pack=PACK_RESEARCH,
    )
    registry.register(
        "research.deep_brief",
        "Research a topic with EvidenceLens and return a cited brief.",
        DeepBrief,
        tools.deep_brief,
        tier=TIER_AUTO,
        permission_tier=0,
        pack=PACK_RESEARCH,
    )
