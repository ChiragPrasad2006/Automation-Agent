# Phase 2 — Local Coding Agent, Project Intelligence & Safe Windows Execution

Status legend: `[ ]` todo · `[x]` done

Scope guard: no dynamic tool discovery, no `SKILL.md` loader, no MCP, no Playwright,
no desktop UI automation, no LangGraph, no Tauri Rust bindings.

## 1. Execution layer (`backend/execution/`)
- [x] 1.1 `backend/execution/win_job.py` — reusable `WindowsJobObject` (64-bit
      `argtypes`/`restype`, `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, clean `CloseHandle`)
- [x] 1.2 `backend/providers/llama_manager.py` imports the shared job object
      (`JobObject` alias kept for `scripts/verify_job_object.py`)
- [x] 1.3 `backend/execution/command_runner.py` — Job-Object process tree, env
      scrubbing (allowlist only), timeout, head+tail truncation, artifact log

## 2. Security (`backend/security/`)
- [x] 2.1 `backend/security/workspace.py` — `Path.resolve()` + `os.path.commonpath()`
      containment, `..`/UNC rejection, symlink-escape rejection
- [x] 2.2 Secret file blocking (`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`,
      `credentials.json`, `*secret*`) with an explicit allowlist escape hatch;
      NTFS alternate data streams of a secret are blocked as well
- [x] 2.3 `.gitignore` + `.aiignore` filtering (also applied to the ripgrep path)
- [x] 2.3b Secret files excluded from search results, file search and directory
      listings — the secret patterns are not dotfiles, so they are not covered
      by the hidden-file rule
- [x] 2.4 `backend/security/policy.py` — formal 4-tier Permission Manager
      (Read/Modify/Execute/Sensitive) with per-project overrides

## 3. Project intelligence (`backend/projects/`)
- [x] 3.1 `backend/projects/scanner.py` — languages, frameworks, dependency files,
      git status/branch, test framework, entry points, `AGENTS.md`
- [x] 3.2 `backend/projects/environment.py` — deterministic interpreter resolver
      (configured → `.venv`/`venv` → poetry/uv/conda → `py -0p`/PATH) + validation
      + `pip list --format=json`
- [x] 3.3 `backend/projects/git_manager.py` — status/diff, shadow checkpoints
      (`git stash create`, never touching the stash list), clean rollback

## 4. Coding agent tools (`backend/tools/`)
- [x] 4.1 `ExecutionContext` (`project_root`, `session_id`, `run_id`,
      `resolved_python`, `policy`) threaded through the registry
- [x] 4.2 `backend/tools/filesystem.py` — `project.get_info`,
      `filesystem.list_directory|search_files|search_content|read_file`
- [x] 4.3 `backend/tools/filesystem.py` — `edit_file` (search/replace blocks),
      `create_file`, `delete_file`, `move_file` + pre-approval unified diff
      (original line endings preserved so the preview matches `git diff`)
- [x] 4.4 `backend/tools/git_tools.py` — `git.get_status|get_diff|create_checkpoint`
- [x] 4.5 `backend/tools/terminal_tools.py` — `terminal.execute`,
      `python.run_script`, `tests.run`, `terminal.read_output_chunk`
- [x] 4.6 `backend/tools/phase2.py` — registration entry point (Phase 1 tools kept)

## 5. Storage, API and orchestrator
- [x] 5.1 `projects` + `checkpoints` tables and `sessions.project_id`
- [x] 5.2 `Repository` — project + checkpoint CRUD, session ↔ project binding
- [x] 5.3 `backend/api/routes/projects.py` — REST endpoints
- [x] 5.4 Orchestrator — `ExecutionContext`, `preview_tool_call` hook,
      `checkpoint.created` event, pinned static project summary
- [x] 5.5 `backend/core/state.py` — JSON-serializable approval preview payload

## 6. Frontend
- [x] 6.1 Types + API client for projects/checkpoints
- [x] 6.2 Zustand store — workspaces, active project, checkpoint rollback
- [x] 6.3 Sidebar `Workspaces` section
- [x] 6.4 HeaderBar — project badge, branch, model, VRAM meter
- [x] 6.5 `ApprovalCard.tsx` — unified diff viewer, command block, tier badge
- [x] 6.6 Checkpoint pill + rollback (with confirmation)
- [x] 6.7 `vite.config.ts` (`base: './'`) and `src/config/env.ts` untouched

## 7. Tests
- [x] 7.1 `tests/test_workspace_security.py`
- [x] 7.2 `tests/test_filesystem_tools.py`
- [x] 7.3 `tests/test_python_and_command_runner.py`
- [x] 7.4 `tests/test_git_checkpoints.py`
- [x] 7.5 `tests/test_phase2_e2e.py`
- [x] 7.6 `tests/test_security_invariants.py` — every rule enumerated over its
      non-default variants (secret patterns, path escapes, ignore rules, env
      scrubbing, permission tiers)

## 8. Docs, hygiene and delivery
- [x] 8.1 `README.md` — Phase 2 usage notes (workspaces, `.aiignore`, tiers, rollback)
- [x] 8.2 `.gitignore` — Phase 2 runtime artifacts (`data/artifacts/`, etc.)
- [x] 8.3 Full suite + `verify_job_object.py` + `verify_e2e_flow.py` + frontend build
- [x] 8.4 Commit and push to `main`

## Verification log

| Check | Command | Result |
| ----- | ------- | ------ |
| Backend test suite | `.venv\Scripts\python.exe -m pytest tests/ -q` | **280 passed** (47 Phase 1 + 233 Phase 2), stable over repeated runs |
| Lint (pyflakes rules) | `uvx ruff check backend/ tests/ scripts/ --select F,E9` | **clean** |
| Frontend types | `cd frontend && npx tsc --noEmit` | **clean** |
| Frontend build | `cd frontend && npm run build` | **built in 873ms** |
| Windows Job Object | `.venv\Scripts\python.exe scripts\verify_job_object.py` | **child killed on job close** |
| Full run flow | `.venv\Scripts\python.exe scripts\verify_e2e_flow.py` | **tool → approval pause → approve → completion** |
| Phase 2 REST surface | `.venv\Scripts\python.exe scripts\verify_phase2_api.py` | **project register → settings → checkpoints → rollback verified** |
