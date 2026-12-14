# Phase 6 — Background Automation, Persistent Scheduler, Priority VRAM Queue & Git Worktree Isolation

Tracked checklist for the Phase 6 implementation. Phase 1–5 invariants are
preserved: `AgentState` stays JSON-serializable, capability packs stay
session-sticky, the `ContextBuilder` KV-cache prefix stays byte-stable, and
`frontend/` stays Tauri-ready (`base: './'`, centralised `src/config/env.ts`).

Scope guard: no LangGraph graphs, no LanceDB vector memory, no Windows
Credential Manager/DPAPI, no Tauri Rust bindings in this phase.

---

## 0. Housekeeping — DONE

- [x] Install `apscheduler>=3.10,<4.0` and `watchdog>=4.0` into `D:\MLops\.venv`
      (`apscheduler-3.11.3`, `watchdog-6.0.0`).
- [x] Add both dependencies to `requirements.txt` under a `# Phase 6` block.

## 1. Priority GPU/Model resource scheduler — DONE

- [x] `backend/providers/resource_scheduler.py` — `Priority` IntEnum
      (`P1_INTERACTIVE`/`P2_ACTIVE_APPROVED`/`P3_SCHEDULED`/`P4_MAINTENANCE`),
      async priority queue with preemption, `has_interactive_waiters()`,
      VRAM guard with an injectable free-VRAM probe (`ResourceDeferred`),
      cloud bypass with a configurable concurrency cap, `snapshot()`.
- [x] `backend/providers/gateway.py` — `ModelGateway.stream_chat(..., priority=)`
      acquires a slot for a local profile; the slot is always released.
- [x] `backend/core/orchestrator.py` — `start_run(..., priority=)`; interactive
      runs default to `P1_INTERACTIVE`, background runs use `P3_SCHEDULED`;
      a background run yields the GPU between agent steps when an interactive
      request is waiting.
- [x] `backend/config.py` — `AGENT_BACKGROUND_VRAM_THRESHOLD_MB` (default 2048).

## 2. Git worktree isolation — DONE

- [x] `backend/projects/git_manager.py` — `WorktreeInfo`, `create_worktree()`,
      `get_worktree_diff()` (tracked + staged + untracked), `remove_worktree()`,
      `list_worktrees()`; `.agent_worktrees/` is excluded through
      `.git/info/exclude` so the user's tracked `.gitignore` is untouched.

## 3. Persistent automation subsystem — DONE

- [x] `backend/automation/models.py` — `TriggerType`, `JobStatus`,
      `AutomationRunStatus`, `JobPermissions`, `AutomationJob`,
      `AutomationRunRecord`, `NotificationRecord`.
- [x] `backend/automation/worker.py` — isolated background session, a
      least-privilege `PermissionPolicy` per job, worktree isolation,
      timeout + retries with backoff, unattended-approval safety (the run
      pauses in `waiting_approval` and a notification is raised — Tier 2/3 is
      never auto-approved), artifact writer
      (`data/artifacts/auto_<run_id>.json`).
- [x] `backend/automation/scheduler.py` — `AutomationScheduler` on
      `AsyncIOScheduler`, SQLite hydration on boot, cron/interval/manual/
      file_watch triggers, debounced `watchdog` observer that honours the
      workspace guard's ignore/secret rules, the lifecycle methods
      (`start`/`shutdown`/`create_job`/`update_job`/`delete_job`/`pause_job`/
      `resume_job`/`trigger_now`/`cancel_run`), typed WebSocket events.

## 4. Automation tools & starter skill — DONE

- [x] `backend/tools/automation_tools.py` — `PACK_AUTOMATION` tools
      (Tier 0 read: `list_jobs`, `get_job_status`, `get_execution_history`,
      `get_artifacts`; Tier 2 approval-bound mutate: `create_job`,
      `pause_job`, `resume_job`, `cancel_job`).
- [x] `backend/tools/packs.py` — `PACK_AUTOMATION` in the canonical pack table
      + the pre-classifier keywords (`schedule`, `cron`, `nightly`,
      `background job`, `automate`, `watch folder`); a dynamic pack entry
      publishes it as *available* once the scheduler is wired.
- [x] `backend/security/policy.py` — the automation tool tiers; an unknown
      `automation.*` tool falls back to `TIER_EXECUTE`, never Tier 0.
- [x] `skills/global/scheduled-automation/SKILL.md`.

## 5. SQLite schema v5 & REST API — DONE

- [x] `backend/storage/db.py` — schema v5 tables `automation_jobs`,
      `automation_runs`, `notifications` (`SCHEMA_VERSION = 5`).
- [x] `backend/storage/repository.py` — the matching repository methods.
- [x] `backend/api/routes/automations.py` — the `/api/automations` surface.
- [x] `backend/api/deps.py` — `get_automation_scheduler`.
- [x] `backend/main.py` — the router is mounted; `start()`/`shutdown()` are
      wired into the FastAPI lifespan.

## 6. Frontend automations UI — DONE

- [x] `frontend/src/types.ts` — the automation types + the `automation.*`
      event types.
- [x] `frontend/src/services/apiClient.ts` — the automation REST calls.
- [x] `frontend/src/stores/agentStore.ts` — the automation state, the
      actions and the `automation.*` WS handlers.
- [x] `frontend/src/components/AutomationsPanel.tsx` — jobs list, new-job
      form, expandable run history, diff/artifact viewer, notification strip.
- [x] `frontend/src/components/Sidebar.tsx` — the Automations nav item with
      the unread badge; `frontend/src/App.tsx` — the new view.
- [x] `frontend/src/styles.css` — the Automations styles.

## 7. Tests — DONE

- [x] `tests/test_resource_scheduler.py` — 6 tests: the P1 preemption, the
      `has_interactive_waiters()` yield signal, the VRAM guard deferral, the
      interactive exemption, the cloud bypass and the snapshot.
- [x] `tests/test_git_worktrees.py` — 7 tests: the worktree + branch, the
      untouched main working tree, the diff (tracked + untracked), the clean
      removal, the branch deletion and the non-repository refusal.
- [x] `tests/test_automation_scheduler_and_api.py` — 10 tests: the job CRUD,
      pause/resume, patch, the 404s, the scheduler status, the SQLite
      rehydration, the end-to-end `run-now` (artifact + notification), the
      unattended Tier 2 pause and the tool pack registration.

## 8. Final steps — DONE

- [x] `README.md` — the Phase 6 section (background jobs, the priority VRAM
      queue, the git worktrees, the notifications), the layout and the API
      reference.
- [x] `D:\MLops\.venv\Scripts\python.exe -m py_compile` on all new/modified
      `.py` files — clean.
- [x] `cd frontend && npx tsc --noEmit` — clean.
- [x] `PHASE6_TODO.md` marked complete with the created/modified file list.
- [x] The Phase 1–5 regression subset was re-run and is green
      (403 pre-existing tests still pass; 426 in total with the 23 new
      Phase 6 tests).  One Phase 3 assertion was updated because the
      canonical pack table legitimately grew by one pack.

---

## Created / Modified Files (Phase 6)

Created:
- `backend/providers/resource_scheduler.py`
- `backend/automation/__init__.py`
- `backend/automation/models.py`
- `backend/automation/worker.py`
- `backend/automation/scheduler.py`
- `backend/tools/automation_tools.py`
- `backend/api/routes/automations.py`
- `frontend/src/components/AutomationsPanel.tsx`
- `skills/global/scheduled-automation/SKILL.md`
- `tests/test_resource_scheduler.py`
- `tests/test_git_worktrees.py`
- `tests/test_automation_scheduler_and_api.py`
- `PHASE6_TODO.md`

Modified:
- `requirements.txt`
- `backend/main.py`
- `backend/config.py`
- `backend/api/deps.py`
- `backend/core/events.py`
- `backend/core/orchestrator.py`
- `backend/providers/gateway.py`
- `backend/projects/git_manager.py`
- `backend/security/policy.py`
- `backend/storage/db.py`
- `backend/storage/repository.py`
- `backend/tools/context.py`
- `backend/tools/packs.py`
- `frontend/src/types.ts`
- `frontend/src/services/apiClient.ts`
- `frontend/src/stores/agentStore.ts`
- `frontend/src/components/Sidebar.tsx`
- `frontend/src/App.tsx`
- `frontend/src/styles.css`
- `README.md`
- `tests/test_phase3_api.py` (the pack-table assertion grew by one pack)

---

## Status: CLOSED / COMPLETE

Final verification (run with `D:\MLops\.venv\Scripts\python.exe`, no external
`PYTHONPATH`):
- `tests/test_resource_scheduler.py tests/test_git_worktrees.py
  tests/test_automation_scheduler_and_api.py` — **23 passed**.
- `python -m pytest tests/ -q` — **426 passed** (403 pre-existing Phase 1–5
  tests still green; one Phase 3 assertion updated: the canonical pack table
  legitimately grew by the `automation` pack).
- `probe_phase3_context.py` (the Phase 3 context-engineering probe) —
  every invariant holds, including the byte-identical KV prefix.
- `ruff check backend/ tests/ scripts/ --select F,E9` — `All checks passed!`.
- `python -m py_compile` on all new/modified `.py` files — clean.
- `cd frontend && npx tsc --noEmit` — clean.
