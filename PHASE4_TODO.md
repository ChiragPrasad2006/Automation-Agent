# Phase 4 — Unified MCP Ecosystem

Tracked checklist for the Phase 4 implementation. Phase 1–3 invariants are
preserved: `.\.venv\Scripts\python.exe` is the only interpreter, `AgentState`
stays JSON-serializable, capability packs stay session-sticky, and no existing
signature or default behaviour changes.

## 1. Dependencies & config
- [x] Install the official `mcp` Python SDK into `.venv` (2.3.0 — already
      present in the project venv)
- [x] Add `mcp>=2.0` to `requirements.txt`
- [x] Create `config/mcp_servers.yaml` with 3 disabled starter templates
      (context7 / playwright / github) — env refs only, no raw tokens

## 2. MCP subsystem (`backend/mcp/`)
- [x] `models.py` — `McpTransport`, `McpServerConfig`, `McpServerState`,
      `McpToolDescriptor`, `McpToolOverride`, `McpServerStatus`
- [x] `models.py` — `build_args_model()` (JSON-Schema → Pydantic) and
      `untrusted_envelope()`
- [x] `client.py` — SDK wrapper (stdio + HTTP), scrubbed env, Windows
      JobObject attach, bounded/truncated result normalisation
- [x] `client.py` — dedicated runner task (the SDK's anyio task groups must
      be entered *and* exited by the same task)
- [x] `manager.py` — lifecycle, YAML+SQLite merge, unified `ToolRegistry`
      registration, dynamic capability packs, untrusted-output envelope,
      `mcp.server_status` events

## 3. Registry / packs / policy integration
- [x] `ToolSpec.source` + `ToolSpec.server_id` (backward compatible)
- [x] `ToolRegistry.unregister_server` + `ToolRegistry.server_tools`
- [x] Dynamic pack registration in `packs.py` (`mcp.<server_id>`)
- [x] `PermissionManager` honours per-tool MCP tiers and `denied`
      (`McpTierRegistry` + a fail-safe Tier 2 default for unknown MCP tools)
- [x] Orchestrator pauses in `WAITING_APPROVAL` for MCP tier >= 1 and labels
      the pending approval with `server_id` / `mcp_tool_name`
- [x] Deterministic pre-classifier hints for `mcp.<server_id>` packs
      (only while the server is connected)
- [x] `mcp.server_status` event type

## 4. Starter skills (`skills/global/`)
- [x] `mcp-usage/SKILL.md`
- [x] `github-workflow/SKILL.md`
- [x] `browser-research/SKILL.md`

## 5. Storage & API
- [x] `mcp_servers` table + schema v4 migration in `backend/storage/db.py`
- [x] CRUD methods in `backend/storage/repository.py`
- [x] `backend/api/routes/mcp.py` with the 8 REST endpoints
- [x] Mount the router + `mcp_manager.shutdown_all()` in `backend/main.py`
- [x] `get_mcp_manager` dependency in `backend/api/deps.py`
- [x] Secret hardening: masked env refs, redacted secret arguments and URL
      query parameters

## 6. Frontend
- [x] Typed MCP interfaces in `frontend/src/types.ts`
- [x] REST methods in `frontend/src/services/apiClient.ts`
- [x] Store state + `mcp.server_status` handling in `agentStore.ts`
- [x] `frontend/src/components/McpPanel.tsx`
- [x] Sidebar "MCP Servers" nav item wired to the panel
- [x] `ApprovalCard.tsx` shows an `MCP: <server_id>` badge
- [x] MCP panel styles in `frontend/src/styles.css`

## 7. Tests
- [x] `tests/fixtures/mock_mcp_server.py` (stdio MCP server, 2 tools)
- [x] `tests/test_mcp_manager.py` (20 tests)
- [x] `tests/test_mcp_api.py` (17 tests)
- [x] `tests/conftest.py` — autouse fixture that isolates the dynamic pack
      registry between tests

## 8. Final steps
- [x] `README.md` Phase 4 section
- [x] `.\.venv\Scripts\python.exe -m py_compile` on every new/modified `.py`
- [x] `cd frontend && npx tsc --noEmit`
- [x] Full `pytest` run: 390 passed, 1 failed — the failure
      (`tests/test_api.py::test_create_app_with_custom_settings_loads_custom_profiles`)
      is **pre-existing** and reproduces with the Phase 4 changes stashed
      (it comes from the uncommitted `config/models.yaml` /
      `backend/providers/gguf_meta.py` work, not from Phase 4).

## Verification performed
- `py_compile` on all 23 new/modified Python files — clean
- `npx tsc --noEmit` — clean
- `pytest tests/` — 390 passed / 1 pre-existing failure
- v3 → v4 SQLite migration on an existing database — verified
- `mcp_servers` CRUD round-trip — verified
- KV-cache prefix stability: the tool array is byte-identical across every
  model turn of a tool loop that uses MCP tools — verified
- `AgentState` JSON round-trip through SQLite — verified
- Tier 2 MCP tool pauses in `WAITING_APPROVAL` and resumes on approval —
  verified

## Status
**Complete.**

## Files created
```
PHASE4_TODO.md
backend/mcp/__init__.py
backend/mcp/models.py
backend/mcp/client.py
backend/mcp/manager.py
backend/api/routes/mcp.py
config/mcp_servers.yaml
frontend/src/components/McpPanel.tsx
skills/global/mcp-usage/SKILL.md
skills/global/github-workflow/SKILL.md
skills/global/browser-research/SKILL.md
tests/fixtures/mock_mcp_server.py
tests/test_mcp_manager.py
tests/test_mcp_api.py
```

## Files modified
```
README.md
requirements.txt
backend/api/deps.py
backend/api/routes/context.py
backend/config.py
backend/core/events.py
backend/core/orchestrator.py
backend/core/state.py
backend/execution/win_job.py
backend/main.py
backend/security/policy.py
backend/storage/db.py
backend/storage/repository.py
backend/tools/discovery.py
backend/tools/packs.py
backend/tools/registry.py
frontend/src/App.tsx
frontend/src/components/ApprovalCard.tsx
frontend/src/components/Sidebar.tsx
frontend/src/services/apiClient.ts
frontend/src/stores/agentStore.ts
frontend/src/styles.css
frontend/src/types.ts
tests/conftest.py
```
