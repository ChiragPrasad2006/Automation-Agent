# Phase 7 — LangGraph Multi-Agent Delegation, Persistent Project Memory, Windows DPAPI Secrets, Telemetry & Tauri Desktop Shell

Status: **complete**. 460 tests pass (432 from Phase 1–6 + 28 Phase 7 tests).
`npx tsc --noEmit` and `npm run build` are clean; `ruff check --select F,E9` is clean.

## Step 0 — Phase 6 polish

- [x] Post-resume hook: approving/rejecting a paused `waiting_approval` background run
      in Chat updates the parent `automation_runs` row (`completed` / `failed` /
      `cancelled`) and refreshes its artifact.
      — `backend/automation/worker.py` (`sync_resumed_run`), `backend/core/orchestrator.py`
      (`_sync_background_run`, called from `approve()` / `reject()`).
- [x] `POST /api/automations/runs/{run_id}/cleanup-worktree` removes a preserved
      `.agent_worktrees/` directory and optionally the `agent/auto/<job>/<run>` branch.
      — `backend/api/routes/automations.py`, `backend/storage/repository.py`
      (`find_automation_run_by_session`).

## 1 — Dependencies

- [x] `langgraph>=0.2` added to `requirements.txt` (installed: 1.2.25).

## 2 — LangGraph multi-agent specialist workflows

- [x] `config/agents.yaml` — the `researcher` / `coder` / `reviewer` / `desktop`
      specialists with `profile_id`, `allowed_packs` and `system_role_prompt`.
- [x] `backend/agents/models.py` — `AgentProfile`, `WorkflowMode`, `SpecialistResult`,
      `SpecialistStatus`, `WorkflowRunState`.
- [x] `backend/agents/registry.py` — the YAML defaults plus the persisted overrides.
- [x] `backend/agents/graph.py` — the real `StateGraph`
      (`plan -> delegate_research -> delegate_code -> delegate_review -> synthesize`).
      Every node delegates through the **existing** orchestrator gateway / registry /
      policy, so the redaction, the permission tiers, the approval flow and the VRAM
      priority stay enforced.  A local specialist takes the single local GPU slot and
      runs one question at a time; a cloud specialist takes a cloud slot and its
      questions run concurrently.
- [x] Typed WebSocket events: `agent.workflow_started`, `agent.specialist_started`,
      `agent.specialist_completed`, `agent.workflow_completed`
      — `backend/core/events.py`.
- [x] `workflow_mode: "single" | "multi_agent"` on `POST /api/runs`
      — `backend/api/routes/runs.py`, `backend/core/state.py` (`AgentState.workflow_mode`).
- [x] `GET /api/agents/profiles` and `PATCH /api/agents/profiles`
      — `backend/api/routes/agents.py`.

## 3 — Persistent project memory & session compaction

- [x] `project_memory` table (schema v6) with the `proposed` / `approved` status
      — already present in `backend/storage/db.py`, the accessors were added to
      `backend/storage/repository.py`.
- [x] `backend/memory/models.py` and `backend/memory/manager.py` — the CRUD, the
      approval gating and the deterministic `pinned_block` (sorted by `category, id`,
      no identifier and no timestamp in the block, so the KV prefix stays stable).
- [x] `memory.list_facts` (Tier 0, auto) and `memory.propose_fact` (Tier 1, requires
      approval and can never be auto-approved) — `backend/tools/memory_tools.py`,
      `backend/security/policy.py`.
- [x] Only the **approved** facts are injected into the pinned project section
      — `backend/core/orchestrator.py` (`refresh_pinned_memory`).
- [x] `POST /api/sessions/{session_id}/compact` — the deterministic extractive
      summary plus the optional model summary, the compacted rows are dropped and the
      summary is injected as a system message — `backend/memory/compaction.py`,
      `backend/api/routes/sessions.py`.
- [x] REST CRUD + approve/reject — `backend/api/routes/memory.py`.

## 4 — Windows DPAPI secret vault

- [x] `WindowsSecretStore` on the real Win32 DPAPI
      (`CryptProtectData` / `CryptUnprotectData`, `CRYPTPROTECT_UI_FORBIDDEN`) plus the
      injectable `InMemoryBackend` — `backend/security/secrets.py`.
- [x] The vault file holds the base64 ciphertext only (`data/secrets.dpapi.json`).
- [x] `ModelGateway` and `McpManager` resolve a secret from the vault first and fall
      back to the `.env` / environment value — `backend/providers/gateway.py`
      (`resolve_api_key`), `backend/mcp/manager.py` (`_resolved_environ`),
      `backend/config.py` (`ModelProfile.api_key_env`).
- [x] `GET /api/settings/secrets` returns the names + the mask only; `PUT` / `DELETE`
      manage the entries — `backend/api/routes/settings.py`.
- [x] `privacy.py` registers the stored values automatically (at startup and on every
      `PUT`) — `backend/providers/privacy.py` (`register_vault`).

## 5 — Telemetry & config import/export

- [x] `telemetry_runs` table (schema v6) — already present in `backend/storage/db.py`.
- [x] `backend/telemetry/recorder.py` — the recorder and the per-profile aggregation.
- [x] The metric capture is hooked into the orchestrator: the TTFT is measured from
      the request, the completion tokens are counted while the answer streams in and
      the prompt tokens come from the context builder's estimator
      (`backend/core/orchestrator.py`, `_record_model_telemetry` / `_flush_telemetry`).
- [x] `GET /api/telemetry/summary` — per-profile TTFT, tok/s, success rate, runs,
      token totals and the current VRAM.
- [x] `GET /api/settings/export` and `POST /api/settings/import` — the model profiles
      (without their API keys), the agent profiles, the MCP server templates, the
      project memory and the permission policies.  **Strictly no raw secret.**

## 6 — Tauri v2 desktop shell

- [x] `src-tauri/Cargo.toml`, `src-tauri/tauri.conf.json`, `src-tauri/build.rs`,
      `src-tauri/src/main.rs`, `src-tauri/src/lib.rs`.
- [x] `frontendDist` → `../frontend/dist`, `devUrl` → `http://127.0.0.1:5173`.
- [x] The shell picks a free localhost port (8000 preferred), spawns
      `backend/main.py` through the configured Python interpreter
      (`LOCAL_AGENT_PYTHON`), polls `/api/health` and exposes the `get_backend_url`
      command.  The backend is killed on `RunEvent::Exit`, which tears down the
      `llama-server.exe` / MCP / desktop children through their Job Objects.
- [x] `frontend/src/config/env.ts` detects Tauri (`window.__TAURI_INTERNALS__`) and
      resolves the backend URL before the first request — the regular browser mode is
      unaffected.
- [x] `cargo check` verified cleanly (`stable-x86_64-pc-windows-gnu`, `rustc 1.100.1`,
      zero errors/warnings; `src-tauri/icons/` minimal assets generated). Note: the
      MSVC target requires the Windows 10/11 SDK (`kernel32.lib`), which is not
      installed on this machine.

## 7 — Frontend

- [x] The Single / Multi-Agent toggle in the composer — `frontend/src/App.tsx`.
- [x] The specialist step indicators in the chat timeline
      — `frontend/src/components/ChatTimeline.tsx`.
- [x] The **Settings** nav item opens the tabbed `SettingsPanel.tsx` with the
      **Memory** (facts + session compaction), **Agents** (the specialist profiles),
      **Secrets** (the DPAPI vault) and **Telemetry** (the dashboard + export/import)
      tabs — `frontend/src/components/SettingsPanel.tsx`,
      `frontend/src/components/Sidebar.tsx`, `frontend/src/phase7.css`.

## Tests

- [x] `tests/test_langgraph_workflows.py` — the delegation order, the typed events,
      tool-loop continuation, and the resource scheduler (6 tests).
- [x] `tests/test_memory_and_compaction.py` — the CRUD, the approval gating, the
      deterministic pinned injection, and the compaction (8 tests).
- [x] `tests/test_secrets_and_telemetry.py` — the real DPAPI round-trip, the secrets
      API, the redaction, the telemetry, the export/import, and the Step 0 resume hook
      (14 tests).

## Final steps

- [x] `requirements.txt` updated.
- [x] `README.md` updated with the Phase 7 usage.
- [x] `py_compile` on every new / modified `.py` file.
- [x] `npx tsc --noEmit` — clean.
- [x] `npm run build` — clean.
- [x] `cargo check` — clean (`stable-x86_64-pc-windows-gnu`, `rustc 1.100.1`).

## Created / modified files

**Created**

- `backend/agents/__init__.py`, `backend/agents/models.py`, `backend/agents/registry.py`,
  `backend/agents/graph.py`
- `backend/api/routes/agents.py`, `backend/api/routes/memory.py`,
  `backend/api/routes/settings.py`
- `backend/memory/compaction.py`
- `backend/telemetry/__init__.py`, `backend/telemetry/recorder.py`
- `backend/tools/memory_tools.py`
- `config/agents.yaml`
- `frontend/src/components/SettingsPanel.tsx`, `frontend/src/phase7.css`
- `src-tauri/Cargo.toml`, `src-tauri/tauri.conf.json`, `src-tauri/build.rs`,
  `src-tauri/src/main.rs`, `src-tauri/src/lib.rs`
- `tests/test_langgraph_workflows.py`, `tests/test_memory_and_compaction.py`,
  `tests/test_secrets_and_telemetry.py`

**Modified**

- `backend/api/deps.py`, `backend/api/routes/automations.py`, `backend/api/routes/runs.py`,
  `backend/api/routes/sessions.py`
- `backend/automation/worker.py`
- `backend/config.py`, `backend/core/events.py`, `backend/core/orchestrator.py`,
  `backend/core/state.py`
- `backend/main.py`, `backend/memory/manager.py`, `backend/memory/models.py`
- `backend/mcp/manager.py`, `backend/providers/gateway.py`, `backend/providers/privacy.py`
- `backend/security/policy.py`, `backend/security/secrets.py`
- `backend/storage/db.py`, `backend/storage/repository.py`
- `backend/tools/context.py`, `backend/tools/packs.py`
- `frontend/src/App.tsx`, `frontend/src/components/ChatTimeline.tsx`,
  `frontend/src/components/Sidebar.tsx`, `frontend/src/config/env.ts`,
  `frontend/src/main.tsx`, `frontend/src/services/apiClient.ts`,
  `frontend/src/stores/agentStore.ts`, `frontend/src/types.ts`
- `requirements.txt`, `README.md`
