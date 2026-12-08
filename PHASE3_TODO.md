# Phase 3 — Context Engineering, Session-Sticky Tool Discovery, Skills & Benchmarks

Status legend: `[ ]` todo · `[x]` done

Scope guard: no MCP servers, no Playwright, no Windows desktop automation, no
LangGraph, no background schedulers, no Tauri Rust bindings.

## 1. Capability packs & discovery (`backend/tools/`)
- [x] 1.1 `backend/tools/registry.py` — every `ToolSpec` carries a `pack` tag
      (default `core`); `ToolRegistry.schemas()` behaviour unchanged
- [x] 1.2 `backend/tools/packs.py` — `core`, `git`, `execution`, `file_ops`,
      `meta` packs with descriptions, tool lists and always-loaded flags
- [x] 1.3 `backend/tools/discovery.py` — `tools.list_packs`,
      `tools.enable_pack`, `skills.search`, `skills.load` (all Tier 0 / Auto)
- [x] 1.4 Sticky activation: `enabled_packs` / `loaded_skills` on `AgentState`
      **and** on the `sessions` row (SQLite)
- [x] 1.5 Denied tools are never exposed in the active schemas

## 2. Skills system (`backend/skills/`)
- [x] 2.1 `backend/skills/models.py` — `SkillMetadata`, `SkillDocument`
- [x] 2.2 `backend/skills/manager.py` — YAML frontmatter parsing, global +
      project discovery, `WorkspaceGuard` validation, deterministic ranking
- [x] 2.3 `skill_activations` SQLite table + activation recording
- [x] 2.4 Four starter global skills under `skills/global/`

## 3. Context engineering (`backend/core/context_builder.py`)
- [x] 3.1 Four ordered sections: core prompt → pinned metadata → pinned
      skills → append-only history
- [x] 3.2 Dependency-free token estimator + per-section budget breakdown
- [x] 3.3 Deterministic history trimming above the 75 % soft threshold
- [x] 3.4 `preview()` — effective context preview, secret-redacted

## 4. Orchestrator
- [x] 4.1 Sticky packs + loaded skills wired into the request
- [x] 4.2 Deterministic keyword pre-classifier (zero LLM calls)
- [x] 4.3 Upgraded loop breaker (reflection on repeat 2, clean stop on repeat 3)
- [x] 4.4 WebSocket events `pack.enabled` and `skill.loaded`

## 5. API
- [x] 5.1 `GET /api/skills`, `GET /api/skills/{name}`
- [x] 5.2 `GET /api/tools/packs`
- [x] 5.3 `POST /api/sessions/{id}/packs`, `POST /api/sessions/{id}/skills`
- [x] 5.4 `GET /api/sessions/{id}/context-preview`

## 6. Benchmark harness
- [x] 6.1 `benchmarks/tasks.yaml` — 10 realistic tasks + fixtures
- [x] 6.2 `scripts/benchmark_models.py` — `--profiles`, `--mock`, `--output-dir`,
      deterministic grading, `report.json` + `report.md`

## 7. Frontend
- [x] 7.1 Store: packs, skills, context preview, `pack.enabled`/`skill.loaded`
- [x] 7.2 `HeaderBar` — pack pills, skill count, Context button
- [x] 7.3 `ContextPreviewModal.tsx` — token bar + per-section breakdown
- [x] 7.4 `SkillsPanel.tsx` — sidebar panel for skills and packs

## 8. Tests
- [x] 8.1 `tests/test_skills_and_packs.py`
- [x] 8.2 `tests/test_context_builder_phase3.py`
- [x] 8.3 `tests/test_benchmark_harness.py`
- [x] 8.4 `tests/test_phase3_api.py`

## 9. Docs & hygiene
- [x] 9.1 `README.md` — Phase 3 section
- [x] 9.2 Fast verification only: `py_compile` + `npx tsc --noEmit`

## Verification log

| Check | Command | Result |
| ----- | ------- | ------ |
| Python syntax | `.venv\Scripts\python.exe -m py_compile <all new/changed .py>` | **clean** (21 files) |
| Frontend types | `cd frontend && npx tsc --noEmit` | **clean** |
| Frontend build | `cd frontend && npm run build` | **built in 788ms** (56 modules) |
| Phase 3 tests | `.venv\Scripts\python.exe -m pytest tests/test_skills_and_packs.py tests/test_context_builder_phase3.py tests/test_phase3_api.py tests/test_benchmark_harness.py -q` | **60 passed** |
| Existing suites (regression) | `.venv\Scripts\python.exe -m pytest tests/test_orchestrator_loop.py tests/test_phase2_e2e.py tests/test_registry.py tests/test_api.py -q` | **44 passed** |
| Existing suites (regression) | `.venv\Scripts\python.exe -m pytest tests/test_security_invariants.py tests/test_filesystem_tools.py tests/test_git_checkpoints.py tests/test_python_and_command_runner.py tests/test_workspace_security.py tests/test_privacy_gateway.py -q` | **248 passed** |
| Benchmark harness (mock) | `.venv\Scripts\python.exe scripts\benchmark_models.py --mock --output-dir <tmp>` | **10/10 tasks passed** for both `qwen35_9b_q8_64k` and `qwen35_9b_hybrid_86k`; `report.json` + `report.md` written |

> 292 pre-existing tests + 60 new Phase 3 tests = **352 passing**.
> The full suite is run by the separate verification agent, as instructed by
> the Phase 3 brief.

## Notes for the verification agent

* `backend/tools/registry.py` — `ToolSpec.pack` (default `core`) and
  `ToolRegistry.schemas_for_packs()` / `specs_for_packs()` are additive; the
  Phase 1 `register()` signature only gained a keyword-only `pack` argument.
* `backend/core/state.py` — `enabled_packs`, `loaded_skills` and
  `dynamic_discovery_enabled` are additive `AgentState` fields; the state
  stays fully JSON-serialisable.
* `backend/storage/db.py` — schema version 3; `_migrate_phase3()` adds the
  three `sessions` columns idempotently and creates `skill_activations`.
* `backend/core/context_builder.py` — `build()` / `build_system_message()`
  keep their old signatures (new arguments are keyword-only and optional).
  The KV-cache prefix stays byte-identical across steps: no counters, no
  timestamps, and the pinned skills are sorted by name.
* The orchestrator builds the execution context once per step and reuses it
  for the model call and the tool handling — no behavioural change for the
  Phase 1/2 flows.
* `scripts/benchmark_models.py` needs `pynvml` only for the optional VRAM
  metric; it degrades to `0.0` when the module is missing.
* The benchmark writes into `data/benchmarks/` (already git-ignored); the
  isolated fixture copies live in `data/benchmarks/workdirs/` and are removed
  unless `--keep-workdirs` is passed.

