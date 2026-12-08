# Automation-Agent — Phase 2

A local-first AI coding & automation platform.

FastAPI + SQLite + WebSockets backend bound strictly to `127.0.0.1`, a supervised
`llama.cpp` runtime, cloud provider adapters with secret redaction and a circuit
breaker, a serializable agent state machine with a pause/resume approval flow,
and a React + TypeScript + Vite frontend that is ready to be wrapped in Tauri.

**Phase 2** adds the local coding agent: project workspaces with strict path
containment, a filesystem/search/terminal tool pack, a four-tier permission
manager with pre-approval diffs, and a Windows Job Object command runner that
kills whole process trees and never leaks backend secrets to a subprocess.

Status: see [`PHASE2_TODO.md`](PHASE2_TODO.md) for the tracked checklist.
Phase 1 checklist: [`PHASE1_TODO.md`](PHASE1_TODO.md).
Roadmap for later phases: [`Phases.txt`](Phases.txt).

---

## 1. Layout

```text
backend/
  main.py                 FastAPI entrypoint (127.0.0.1:8000) + lifespan hooks
  config.py               Pydantic settings + config/models.yaml loader
  api/routes/             health, models, sessions, runs, projects, skills, context
  api/ws.py               /ws/sessions/{session_id} structured event stream
  core/                   state, events, context_builder, orchestrator
  providers/              base, llama_manager, openai_compat, gemini, privacy, gateway
  execution/              win_job (shared Job Object), command_runner (safe runner)
  projects/               scanner, environment (interpreter), git_manager (checkpoints)
  security/               workspace (path/secret/ignore guard), policy (4-tier manager)
  skills/                 models, manager (SKILL.md discovery, ranking, loading)
  tools/                  registry, builtin_phase1, filesystem, git_tools,
                          terminal_tools, phase2 (registration), packs, discovery, context
  storage/                db (aiosqlite), repository
frontend/                 React 18 + TS + Vite (base './', Tauri-ready)
config/models.yaml        the 5 model profiles
skills/global/            the global SKILL.md catalogue
benchmarks/               tasks.yaml + the isolated task fixtures
tests/                    pytest suite
scripts/                  verification helpers + benchmark_models.py
```

---

## 2. Setup (Windows PowerShell)

Run everything from the repository root.

### 2.1 Python environment

```powershell
cd C:\Users\Kmai1\Documents\GitHub\Automation-Agent

# Create the isolated venv (any Python 3.10+ works)
py -3.12 -m venv .venv

# Activate it
.\.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt
```

If `pip` resolves to a different interpreter, call the venv interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2.2 Configuration

```powershell
Copy-Item .env.example .env
notepad .env
```

Fill in at least:

```dotenv
LLAMA_SERVER_PATH=C:/llama.cpp/build/bin/Release/llama-server.exe
LOCAL_GGUF_PATH=C:/models/Qwen3.5-9B-Instruct-Q8_0.gguf
```

Cloud providers are optional — leave the keys blank to keep everything local:

```dotenv
DSH_API_BASE_URL=https://api.deepseek.com/v1
DSH_API_KEY=
GEMINI_API_KEY=
```

### 2.3 Frontend dependencies

```powershell
cd frontend
npm install
cd ..
```

---

## 3. Running

### 3.1 Backend

```powershell
# From the repo root, with .venv activated
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

The server binds `127.0.0.1` only. On shutdown it terminates the supervised
`llama-server.exe` through its Windows Job Object.

### 3.2 Frontend

```powershell
cd frontend
npm run dev
```

Open <http://127.0.0.1:5173>.

### 3.3 Both at once (two PowerShell windows)

```powershell
# Window 1
cd C:\Users\Kmai1\Documents\GitHub\Automation-Agent
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

# Window 2
cd C:\Users\Kmai1\Documents\GitHub\Automation-Agent\frontend
npm run dev
```

---

## 4. llama.cpp and the KV-cache profiles

The backend never starts `llama-server.exe` on its own. It is launched only when
you switch to a local profile from the **Models** panel in the UI (or
`POST /api/models/switch`). The process is created suspended and attached to a
Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, so a crash, a
model swap or a backend shutdown can never leave an orphan behind.

The three local profiles differ only in the KV-cache quantisation and the
context length:

| Profile id              | Flags                                                     | Context |
| ----------------------- | --------------------------------------------------------- | ------- |
| `qwen35_9b_q8_64k`      | `-ngl 99 -c 65536 -fa on -ctk q8_0 -ctv q8_0 --jinja`      | 64K     |
| `qwen35_9b_hybrid_86k`  | `-ngl 99 -c 88064 -fa on -ctk q8_0 -ctv q4_0 --jinja`      | 86K     |
| `qwen35_9b_hybrid_96k`  | `-ngl 99 -c 98304 -fa on -ctk q8_0 -ctv q4_0 --jinja`      | 96K     |

All three bind `--host 127.0.0.1 --port 8081`.

### 4.1 Testing Q8/Q8 (64K) vs Q8/Q4 (86K / 96K)

```powershell
# 1) Start the backend and open the UI, then pick "Qwen3.5 9B · Q8/Q8 · 64K"
#    in the model dropdown. The backend launches llama-server with:
#      -ngl 99 -c 65536 -fa on -ctk q8_0 -ctv q8_0 --jinja --host 127.0.0.1 --port 8081

# 2) Watch the live VRAM pill in the header, and the server log:
Get-Content .\data\logs\llama-server-qwen35_9b_q8_64k.log -Tail 40

# 3) Switch to "Qwen3.5 9B · Q8/Q4 · 86K" in the Models panel.
#    The old process is killed (Job Object) and a new one starts with:
#      -ngl 99 -c 88064 -fa on -ctk q8_0 -ctv q4_0 --jinja --host 127.0.0.1 --port 8081

# 4) Repeat for the 96K profile (-c 98304).

# 5) Confirm no orphan is left behind after switching:
Get-Process llama-server -ErrorAction SilentlyContinue
```

To change the GGUF path or the server binary without touching `.env`, edit
`config/models.yaml` — the `model_path_env` / `server_path_env` keys point at
the environment variables that hold the real paths.

### 4.2 Running llama-server manually (optional)

```powershell
C:\llama.cpp\build\bin\Release\llama-server.exe `
  -m C:\models\Qwen3.5-9B-Instruct-Q8_0.gguf `
  -ngl 99 -c 65536 -fa on -ctk q8_0 -ctv q8_0 --jinja `
  --host 127.0.0.1 --port 8081
```

---

## 5. Phase 1 tools

Exactly four tools are registered, all safe (they remain registered alongside
the Phase 2 tool pack):

| Tool                        | Tier | Behaviour                                                        |
| --------------------------- | ---- | ---------------------------------------------------------------- |
| `system.get_time`           | 0    | Local ISO timestamp + timezone.                                  |
| `system.get_vram_status`    | 0    | GPU name, used/free/total VRAM, active llama-server status.      |
| `models.list_profiles`      | 0    | Local and cloud profiles from `config/models.yaml`.              |
| `system.echo_with_approval` | 2    | Pauses the run in `WAITING_APPROVAL`; returns the echo once approved. |

Ask the agent to *use the echo tool* to see the approval banner: the run stops,
the UI shows **Approve / Reject**, and the run resumes from the persisted
`AgentState` — including across a backend restart.

---

## 6. Phase 2 — workspaces, the coding tool pack and safe execution

Phase 2 turns the platform into a local coding agent: it can read and edit a
registered project, run commands and tests in it, and pause for your approval
with the exact diff or command before anything changes.

Status: see [`PHASE2_TODO.md`](PHASE2_TODO.md) for the tracked checklist.

### 6.1 Registering a workspace

A *workspace* is a project folder the agent may operate on. Register one from
the **Workspaces** section in the sidebar (paste an absolute folder path), or
over REST:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/projects `
  -H "Content-Type: application/json" `
  -d "{\"root\": \"C:/Users/Kmai1/Documents/GitHub/MyProject\"}"
```

Registration scans the folder and stores a static summary: primary languages,
frameworks (`FastAPI`, `React`, `PyTorch`, `Vite` …), dependency files, the Git
branch and status, the detected test framework, entry points and `AGENTS.md`.
Sessions created while a workspace is active are bound to it, and the summary
is pinned into the system prompt **once per session** so the llama.cpp KV-cache
prefix stays byte-identical across tool-loop steps.

### 6.2 The four permission tiers

| Tier | Name      | Tools                                                              | Behaviour |
| ---- | --------- | ------------------------------------------------------------------ | --------- |
| 0    | Read      | `project.get_info`, `filesystem.list_directory`, `filesystem.search_files`, `filesystem.search_content`, `filesystem.read_file`, `git.get_status`, `git.get_diff`, `git.create_checkpoint`, `python.detect_environment`, `python.inspect_packages`, `terminal.read_output_chunk` | Auto-executed. |
| 1    | Modify    | `filesystem.edit_file`, `filesystem.create_file`                     | Approval by default; a project may opt into auto-approve. |
| 2    | Execute   | `terminal.execute`, `python.run_script`, `tests.run`                 | Approval by default. |
| 3    | Sensitive | `filesystem.delete_file`, `filesystem.move_file`                     | **Always** explicit approval — never auto-approvable. |

Override the policy per project:

```powershell
curl.exe -X PATCH http://127.0.0.1:8000/api/projects/<project_id>/settings `
  -H "Content-Type: application/json" `
  -d "{\"python_interpreter\": \"C:/path/to/.venv/Scripts/python.exe\", \"auto_approve\": [\"filesystem.edit_file\"]}"
```

Other accepted settings: `secret_allowlist`, `env_overrides`, `artifact_dir`
and per-tool `tool_tiers`.

### 6.3 Workspace security

Every path the agent touches is canonicalised with `Path.resolve()` and checked
with `os.path.commonpath()` against the registered project root:

* `..` traversal, UNC paths and absolute paths outside the root are rejected;
* percent-encoded traversal (`%2e%2e`, `%2f`) is rejected outright, so a
  future URL-decoding layer cannot turn a literal name into an escape;
* symlinks that point outside the workspace are rejected;
* secret-looking files are never read, edited, searched **or listed** — `.env`,
  `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `credentials.json`, `*secret*` — unless
  the file is listed in the project's `secret_allowlist`. Note that these
  patterns are *not* dotfiles, so secret files are filtered by an explicit rule
  rather than by the hidden-file rule;
* an NTFS alternate data stream of a secret file (`server.pem:backup`) is
  treated as the secret it belongs to, so it cannot be used to smuggle one
  past the blocklist;
* `.gitignore` **and** an optional `.aiignore` are honoured — by the search
  tools as well, including when ripgrep is used as the search engine.

Create an `.aiignore` in the project root to hide extra paths from the agent
(it uses the same syntax as `.gitignore`):

```gitignore
# .aiignore — extra paths the agent must not see
secrets/
internal/
*.sqlite
```

### 6.4 Safe command execution

Every command runs inside a dedicated **Windows Job Object** with
`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, so the entire process tree — child *and*
grandchild — dies on timeout, cancellation or completion. The same job-object
implementation backs the supervised `llama-server.exe`
(`backend/execution/win_job.py`).

The child environment is **rebuilt from an allowlist** instead of inheriting
`os.environ`; only `PATH`, `SYSTEMROOT`, `COMSPEC`, `TEMP`, `TMP`, `PATHEXT`,
`USERNAME`, `USERPROFILE` and `PYTHONIOENCODING=utf-8` are forwarded, plus any
non-secret `env_overrides` you configure. API keys and tokens from the
backend's `.env` never reach a subprocess.

Output is truncated to a head + tail (12 KB inline) and the **complete** raw
stdout/stderr is written to `data/artifacts/cmd_<id>.log`. The model pages
through it with `terminal.read_output_chunk`.

### 6.5 Python interpreter resolution

The interpreter is resolved deterministically to an absolute `python.exe`:

1. the configured project interpreter (`python_interpreter` setting);
2. `.venv\Scripts\python.exe` or `venv\Scripts\python.exe` in the project;
3. a Poetry / uv / Conda environment referenced by the project;
4. the Windows Python launcher (`py -0p`) and finally `PATH`.

The resolved interpreter is validated with `--version` before it is used, and
`tests.run` detects whether `pytest` or `unittest` is available in it.

### 6.6 Editing files

`filesystem.edit_file` is a **search/replace block editor**, not a unified-diff
applier:

```json
{
  "path": "src/calc.py",
  "edits": [{ "search": "    return a - b", "replace": "    return a + b" }]
}
```

A block that matches exactly once is replaced. A block that matches **zero**
times or **more than once** is rejected with an actionable error — the agent
must include more surrounding context rather than have the edit guessed. When
whitespace or line endings differ, a normalized match is attempted as a
fallback.

The file's original line endings are preserved, so a one-line fix in a CRLF
file stays a one-line fix in `git diff` instead of rewriting every line.

Before the run pauses in `WAITING_APPROVAL`, the resulting unified diff is
computed and attached to the pending approval (and persisted in `AgentState`),
so the UI shows the exact patch you are approving. Reloading the page during
the pause restores the diff.

### 6.7 Git shadow checkpoints and rollback

Before the **first** file modification or Tier 2 command of a run, the agent
creates a *shadow checkpoint* with `git stash create`. It snapshots the working
tree **without** touching your working tree, your index or your stash list.
The commit SHA is stored in SQLite and a `checkpoint.created` event is pushed
over the WebSocket, which shows a checkpoint pill in the header.

Rollback restores the tracked files to the checkpoint state:

```powershell
curl.exe http://127.0.0.1:8000/api/projects/<project_id>/checkpoints
curl.exe -X POST http://127.0.0.1:8000/api/projects/<project_id>/checkpoints/<checkpoint_id>/rollback
```

The header pill also offers **Rollback** with a confirmation prompt.

---

## 7. API reference

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET    | `/api/health` | Liveness, version, default profile. |
| GET    | `/api/telemetry/vram` | NVML VRAM snapshot (graceful fallback). |
| GET    | `/api/telemetry/llama` | Supervised llama-server status. |
| GET    | `/api/models` | All profiles + circuit-breaker state. |
| POST   | `/api/models/switch` | `{"profile_id": "..."}` — starts/swaps the local runtime. |
| GET    | `/api/projects` | Registered workspaces. |
| POST   | `/api/projects` | `{"root": "..."}` — register a folder + auto-scan. |
| GET/PATCH/DELETE | `/api/projects/{id}` | Read / update settings / unregister. |
| POST   | `/api/projects/{id}/rescan` | Re-scan the project folder. |
| GET    | `/api/projects/{id}/checkpoints` | Shadow checkpoints of a project. |
| POST   | `/api/projects/{id}/checkpoints/{ckpt}/rollback` | Restore tracked files. |
| GET    | `/api/sessions` | Recent sessions (`?project_id=` filters). |
| POST   | `/api/sessions` | Create a session (optionally bound to a project). |
| GET/PATCH/DELETE | `/api/sessions/{id}` | Read / rename / rebind / delete. |
| GET    | `/api/sessions/{id}/messages` | Full history. |
| GET    | `/api/sessions/{id}/state` | Latest persisted `AgentState`. |
| POST   | `/api/runs` | `{"session_id", "message", "profile_id"}` — start a run. |
| GET    | `/api/runs/{id}` | Run row + persisted state. |
| POST   | `/api/runs/{id}/approve` | Approve the pending tool call and resume. |
| POST   | `/api/runs/{id}/reject` | Reject it and resume. |
| POST   | `/api/runs/{id}/cancel` | Cancel the run. |
| GET    | `/api/skills` | Global + project skills (`?project_id=` filters). |
| GET    | `/api/skills/{name}` | One skill with its full instructions. |
| GET    | `/api/tools/packs` | Capability packs and their tools (`?session_id=` for the enabled state). |
| POST   | `/api/sessions/{id}/packs` | `{"pack_name": "git"}` — enable a pack for the session. |
| POST   | `/api/sessions/{id}/skills` | `{"skill_name": "debugging"}` — load a skill into the session. |
| GET    | `/api/sessions/{id}/context-preview` | Redacted effective context + token breakdown. |
| WS     | `/ws/sessions/{session_id}` | Structured event stream. |

Every WebSocket frame has the same shape:

```json
{ "type": "token.delta", "run_id": "run_…", "timestamp": "…", "payload": { "text": "…" } }
```

Event types: `run.started`, `step.started`, `token.delta`, `tool.proposed`,
`approval.required`, `tool.executed`, `run.completed`, `run.failed`,
`run.cancelled`, `run.resumed`, `checkpoint.created`, `pack.enabled`,
`skill.loaded`, `vram.update`.

---

## 8. Tests and verification

```powershell
# Unit + API suite (292 tests: 47 Phase 1 + 245 Phase 2)
.\.venv\Scripts\python.exe -m pytest tests/ -q

# Frontend typecheck and production build
cd frontend
npx tsc --noEmit
npm run build

# Lint (pyflakes rules)
uvx ruff check backend/ tests/ scripts/ --select F,E9
```

Extra scripts verify things the unit tests cannot cover on their own:

```powershell
# Proves the Windows Job Object really kills the child process on close
.\.venv\Scripts\python.exe scripts\verify_job_object.py

# Drives a full run (tool -> approval pause -> approve -> completion) and
# asserts the WebSocket event stream carries every expected event
.\.venv\Scripts\python.exe scripts\verify_e2e_flow.py

# Exercises the Phase 2 REST surface: register a project, patch its settings,
# list checkpoints and roll the working tree back
.\.venv\Scripts\python.exe scripts\verify_phase2_api.py
```

`scripts/run_dev_with_mock_provider.py` starts the backend with a scripted
provider so the whole UI flow can be exercised without a GPU or an API key.

---

## 9. Phase 3 — context engineering, skills and capability packs

### 9.1 Capability packs (session-sticky tool discovery)

Every registered tool carries a `pack` tag. Only the enabled packs contribute
their schemas to the request, so the model is not handed every tool
definition on every turn — and the `tools` array stays **constant** across
the turns of a session, which is what keeps the llama.cpp KV-cache prefix
reusable.

| Pack | Always loaded | Tools |
| ---- | ------------- | ----- |
| `core` | yes | `system.get_time`, `system.get_vram_status`, `project.get_info`, `filesystem.list_directory`, `filesystem.search_files`, `filesystem.search_content`, `filesystem.read_file`, `filesystem.edit_file`, `filesystem.create_file` |
| `meta` | yes | `models.list_profiles`, `tools.list_packs`, `tools.enable_pack`, `skills.search`, `skills.load` |
| `git` | no | `git.get_status`, `git.get_diff`, `git.create_checkpoint` |
| `execution` | no | `python.detect_environment`, `python.inspect_packages`, `terminal.execute`, `python.run_script`, `tests.run`, `terminal.read_output_chunk` |
| `file_ops` | no | `filesystem.delete_file`, `filesystem.move_file` |

A pack is enabled in three ways, and once enabled it stays pinned for the
rest of the session (stored on `AgentState` **and** on the `sessions` row):

1. **The deterministic pre-classifier** — a pure keyword rule at run start
   (no LLM call): `pytest` / `test` / `run` / `venv` / `traceback` enable
   `execution`, `git` / `diff` / `commit` / `branch` enable `git`.
2. **The model** calls `tools.enable_pack("git")`.
3. **The user** calls `POST /api/sessions/{session_id}/packs`.

Tools denied by the project policy are never part of the exposed schemas.

Set `dynamic_discovery_enabled` to `false` on a session to fall back to the
Phase 1/2 behaviour (every registered tool is exposed).

### 9.2 Skills (`SKILL.md`)

A skill is a directory with a `SKILL.md` file: YAML frontmatter plus a
markdown body.

```markdown
---
name: debugging
description: Systematic root-cause debugging workflow.
tags: [debug, traceback]
recommended_packs: [execution]
---

# Debugging

Reproduce, isolate, explain, then fix.
```

Two scopes are discovered:

* **Global** — `skills/global/<skill-name>/SKILL.md` (four starters ship with
  the repo: `python-development`, `debugging`, `git-workflow`, `code-review`).
* **Project** — `<project_root>/.agent/skills/<skill-name>/SKILL.md`, resolved
  through the `WorkspaceGuard`: a skill can never escape the workspace and a
  secret-looking file is never read.

`skills.search(query)` ranks by keyword and tag (deterministic), `skills.load(name)`
pins the instructions into the system prompt for the rest of the session. Every
activation is recorded in the `skill_activations` table.

### 9.3 Context preview

The prompt is assembled in four ordered sections, and only the first three are
static for the lifetime of a session:

```
[Static Core System Prompt]
[Pinned Session & Project Metadata]
[Pinned Loaded Skills]          (sorted by name — the order never jitters)
[Append-Only Conversation & Tool History]
```

`GET /api/sessions/{session_id}/context-preview` returns the exact assembled
system prompt, the active tool schemas, the active packs, the loaded skills
and a per-section token breakdown (`core_prompt`, `project_metadata`, `skills`,
`tool_schemas`, `history`, `total`, `max_context`, `utilization_percent`).
Everything is passed through the secret redactor first.

The token counts are **estimates** (`chars / 3.8` plus a per-message framing
overhead) — they are labelled `estimated_tokens` everywhere. When the history
exceeds 75 % of the context window, the oldest tool bodies are replaced with
`[trimmed: see artifact or re-read]`; the system prefix, the pinned skills
and the most recent turns are never touched.

The UI exposes the same data: the header shows the active packs and the skill
count, the **Context** button opens the preview modal with the token bar, and
the **Skills** item in the sidebar lists the skills and the packs.

### 9.4 Benchmark harness

`benchmarks/tasks.yaml` defines ten realistic tasks (symbol lookup, line
ranges, single- and multi-block edits, module + test creation, environment
detection, a failing test, pack discovery, skill loading and a long-context
needle). Every task runs against a fresh copy of its fixture, and the result
is graded by assertions and pytest — never by the model's own report.

```powershell
# Dry run: exercises the harness without llama-server.exe
.\.venv\Scripts\python.exe scripts\benchmark_models.py --mock --output-dir data\benchmarks

# Compare the KV-cache profiles
.\.venv\Scripts\python.exe scripts\benchmark_models.py `
  --profiles qwen35_9b_q8_64k,qwen35_9b_hybrid_86k,qwen35_9b_hybrid_96k `
  --output-dir data\benchmarks
```

`qwen35_9b_q8_64k` runs `q8_0/q8_0` at 64K, the hybrid profiles run
`q8_0/q4_0` at 86K and 96K. The harness reports the task pass rate, the
invalid tool calls, the retries, the TTFT, the tokens/second, the peak VRAM
(`pynvml`) and the estimated prompt tokens per profile, and writes
`report.json` plus a readable `report.md` comparison table.

---

## 10. Phase 3 boundaries

Deliberately **not** implemented yet — they belong to later phases:
MCP servers, Playwright, Windows desktop automation, LangGraph, background
schedulers and the Tauri Rust bindings. `AgentState` is the contract a future
LangGraph graph will wrap, and `frontend/src/config/env.ts` centralises every
URL so a Tauri sidecar can inject a dynamic port.
