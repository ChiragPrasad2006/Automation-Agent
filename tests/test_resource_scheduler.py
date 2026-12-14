"""Phase 6 — the priority GPU/Model resource scheduler.

Three properties are asserted:

* a waiting ``P1_INTERACTIVE`` request jumps ahead of a queued
  ``P3_SCHEDULED`` request;
* ``has_interactive_waiters()`` tells a background worker to yield;
* the VRAM guard defers a ``P3_SCHEDULED`` request when the simulated free
  VRAM is below the profile threshold.
"""

from __future__ import annotations

import asyncio

import pytest

from backend.providers.resource_scheduler import (
    Priority,
    ResourceDeferred,
    ResourceScheduler,
)


async def test_p1_interactive_jumps_ahead_of_a_queued_p3_scheduled() -> None:
    """A queued interactive request is served before a queued background one."""
    scheduler = ResourceScheduler(local_slots=1, cloud_slots=2)
    order: list[str] = []

    # Occupy the single local slot with a background job.
    held = await scheduler.acquire(Priority.P3_SCHEDULED, "background-holder", True)

    async def request(priority: Priority, label: str) -> None:
        waiter = await scheduler.acquire(priority, label, True)
        order.append(label)
        await scheduler.release(waiter)

    # Queue the background job first, then the interactive one.
    background = asyncio.create_task(request(Priority.P3_SCHEDULED, "background"))
    await asyncio.sleep(0)
    interactive = asyncio.create_task(request(Priority.P1_INTERACTIVE, "interactive"))
    await asyncio.sleep(0)

    # The interactive request is queued and waiting.
    assert scheduler.has_interactive_waiters() is True

    await scheduler.release(held)
    await asyncio.gather(background, interactive)

    # The interactive request was served first even though it queued later.
    assert order == ["interactive", "background"]
    assert scheduler.has_interactive_waiters() is False


async def test_has_interactive_waiters_signals_a_background_worker_to_yield() -> None:
    """A background worker can see that an interactive request is waiting."""
    scheduler = ResourceScheduler(local_slots=1)
    assert scheduler.has_interactive_waiters() is False

    held = await scheduler.acquire(Priority.P3_SCHEDULED, "holder", True)
    pending = asyncio.create_task(
        scheduler.acquire(Priority.P2_ACTIVE_APPROVED, "approved", True)
    )
    await asyncio.sleep(0)

    assert scheduler.has_interactive_waiters() is True

    await scheduler.release(held)
    waiter = await pending
    # Once granted it is no longer *waiting*.
    assert scheduler.has_interactive_waiters() is False
    await scheduler.release(waiter)


async def test_the_vram_guard_defers_p3_when_free_vram_is_below_the_threshold() -> None:
    """A background request is deferred (not failed) when VRAM is short."""
    scheduler = ResourceScheduler(
        local_slots=1,
        vram_threshold_mb=2048,
        free_vram_probe=lambda: 512,
    )

    with pytest.raises(ResourceDeferred) as excinfo:
        await scheduler.acquire(Priority.P3_SCHEDULED, "local", True)

    assert "512" in excinfo.value.reason
    # The queue is empty again — the deferred request did not hold a slot.
    assert scheduler.queue_depth() == 0
    assert scheduler.snapshot()["active_local"] == 0


async def test_an_interactive_request_is_never_deferred_by_the_vram_guard() -> None:
    """The guard only ever defers background requests."""
    scheduler = ResourceScheduler(
        local_slots=1,
        vram_threshold_mb=2048,
        free_vram_probe=lambda: 128,
    )

    waiter = await scheduler.acquire(Priority.P1_INTERACTIVE, "local", True)
    assert waiter.granted is True
    await scheduler.release(waiter)


async def test_cloud_requests_bypass_the_local_gpu_lock() -> None:
    """A cloud request runs even while the local GPU slot is taken."""
    scheduler = ResourceScheduler(local_slots=1, cloud_slots=2)

    held = await scheduler.acquire(Priority.P3_SCHEDULED, "local-holder", True)
    cloud = await scheduler.acquire(Priority.P3_SCHEDULED, "cloud", False)

    assert cloud.granted is True
    assert scheduler.snapshot()["active_cloud"] == 1

    await scheduler.release(cloud)
    await scheduler.release(held)


async def test_the_snapshot_reports_the_queue_depth_and_the_slots() -> None:
    """The scheduler status endpoint reads its numbers from the snapshot."""
    scheduler = ResourceScheduler(local_slots=1, cloud_slots=2)
    held = await scheduler.acquire(Priority.P1_INTERACTIVE, "local", True)

    snapshot = scheduler.snapshot()
    assert snapshot["active_local"] == 1
    assert snapshot["active_interactive"] == 1
    assert snapshot["active_background"] == 0
    assert snapshot["queue_depth"] == 0

    await scheduler.release(held)


async def test_cancelled_waiter_after_grant_does_not_leak_slot() -> None:
    """Cancelling a waiter right as release() grants it must not leak the slot."""
    scheduler = ResourceScheduler(local_slots=1)
    held = await scheduler.acquire(Priority.P1_INTERACTIVE, "holder", True)

    waiter_task = asyncio.create_task(
        scheduler.acquire(Priority.P3_SCHEDULED, "victim", True)
    )
    await asyncio.sleep(0)

    await scheduler.release(held)
    waiter_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter_task

    assert scheduler.snapshot()["active_local"] == 0
    assert scheduler.queue_depth() == 0
