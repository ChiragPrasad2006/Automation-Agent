# Phase 1 — Core Runtime, Model Gateway & Stateful Loop

Status legend: `[ ]` todo · `[x]` done

## 1. Repo + environment bootstrap
- [x] 1.1 Create `PHASE1_TODO.md` checklist at repo root
- [x] 1.2 Extend `.gitignore` (`.venv/`, `data/`, `frontend/node_modules/`, `frontend/dist/`, `*.db`)
- [x] 1.3 Write `.env.example` (llama-server path, GGUF path, cloud keys, ports)
- [x] 1.4 Create repo-local `.venv` (uv) + install deps: fastapi, uvicorn[standard], pydantic, pydantic-settings, aiosqlite, httpx, openai, google-genai, pyyaml, nvidia-ml-py, pytest, pytest-asyncio
- [x] 1.5 Ensure `D:\MLops\.venv` has the same runtime deps (host venv used to run scripts)

## 2. Config + storage
- [x] 2.1 `config/models.yaml` with 5 profiles (3 local llama.cpp KV variants + DSH/DeepSeek + Gemini)
- [x] 2.2 `backend/config.py` — Pydantic settings + YAML profile loader
- [x] 2.3 `backend/storage/db.py` — async aiosqlite init + schema/migrations
- [x] 2.4 `backend/storage/repository.py` — sessions, messages, runs, agent state, tool logs

## 3. Providers
- [x] 3.1 `backend/providers/base.py` — abstract provider + normalized delta/response types
- [x] 3.2 `backend/providers/privacy.py` — secret redaction for cloud egress
- [x] 3.3 `backend/providers/llama_manager.py` — llama-server.exe lifecycle + Windows Job Object + health polling
- [x] 3.4 `backend/providers/openai_compat.py` — OpenAI-compatible streaming client (llama-server + DSH/DeepSeek)
- [x] 3.5 `backend/providers/gemini.py` — Gemini API adapter
- [x] 3.6 `backend/providers/gateway.py` — router + circuit breaker + fallback chain + VRAM telemetry
- [x] 3.7 Tests: `tests/test_privacy_gateway.py` (RED → GREEN)

## 4. Tools + core agent loop
- [x] 4.1 `backend/core/state.py` — AgentState, RunStatus, StepRecord
- [x] 4.2 `backend/core/events.py` — typed WS event schemas
- [x] 4.3 `backend/core/context_builder.py` — deterministic prefix-cache-friendly prompt assembler
- [x] 4.4 `backend/tools/registry.py` — unified registry, Pydantic arg validation, permission tiers
- [x] 4.5 `backend/tools/builtin_phase1.py` — 4 Phase 1 tools
- [x] 4.6 `backend/core/orchestrator.py` — multi-turn tool loop, loop detector, pause/resume approval
- [x] 4.7 Tests: `tests/test_registry.py`, `tests/test_orchestrator_loop.py` (RED → GREEN)

## 5. API + entrypoint
- [x] 5.1 `backend/api/routes/health.py` — `/api/health`, `/api/telemetry/vram`
- [x] 5.2 `backend/api/routes/models.py` — `/api/models`, `/api/models/switch`
- [x] 5.3 `backend/api/routes/sessions.py` — session CRUD + history
- [x] 5.4 `backend/api/routes/runs.py` — start / approve / reject / cancel
- [x] 5.5 `backend/api/ws.py` — `/ws/sessions/{session_id}` structured event stream
- [x] 5.6 `backend/main.py` — FastAPI app, lifespan hooks, 127.0.0.1 bind
- [x] 5.7 Tests: `tests/test_api.py` (RED → GREEN)

## 6. Frontend (React + TS + Vite, Tauri-ready)
- [x] 6.1 Scaffold Vite React-TS app, `base: './'`, strict TS
- [x] 6.2 `src/config/env.ts` — centralized API/WS base URLs
- [x] 6.3 `src/services/apiClient.ts` + `src/services/wsClient.ts` (reconnecting)
- [x] 6.4 `src/stores/agentStore.ts` — Zustand store
- [x] 6.5 Components: Sidebar, HeaderBar, ChatTimeline, ApprovalCard, ModelPanel
- [x] 6.6 `npx tsc --noEmit` + `npm run build` clean

## 7. Docs
- [x] 7.1 `README.md` with exact PowerShell start commands + llama-server/GGUF config for q8_0/q8_0 64K vs q8_0/q4_0 86K/96K

## Verification log (all commands run on Windows 11, RTX 5060 Ti)

| Check | Command | Result |
| ----- | ------- | ------ |
| Backend test suite | `.venv\Scripts\python.exe -m pytest tests/ -q` | **47 passed** |
| Lint (pyflakes rules) | `uvx ruff check backend/ tests/ scripts/ --select F,E9` | **clean** |
| Frontend types | `cd frontend && npx tsc --noEmit` | **clean** |
| Frontend build | `cd frontend && npm run build` | **built in 0.5s** |
| Windows Job Object | `python scripts\verify_job_object.py` | **child killed on job close** |
| Full run flow | `python scripts\verify_e2e_flow.py` | **tool → approval pause → approve → completion** |
| Live backend | `uvicorn backend.main:app --host 127.0.0.1 --port 8000` | `/api/health`, `/api/telemetry/vram` (real NVML), `/api/models`, sessions all OK |
| Live UI | browser against `http://127.0.0.1:5173` | streaming, tool cards, Approve/Reject, VRAM pill all verified |

### Not verified on this machine
- `llama-server.exe` is not installed here and no GGUF is present, so the
  local model profiles were exercised only up to the process-launch path
  (argv construction, Job Object attach, health polling). Point
  `LLAMA_SERVER_PATH` / `LOCAL_GGUF_PATH` at a real build to run them.
- The DSH/DeepSeek and Gemini adapters were not called against the live
  APIs (no keys configured); their request shaping and secret-redaction
  paths are covered by `tests/test_privacy_gateway.py`.
