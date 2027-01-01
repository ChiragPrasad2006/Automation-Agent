"""Phase 6 — the priority GPU/Model resource scheduler.

The scheduler protects an interactive coding session from background VRAM
contention on a small GPU (8 GB on this host):

* four priority levels (``P1_INTERACTIVE`` … ``P4_MAINTENANCE``);
* an async priority queue — a waiting ``P1``/``P2`` request jumps ahead of a
  queued ``P3``/``P4`` request;
* a VRAM guard — a background local slot is only granted when enough VRAM is
  free (and no interactive run currently holds the GPU);
* cloud providers bypass the local GPU lock but still respect a configurable
  concurrency cap.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable
from pathlib import Path

import psutil

from backend.config import ModelProfile

logger = logging.getLogger(__name__)


class Priority(IntEnum):
    """The four scheduling priorities (lower value == served first)."""

    P1_INTERACTIVE = 1
    P2_ACTIVE_APPROVED = 2
    P3_SCHEDULED = 3
    P4_MAINTENANCE = 4


#: The priorities that must never wait behind a background job.
INTERACTIVE_PRIORITIES: frozenset[Priority] = frozenset(
    {Priority.P1_INTERACTIVE, Priority.P2_ACTIVE_APPROVED}
)

#: The priorities that are deferred when the VRAM guard trips.
BACKGROUND_PRIORITIES: frozenset[Priority] = frozenset(
    {Priority.P3_SCHEDULED, Priority.P4_MAINTENANCE}
)


class ResourceDeferred(Exception):
    """Raised when a local slot is refused because the VRAM guard tripped.

    The caller (the automation worker) records the run as ``deferred``
    instead of failing it — a temporary VRAM shortage is not an error.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(order=True)
class _Waiter:
    """One queued request.  Ordered by ``(priority, sequence)``."""

    priority: Priority
    sequence: int
    profile_id: str = field(compare=False, default="")
    is_local: bool = field(compare=False, default=True)
    granted: bool = field(compare=False, default=False)
    cancelled: bool = field(compare=False, default=False)
    future: asyncio.Future[None] | None = field(compare=False, default=None, repr=False)


class ResourceScheduler:
    """A priority-aware gate in front of the local (and cloud) model slots.

    The local GPU lock is a single slot by default — one llama.cpp inference
    at a time — and background requests additionally have to pass the VRAM
    guard.  Cloud requests bypass the GPU lock entirely but share a
    concurrency cap so a burst of background jobs cannot flood a provider.
    """

    def __init__(
        self,
        *,
        local_slots: int = 1,
        cloud_slots: int = 4,
        vram_threshold_mb: int = 2048,
        free_vram_probe: Callable[[], int | None] | None = None,
        free_ram_probe: Callable[[], int | None] | None = None,
        swap_used_probe: Callable[[], int | None] | None = None,
    ) -> None:
        self.local_slots = max(1, int(local_slots))
        self.cloud_slots = max(1, int(cloud_slots))
        self.vram_threshold_mb = int(vram_threshold_mb)
        self._free_vram_probe = free_vram_probe
        self._free_ram_probe = free_ram_probe or (lambda: psutil.virtual_memory().available // 2**20)
        self._swap_used_probe = swap_used_probe or (lambda: psutil.swap_memory().used // 2**20)
        self._waiters: list[_Waiter] = []
        self._sequence = 0
        self._local_active = 0
        self._cloud_active = 0
        self._interactive_active = 0
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ probes
    def free_vram_mb(self) -> int | None:
        """The free VRAM in MB, or ``None`` when it cannot be determined."""
        if self._free_vram_probe is None:
            return None
        try:
            value = self._free_vram_probe()
        except Exception as exc:  # noqa: BLE001 - a broken probe must not crash a run
            logger.debug("VRAM probe failed: %s", exc)
            return None
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def free_ram_mb(self) -> int | None:
        try:
            return int(self._free_ram_probe())
        except Exception as exc:
            logger.debug("RAM probe failed: %s", exc)
            return None

    def swap_used_mb(self) -> int | None:
        try:
            return int(self._swap_used_probe())
        except Exception as exc:
            logger.debug("Swap probe failed: %s", exc)
            return None

    def require_capacity(self, profile: ModelProfile, *, resident: bool = False) -> None:
        """Fail closed on unknown telemetry for explicitly memory-guarded profiles."""
        if not (profile.min_free_ram_mb or profile.min_free_vram_mb):
            return
        ram, vram = self.free_ram_mb(), self.free_vram_mb()
        # A loaded model already owns its weights. Keep operating headroom
        # without charging the entire allocation again on each generation.
        ram_floor = min(profile.resident_min_free_ram_mb or 1024, profile.min_free_ram_mb)
        headroom = min(1024, profile.resident_min_free_ram_mb or 1024)
        for name, free, minimum in (
            ("RAM", ram, ram_floor if resident else profile.min_free_ram_mb),
            ("VRAM", vram, min(256, profile.min_free_vram_mb) if resident else profile.min_free_vram_mb),
        ):
            if minimum and (free is None or free < minimum):
                raise ResourceDeferred(f"{profile.id}: {free} MB free {name}, need {minimum} MB")
        if not resident and profile.no_mmap and profile.model_path and ram is not None and vram is not None:
            model = Path(profile.model_path)
            if model.is_file() and model.stat().st_size > (ram + vram - headroom) * 2**20:
                raise ResourceDeferred(f"{profile.id}: GGUF plus headroom exceeds free RAM and VRAM")

    def check_swap_growth(self, profile: ModelProfile, baseline_swap_mb: int | None) -> None:
        """Guard NVMe endurance by aborting only on rapid post-load swap growth."""
        limit = profile.max_post_load_swap_growth_mb
        if not limit or baseline_swap_mb is None:
            return
        current = self.swap_used_mb()
        if current is not None and (current - baseline_swap_mb) > limit:
            raise ResourceDeferred(
                f"{profile.id}: post-load swap grew +{current - baseline_swap_mb} MB (limit {limit} MB)"
            )

    def _vram_allows(self, priority: Priority) -> tuple[bool, str]:
        """Whether a background request may take a local slot right now."""
        if priority not in BACKGROUND_PRIORITIES:
            return True, ""
        if self._interactive_active > 0:
            return False, "an interactive run currently holds the GPU"
        free = self.free_vram_mb()
        if free is None:
            # No telemetry available — do not block the queue on a guess.
            return True, ""
        if free < self.vram_threshold_mb:
            return False, (
                f"only {free} MB of VRAM free, "
                f"{self.vram_threshold_mb} MB required for a background run"
            )
        return True, ""

    # ------------------------------------------------------------------ state
    def has_interactive_waiters(self) -> bool:
        """``True`` when an interactive request is queued and waiting.

        Background workers poll this between agent steps and yield the GPU
        when it turns ``True``.
        """
        return any(
            (not waiter.granted)
            and (not waiter.cancelled)
            and waiter.priority in INTERACTIVE_PRIORITIES
            for waiter in self._waiters
        )

    def active_interactive(self) -> int:
        """The number of interactive slots currently held."""
        return self._interactive_active

    def active_background(self) -> int:
        """The number of background slots currently held."""
        return max(0, self._local_active - self._interactive_active)

    def queue_depth(self) -> int:
        """The number of requests waiting for a slot."""
        return len([w for w in self._waiters if not w.cancelled and not w.granted])

    def snapshot(self) -> dict[str, Any]:
        """The status payload exposed by ``GET /api/automations/scheduler/status``."""
        return {
            "local_slots": self.local_slots,
            "cloud_slots": self.cloud_slots,
            "active_local": self._local_active,
            "active_interactive": self._interactive_active,
            "active_background": self.active_background(),
            "active_cloud": self._cloud_active,
            "queue_depth": self.queue_depth(),
            "has_interactive_waiters": self.has_interactive_waiters(),
            "vram_threshold_mb": self.vram_threshold_mb,
            "free_vram_mb": self.free_vram_mb(),
            "free_ram_mb": self.free_ram_mb(),
        }

    # ----------------------------------------------------------------- acquire
    async def acquire(
        self,
        priority: Priority | int,
        profile_id: str = "",
        is_local: bool = True,
    ) -> _Waiter:
        """Acquire a model slot.

        Returns the granted waiter.  The caller must call
        :meth:`release` when the inference is finished.

        Raises :class:`ResourceDeferred` when a background local request
        cannot be granted because the VRAM guard tripped.
        """
        level = Priority(int(priority))
        future = asyncio.get_running_loop().create_future()
        waiter = _Waiter(
            priority=level,
            sequence=self._next_sequence(),
            profile_id=str(profile_id or ""),
            is_local=bool(is_local),
            future=future,
        )

        async with self._lock:
            self._waiters.append(waiter)
            self._waiters.sort()
            self._pump()

        try:
            await future
        except asyncio.CancelledError:
            async with self._lock:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                # If _pump() already granted this waiter before CancelledError woke us,
                # release the slot immediately so it cannot leak.
                if waiter.granted:
                    waiter.granted = False
                    if waiter.is_local:
                        self._local_active = max(0, self._local_active - 1)
                        if waiter.priority in INTERACTIVE_PRIORITIES:
                            self._interactive_active = max(0, self._interactive_active - 1)
                    else:
                        self._cloud_active = max(0, self._cloud_active - 1)
                waiter.cancelled = True
                self._pump()
            raise
        return waiter

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    async def release(self, waiter: _Waiter) -> None:
        """Release a slot previously returned by :meth:`acquire`."""
        async with self._lock:
            if waiter.granted:
                waiter.granted = False
                if waiter.is_local:
                    self._local_active = max(0, self._local_active - 1)
                    if waiter.priority in INTERACTIVE_PRIORITIES:
                        self._interactive_active = max(0, self._interactive_active - 1)
                else:
                    self._cloud_active = max(0, self._cloud_active - 1)
            waiter.cancelled = True
            self._pump()

    def _pump(self) -> None:
        """Grant slots to the highest-priority waiters that may take one."""
        # Cloud requests never touch the local GPU lock.
        for waiter in list(self._waiters):
            if waiter.cancelled or waiter.granted:
                continue
            if waiter.is_local:
                continue
            if self._cloud_active >= self.cloud_slots:
                break
            self._waiters.remove(waiter)
            waiter.granted = True
            self._cloud_active += 1
            if waiter.future is not None and not waiter.future.done():
                waiter.future.set_result(None)

        for waiter in list(self._waiters):
            if waiter.cancelled or waiter.granted:
                continue
            if not waiter.is_local:
                continue
            if self._local_active >= self.local_slots:
                break
            allowed, reason = self._vram_allows(waiter.priority)
            if not allowed:
                # Defer this background request instead of blocking the queue.
                self._waiters.remove(waiter)
                waiter.cancelled = True
                if waiter.future is not None and not waiter.future.done():
                    waiter.future.set_exception(ResourceDeferred(reason))
                continue
            self._waiters.remove(waiter)
            waiter.granted = True
            self._local_active += 1
            if waiter.priority in INTERACTIVE_PRIORITIES:
                self._interactive_active += 1
            if waiter.future is not None and not waiter.future.done():
                waiter.future.set_result(None)

    # ------------------------------------------------------------------ helpers
    def pending_priorities(self) -> list[Priority]:
        """The priorities of the queued requests (diagnostics/tests)."""
        return [waiter.priority for waiter in self._waiters if not waiter.cancelled]

    def __repr__(self) -> str:  # pragma: no cover - diagnostics
        return (
            f"<ResourceScheduler local={self._local_active}/{self.local_slots} "
            f"cloud={self._cloud_active}/{self.cloud_slots} "
            f"queued={self.queue_depth()}>"
        )


def build_free_vram_probe(vram: Any) -> Callable[[], int | None]:
    """Build a free-VRAM probe from the existing NVML telemetry helper.

    ``vram`` is a :class:`backend.providers.gateway.VramTelemetry` instance
    (or anything exposing a ``snapshot()`` mapping with a ``free_mb`` key).
    The probe returns ``None`` when NVML is unavailable so the guard never
    blocks a queue on missing telemetry.
    """
    def probe() -> int | None:
        try:
            snapshot = vram.snapshot()
        except Exception as exc:  # noqa: BLE001 - telemetry must never crash a run
            logger.debug("VRAM snapshot failed: %s", exc)
            return None
        if not isinstance(snapshot, dict) or not snapshot.get("available"):
            return None
        gpus = snapshot.get("gpus") or []
        free = (gpus[0] if gpus else snapshot).get("free_mb")
        try:
            return int(free)
        except (TypeError, ValueError):
            return None

    return probe


__all__ = [
    "BACKGROUND_PRIORITIES",
    "INTERACTIVE_PRIORITIES",
    "Priority",
    "ResourceDeferred",
    "ResourceScheduler",
    "build_free_vram_probe",
]
