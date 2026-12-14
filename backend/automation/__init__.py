"""The Phase 6 automation subsystem.

* :mod:`backend.automation.models` — the persisted job/run/notification models
* :mod:`backend.automation.worker` — the background run executor
* :mod:`backend.automation.scheduler` — the persistent APScheduler wrapper
"""

from __future__ import annotations

__all__ = ["models", "scheduler", "worker"]
