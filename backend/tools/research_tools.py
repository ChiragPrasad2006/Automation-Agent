"""Bounded, untrusted EvidenceLens results from a dedicated child process."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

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
    "EXA_API_KEY",
    "TAVILY_API_KEY",
)
SETUP = (
    "Set RESEARCH_AGENT_PATH to a Research-Agent checkout and RESEARCH_AGENT_PYTHON "
    "to its Python interpreter with EvidenceLens dependencies installed."
)
UNTRUSTED = {"untrusted_external_data": True}


class VerifyClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    claim: str = Field(min_length=1, max_length=2000)
    max_sources: int = Field(default=5, ge=1, le=5)


class DeepBrief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=2000)
    depth: Literal["quick", "standard", "deep"] = "standard"


def compact_report(
    report: dict[str, Any], artifact_id: str, limit: int
) -> dict[str, Any]:
    """Keep verified primary URLs distinct from secondary and dropped claims."""
    judge = (report.get("judge_result") or {}).get("verdict") or {}
    gate = report.get("gate_result") or {}
    fast = (report.get("fast_result") or {}).get("brief")
    sources = list(report.get("primary_sources") or [])
    findings = report.get("key_findings") or []
    findings = [findings] if isinstance(findings, str) else list(findings)
    if judge.get("winning_side_summary"):
        findings.insert(0, judge["winning_side_summary"])
    for brief in (fast, gate.get("pro_brief"), gate.get("con_brief")):
        for claim in (brief or {}).get("verified_claims", []):
            if claim.get("source_tier") == "TIER_1_PRIMARY" and claim.get("source_url"):
                sources.append(claim["source_url"])
            if claim.get("claim_text"):
                findings.append(claim["claim_text"])
        if not findings and (brief or {}).get("strongest_point"):
            findings.append(brief["strongest_point"])
    confidence = judge.get("confidence", report.get("confidence"))
    verdict = (
        judge.get("outcome") or report.get("verdict") or ("FAST" if fast else "UNKNOWN")
    )
    result = {
        **UNTRUSTED,
        "artifact_id": artifact_id,
        "verdict": str(verdict)[:100],
        "confidence": confidence
        if isinstance(confidence, (float, int)) and 0 <= confidence <= 1
        else None,
        "primary_sources": list(dict.fromkeys(str(url) for url in sources if url))[
            :limit
        ],
        "key_findings": [str(item)[:500] for item in findings[:5]],
    }
    # Enforce the limit on the actual serialized envelope, including JSON escapes.
    while len(json.dumps(result)) >= 4000:
        findings, sources = result["key_findings"], result["primary_sources"]
        if len(findings) > 1:
            findings.pop()
        elif sources:
            sources.pop()
        else:
            findings[0] = findings[0][: len(findings[0]) // 2]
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

    async def verify_claim(self, claim: str, max_sources: int = 5) -> dict[str, Any]:
        return await self._run(
            "Verify this claim against primary sources: " + claim,
            "standard",
            max_sources,
        )

    async def deep_brief(self, topic: str, depth: str = "standard") -> dict[str, Any]:
        return await self._run(topic, depth, 5)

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
                    {**report, **UNTRUSTED}, ensure_ascii=False, allow_nan=False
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
