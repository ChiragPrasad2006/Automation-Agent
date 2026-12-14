# Phase 5 — Isolated Windows Desktop Control Service

Tracked checklist for the Phase 5 implementation. Phase 1–4 invariants are
preserved: `AgentState` stays JSON-serializable, capability packs stay
session-sticky, the `ContextBuilder` KV-cache prefix stays byte-stable, and
`frontend/` stays Tauri-ready (`base: './'`, centralised `src/config/env.ts`).

Scope guard: no APScheduler, no LangGraph graphs, no LanceDB memory, no Tauri
Rust bindings in this phase.

---

## 0. Housekeeping — DONE

- [x] Install `ruff`, `pywinauto`, `pyautogui`, `mss`, `pillow`, and `mcp` into
      `D:\MLops\.venv` (since `.venv\Scripts\python.exe` points to a missing
      `D:\ai-studio\.cache\uv-python` interpreter).
- [x] Add the five Phase 5 dependencies to `requirements.txt` under a
      `# Phase 5 - isolated Windows desktop control service` block.
- [x] Refresh `graphify-out` — superseded / ditched per user instruction
      (`graphify-out/` removed and added to `.gitignore`).
- [x] Fix the `.env`-leak test failure
      (`tests/test_api.py::test_create_app_with_custom_settings_loads_custom_profiles`).

---

## 1. Standalone local desktop controller (`desktop_controller/`) — DONE

- [x] `desktop_controller/models.py` — Pydantic schemas for windows, UI
      elements, actions, screenshots and verification snapshots.
- [x] `desktop_controller/driver.py` — `DesktopDriver` ABC +
      `WindowsDesktopDriver` (pywinauto UIA + Win32 `ctypes` for enumeration,
      focus and the semantic UI tree; `pyautogui` with `FAILSAFE = True` for
      coordinate fallbacks, typing and key chords; `mss` + Pillow for PNG
      captures under `data/artifacts/screen_<id>.png`).
      Tree pruning: depth cap, max 120 nodes, visible + enabled only,
      fields `name` / `control_type` / `automation_id` / `bbox` / `enabled`.
      No raw base64 in tool text output.
- [x] `desktop_controller/driver.py` — `DryRunDesktopDriver`: deterministic
      in-memory mock, enabled by `DESKTOP_DRY_RUN=1`, never touches the real
      mouse or keyboard.
- [x] `desktop_controller/kill_switch.py` — atomic `killed: bool`, checked
      before every mutating action (`423 Locked` / `EmergencyStopped` until
      an explicit reset) + optional `RegisterHotKey` listener for
      `Ctrl+Alt+F12` that degrades gracefully in headless/test mode.
- [x] `desktop_controller/server.py` — FastAPI app bound to `127.0.0.1`
      only, default port 8082, configurable.
      Auth guard: `Authorization: Bearer <DESKTOP_IPC_TOKEN>` on every
      endpoint except `/health`.
      Endpoints: `/health`, `/status`, `/emergency-stop`,
      `/reset-kill-switch`, `/windows`, `/windows/active`, `/windows/focus`,
      `/ui-tree`, `/screenshot`, `/action/click-element`, `/action/type-text`,
      `/action/press-keys`, `/action/mouse`, `/wait-for-state`.
      Post-action verification: every mutating action waits `settle_ms`
      (default 250) and returns `{ok, action, active_window, ui_summary,
      screenshot_artifact?}`.

## 2. Backend supervisor & client (`backend/desktop/`) — DONE

- [x] `backend/desktop/manager.py` — `DesktopControllerManager` supervises
      `desktop_controller/server.py` as a child process through
      `WindowsJobObject` (the one shared implementation in
      `backend/execution/win_job.py` — no duplicate ctypes).
      Disabled by default at boot; fresh `secrets.token_urlsafe(32)` token
      per boot passed via a scrubbed env; `/health` polling; clean
      termination on `stop()` and on FastAPI lifespan shutdown.
      Emits `desktop.status` events (`stopped` | `starting` | `running` |
      `killed` | `error`).
- [x] `backend/desktop/client.py` — async `httpx` client with the per-boot
      bearer token and strict timeouts.

## 3. Unified desktop tool pack — DONE

- [x] `backend/tools/desktop_tools.py` — register the 13 `desktop.*` tools under
      `PACK_DESKTOP = "desktop"`.
      Tier 0 (auto): `desktop.list_windows`, `desktop.get_active_window`,
      `desktop.get_ui_elements`, `desktop.capture_screen`,
      `desktop.wait_for_state`.
      Tier 2 (approval): `desktop.focus_window`, `desktop.click_element`,
      `desktop.type_text`, `desktop.press_keys`, `desktop.click_mouse`,
      `desktop.move_mouse`, `desktop.scroll_mouse`, `desktop.drag_mouse`.
- [x] `backend/tools/packs.py` — `PACK_DESKTOP` definition + deterministic
      pre-classifier keywords that only activate while the controller is
      `running`.
- [x] Pre-approval previews attached to the `WAITING_APPROVAL` payload:
      `action`, `target_window`, selector **or** `(x, y)`, `text` / `keys`.
- [x] Safety gate: a stopped or killed controller returns a clear structured
      error instead of crashing the run.
- [x] `backend/security/policy.py` — desktop tiers reach the permission
      manager (an unknown `desktop.*` tool falls back to `TIER_EXECUTE`,
      never to Tier 0).

## 4. Starter desktop skill — DONE

- [x] `skills/global/windows-desktop-automation/SKILL.md` — inspect first,
      prefer semantic over coordinate actions, verify with `wait_for_state` /
      the post-action snapshot, never touch admin/UAC or credential prompts
      without explicit confirmation.

## 5. Backend API routes — DONE

- [x] `backend/api/routes/desktop.py` mounted at `/api/desktop`:
      `GET /status`, `POST /start`, `POST /stop`, `POST /emergency-stop`,
      `POST /reset-kill-switch`.
- [x] `backend/main.py` — include the router, create the manager, stop it in
      the lifespan `finally` block.
- [x] `backend/api/deps.py` — `get_desktop_manager` accessor.

## 6. Frontend — DONE

- [x] `frontend/src/types.ts` — desktop status types + the
      `desktop.status` event type.
- [x] `frontend/src/services/apiClient.ts` — the five desktop REST calls.
- [x] `frontend/src/stores/agentStore.ts` — desktop state, actions and
      `desktop.status` WS handling.
- [x] `frontend/src/components/HeaderBar.tsx` — `Desktop: Off` / `On` /
      `KILLED` pill, one-click toggle, red **STOP** button while running.
- [x] `frontend/src/components/ApprovalCard.tsx` — `Desktop Action` badge +
      structured preview (target window, selector or coordinates, keys/text).
- [x] `frontend/src/styles.css` — the new badge / pill / STOP styles.

## 7. Tests (`DESKTOP_DRY_RUN=1` everywhere) — DONE

- [x] `tests/test_desktop_controller.py` — bearer-token enforcement,
      `DryRunDesktopDriver` endpoints + post-action verification payload,
      kill-switch trip/reset, `DesktopControllerManager` real subprocess
      launch, `/health` polling, Job Object cleanup and clean `stop()`.
- [x] `tests/test_desktop_tools_and_api.py` — `/api/desktop` status / start /
      emergency-stop / stop, the tools registered under `PACK_DESKTOP`, Tier 0
      vs Tier 2 policy enforcement, and the Orchestrator
      `WAITING_APPROVAL` pause/resume for `desktop.click_element` with the
      structured preview persisted in `AgentState`.

## 8. Final steps — DONE

- [x] `README.md` — concise Phase 5 section (starting the isolated
      controller, `Ctrl+Alt+F12` emergency stop, semantic vs coordinate
      actions).
- [x] `D:\MLops\.venv\Scripts\python.exe -m py_compile` on all new/modified `.py` files.
- [x] `cd frontend && npx tsc --noEmit` + `npm run build`.
- [x] `PHASE5_TODO.md` marked complete.

## Created / Modified Files (Phase 5)

Created:
- `desktop_controller/__init__.py`
- `desktop_controller/models.py`
- `desktop_controller/kill_switch.py`
- `desktop_controller/driver.py`
- `desktop_controller/server.py`
- `backend/desktop/__init__.py`
- `backend/desktop/client.py`
- `backend/desktop/manager.py`
- `backend/tools/desktop_tools.py`
- `backend/api/routes/desktop.py`
- `skills/global/windows-desktop-automation/SKILL.md`
- `tests/test_desktop_controller.py`
- `tests/test_desktop_tools_and_api.py`

Modified:
- `backend/config.py`
- `backend/core/events.py`
- `backend/api/deps.py`
- `backend/tools/packs.py`
- `backend/security/policy.py`
- `backend/main.py`
- `frontend/src/types.ts`
- `frontend/src/services/apiClient.ts`
- `frontend/src/stores/agentStore.ts`
- `frontend/src/components/HeaderBar.tsx`
- `frontend/src/components/ApprovalCard.tsx`
- `frontend/src/styles.css`
- `requirements.txt`
- `README.md`
- `AGENTS.md`
- `PHASE5_TODO.md`
- `scripts/run_dev_with_mock_provider.py`
- `scripts/verify_e2e_flow.py`
- `scripts/verify_job_object.py`
- `tests/conftest.py`
- `tests/test_mcp_manager.py`

---

## Status: CLOSED / COMPLETE

Final verification (all run with `D:\MLops\.venv\Scripts\python.exe`, no manual `GIT_CEILING_DIRECTORIES` or external `PYTHONPATH`):
- Stale repo `.venv/` removed; standardized docs and scripts on `D:\MLops\.venv\Scripts\python.exe`.
- `tests/conftest.py::isolate_git_ceiling` isolates `tmp_path` from ancestor `.git` directories (`tests/test_git_checkpoints.py`: 9 passed).
- `D:\MLops\.venv\Scripts\ruff.exe check backend/ desktop_controller/ tests/ scripts/ --select F,E9` — `All checks passed!`
- `D:\MLops\.venv\Scripts\python.exe -m pytest tests/ -q` — `403 passed in 96.04s` (0 failed).
- `cd frontend && npx tsc --noEmit && npm run build` — clean (`57 modules transformed`, built in `1.38s`).
