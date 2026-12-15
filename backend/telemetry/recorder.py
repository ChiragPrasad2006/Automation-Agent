"""The per-run telemetry recorder (Phase 7).

Every run writes one row to the ``telemetry_runs`` table: the model profile
that served it, the workflow mode, the timings, the token counts, the tool
calls and the peak VRAM.  The rows feed ``GET /api/telemetry/summary``.

The token counts come from the **real** provider counts when the provider
reports them, and from the context builder's estimator otherwise.  The
estimator is the same dependency-free heuristic the context preview uses, so
there is exactly one token accounting in the codebase.
"""

from __future__ import annotations

import logging
from typing import Any, Sequence

from backend.core.context_builder import estimate_tokens
from backend.storage.repository import Repository

logger = logging.getLogger(__name__)


def estimate_message_tokens(content: str) -> int:
    """The estimated token count of a text (the context builder's rule)."""
    return estimate_tokens(content or "")


class TelemetryRecorder:
    """Records the telemetry rows and aggregates them."""

    def __init__(self, repository: Repository) -> None:
        self.repository = repository

    # ------------------------------------------------------------------ write
    async def record(
        self,
        *,
        run_id: str,
        profile_id: str = "",
        provider: str = "",
        workflow_mode: str = "single",
        ttft_ms: int = 0,
        tokens_per_sec: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        tool_calls: int = 0,
        peak_vram_mb: int = 0,
        status: str = "completed",
    ) -> dict[str, Any]:
        """Write one telemetry row."""
        row = await self.repository.create_telemetry_run(
            {
                "run_id": str(run_id),
                "profile_id": str(profile_id),
                "provider": str(provider),
                "workflow_mode": str(workflow_mode),
                "ttft_ms": int(ttft_ms),
                "tokens_per_sec": float(tokens_per_sec),
                "prompt_tokens": int(prompt_tokens),
                "completion_tokens": int(completion_tokens),
                "tool_calls": int(tool_calls),
                "peak_vram_mb": int(peak_vram_mb),
                "status": str(status),
            }
        )
        return row

    async def record_run(
        self,
        state: Any,
        *,
        provider: str = "",
        ttft_ms: int = 0,
        tokens_per_sec: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        tool_calls: int = 0,
        peak_vram_mb: int = 0,
    ) -> dict[str, Any]:
        """Write the telemetry row of one finished agent run.

        The status is the agent run's own status, so a failed run is visible
        in the summary's success rate.  It is lower-cased, so it matches the
        values the telemetry rows are queried with.
        """
        status = getattr(getattr(state, "status", None), "value", "") or "completed"
        try:
            return await self.record(
                run_id=str(getattr(state, "run_id", "")),
                profile_id=str(getattr(state, "profile_id", "")),
                provider=provider,
                workflow_mode=str(getattr(state, "workflow_mode", "single")),
                ttft_ms=ttft_ms,
                tokens_per_sec=tokens_per_sec,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                tool_calls=tool_calls,
                peak_vram_mb=peak_vram_mb,
                status=status.lower(),
            )
        except Exception as exc:  # noqa: BLE001 - telemetry must never break a run
            logger.warning("Could not record the telemetry of a run: %s", exc)
            return {}

    # ------------------------------------------------------------------- read
    async def summary(self, *, current_vram_mb: int = 0) -> dict[str, Any]:
        """The per-profile aggregates of the recorded runs."""
        rows = await self.repository.list_telemetry_runs(limit=1000)
        return summarize_rows(rows, current_vram_mb=current_vram_mb)


def summarize_rows(
    rows: Sequence[dict[str, Any]], *, current_vram_mb: int = 0
) -> dict[str, Any]:
    """Aggregate the telemetry rows per profile.

    The aggregation is a pure function of the rows, so the same rows always
    produce the same summary.
    """
    profiles: dict[str, dict[str, Any]] = {}
    for row in rows:
        profile_id = str(row.get("profile_id") or "unknown")
        entry = profiles.setdefault(
            profile_id,
            {
                "profile_id": profile_id,
                "provider": str(row.get("provider") or ""),
                "runs": 0,
                "successes": 0,
                "failures": 0,
                "ttft_ms_total": 0,
                "tokens_per_sec_total": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "tool_calls": 0,
                "peak_vram_mb": 0,
                "workflow_modes": set(),
            },
        )
        entry["runs"] += 1
        status = str(row.get("status") or "")
        if status.lower() in {"completed", "success", "ok"}:
            entry["successes"] += 1
        else:
            entry["failures"] += 1
        entry["ttft_ms_total"] += int(row.get("ttft_ms") or 0)
        entry["tokens_per_sec_total"] += float(row.get("tokens_per_sec") or 0.0)
        entry["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
        entry["completion_tokens"] += int(row.get("completion_tokens") or 0)
        entry["tool_calls"] += int(row.get("tool_calls") or 0)
        entry["peak_vram_mb"] = max(
            int(entry["peak_vram_mb"]), int(row.get("peak_vram_mb") or 0)
        )
        mode = str(row.get("workflow_mode") or "")
        if mode:
            entry["workflow_modes"].add(mode)
        if not entry["provider"]:
            entry["provider"] = str(row.get("provider") or "")

    summaries: list[dict[str, Any]] = []
    for profile_id in sorted(profiles):
        entry = profiles[profile_id]
        runs = int(entry["runs"])
        summaries.append(
            {
                "profile_id": profile_id,
                "provider": entry["provider"],
                "runs": runs,
                "successes": entry["successes"],
                "failures": entry["failures"],
                "success_rate": round(entry["successes"] / runs, 4) if runs else 0.0,
                "avg_ttft_ms": round(entry["ttft_ms_total"] / runs, 2) if runs else 0.0,
                "avg_tokens_per_sec": (
                    round(entry["tokens_per_sec_total"] / runs, 2) if runs else 0.0
                ),
                "prompt_tokens": entry["prompt_tokens"],
                "completion_tokens": entry["completion_tokens"],
                "total_tokens": entry["prompt_tokens"] + entry["completion_tokens"],
                "tool_calls": entry["tool_calls"],
                "peak_vram_mb": entry["peak_vram_mb"],
                "workflow_modes": sorted(entry["workflow_modes"]),
            }
        )

    total_runs = sum(item["runs"] for item in summaries)
    total_successes = sum(item["successes"] for item in summaries)
    return {
        "profiles": summaries,
        "count": len(summaries),
        "total_runs": total_runs,
        "total_successes": total_successes,
        "success_rate": (
            round(total_successes / total_runs, 4) if total_runs else 0.0
        ),
        "total_prompt_tokens": sum(item["prompt_tokens"] for item in summaries),
        "total_completion_tokens": sum(
            item["completion_tokens"] for item in summaries
        ),
        "current_vram_mb": int(current_vram_mb),
    }


def provider_for_profile(profiles: dict[str, Any], profile_id: str) -> str:
    """The provider kind of a model profile (``llama``, ``gemini``, ...)."""
    profile = profiles.get(str(profile_id))
    if profile is None:
        return ""
    kind = getattr(profile, "kind", None)
    value = getattr(kind, "value", kind)
    return str(value or "")


__all__ = [
    "TelemetryRecorder",
    "estimate_message_tokens",
    "provider_for_profile",
    "summarize_rows",
]
