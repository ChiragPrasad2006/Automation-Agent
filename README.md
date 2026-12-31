# Automation-Agent — Phase 9

A local-first AI coding & automation platform.

FastAPI + SQLite + WebSockets backend bound strictly to `127.0.0.1`, a supervised
`llama.cpp` runtime, multi-provider gateway (Ollama, Our Free Model, NVIDIA NIM,
DSH, Gemini) with secret redaction and a circuit breaker, native SSRF-guarded web
search/fetch, Tree-sitter code intelligence, a serializable agent state machine
with a pause/resume approval flow, and a React + TypeScript + Vite frontend that
ships as a Tauri desktop app.

[Phase 9](#15-phase-9--headless-operation) adds a terminal daemon, supervised
Cookbook tasks, watchdog jobs, RAM-aware model loading, EvidenceLens research
and optional private Discord controls. See [implementation and verification](PHASE9_TODO.md).

**Phase 8** adds native web tools (`web.search`, `web.fetch`), Tree-sitter symbol
intelligence (`code.list_outline`, `code.find_symbol`, `code.find_references`),
multi-provider configs (Ollama, Our Free Model, NVIDIA NIM), real token-telemetry
benchmarking, `windows-mcp` templates, and Win32 Job Object process-tree safety
in the Tauri shell.

The [Phase 8 checklist](PHASE8_TODO.md) records earlier work.
Phase 7 checklist: [`PHASE7_TODO.md`](PHASE7_TODO.md).
Phase 6 checklist: [`PHASE6_TODO.md`](PHASE6_TODO.md).
Phase 2 checklist: [`PHASE2_TODO.md`](PHASE2_TODO.md).
Phase 1 checklist: [`PHASE1_TODO.md`](PHASE1_TODO.md).
Roadmap for later phases: [`Phases.txt`](Phases.txt).

---

## 1. Layout

```text
backend/
  main.py                 FastAPI entrypoint (127.0.0.1:8000) + lifespan hooks
  config.py               Pydantic settings + config/models.yaml loader
  api/routes/             health, models, sessions, runs, projects, skills, context,
                          automations (Phase 6), agents, memory, settings (Phase 7)
  api/ws.py               /ws/sessions/{session_id} structured event stream
  core/                   state, events, context_builder, orchestrator
  providers/              base, llama_manager, openai_compat, gemini, privacy, gateway,
                          resource_scheduler (Phase 6 priority/VRAM queue)
  automation/             models, worker, scheduler (Phase 6 background jobs)
  agents/                 models, registry, graph (Phase 7 LangGraph workflow)
  memory/                 models, manager, compaction (Phase 7 project memory)
  telemetry/              recorder (Phase 7 per-run metrics)
  execution/              win_job (shared Job Object), command_runner (safe runner)
  projects/               scanner, environment (interpreter), git_manager (checkpoints
                          + Phase 6 worktrees)
  security/               workspace (path/secret/ignore guard), policy (4-tier manager),
                          secrets (Phase 7 DPAPI vault)
  skills/                 models, manager (SKILL.md discovery, ranking, loading)
  tools/                  registry, builtin_phase1, filesystem, git_tools,
                          terminal_tools, phase2 (registration), packs, discovery, context,
                          automation_tools (Phase 6), memory_tools (Phase 7),
                          web_tools, code_intel (Phase 8)
  storage/                db (aiosqlite), repository
frontend/                 React 18 + TS + Vite (base './', Tauri-ready)
src-tauri/                the Tauri v2 desktop shell (Phase 7 + Phase 8 Job Object)
config/models.yaml        model profiles (llama.cpp, Ollama, OFM, NVIDIA NIM, DSH, Gemini)
config/mcp_servers.yaml   the 5 MCP server templates (Phase 4 + Phase 8)
config/agents.yaml        the multi-agent specialist profiles (Phase 7)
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
git clone https://github.com/ChiragPrasad2006/Automation-Agent.git
cd Automation-Agent

# Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install dependencies
python -m pip install -r requirements.txt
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

Optional local `llama.cpp` paths (leave blank if using cloud models or Ollama):

```dotenv
LLAMA_SERVER_PATH=C:/path/to/llama-server.exe
LOCAL_GGUF_PATH=C:/path/to/model.gguf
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
# From the repo root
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

### 3.3 Both at once (PowerShell launcher)

```powershell
# From the repo root — starts backend (:8000) and frontend (:5173) together; Ctrl+C stops both
.\scripts\run_dev.ps1
# Optional: open the browser automatically
.\scripts\run_dev.ps1 -OpenBrowser
```

Or run them in two separate PowerShell windows:

```powershell
# Window 1
cd <repo-root>
.\.venv\Scripts\Activate.ps1
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

# Window 2
cd <repo-root>\frontend
npm run dev
```

Or build and launch the standalone Tauri desktop `.exe` (requires Rust; `--features custom-protocol` embeds `frontend/dist` so Vite does not need to run separately):

```powershell
cd frontend; npm run build; cd ..\src-tauri; cargo build --release --features custom-protocol
.\target\release\local-agent-desktop.exe
```

*(If you run a plain debug `cargo build` without `--features custom-protocol`, Tauri connects to `http://127.0.0.1:5173`, so start `npm run dev` in `frontend/` first.)*

---

## 4. llama.cpp and the KV-cache profiles

The backend never starts `llama-server.exe` on its own. It is launched only when
you switch to a local profile from the **Models** panel in the UI (or
`POST /api/models/switch`). The process is created suspended and attached to a
Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, so a crash, a
model swap or a backend shutdown can never leave an orphan behind.

The three local `llama.cpp` profiles apply `q8_0/q8_0` **KV-cache** quantisation
(to your configured GGUF weight file, e.g. `Q4_K_M`) at 64K, 86K, and 96K context lengths:

| Profile id         | Flags                                                     | Context |
| ------------------ | --------------------------------------------------------- | ------- |
| `qwen35_9b_q8_64k` | `-ngl 99 -c 65536 -fa on -ctk q8_0 -ctv q8_0 --jinja`      | 64K     |
| `qwen35_9b_q8_86k` | `-ngl 99 -c 88064 -fa on -ctk q8_0 -ctv q8_0 --jinja`      | 86K     |
| `qwen35_9b_q8_96k` | `-ngl 99 -c 98304 -fa on -ctk q8_0 -ctv q8_0 --jinja`      | 96K     |

All three bind `--host 127.0.0.1 --port 8081`. The UI dynamically labels them using the `LOCAL_GGUF_PATH` filename stem (`<model> · KV Q8/Q8 · 64K/86K/96K`).

### 4.1 Testing KV Q8/Q8 (64K / 86K / 96K)

```powershell
# 1) Start the backend and open the UI, then pick "<model> · KV Q8/Q8 · 64K"
#    in the model dropdown. The backend launches llama-server with:
#      -ngl 99 -c 65536 -fa on -ctk q8_0 -ctv q8_0 --jinja --host 127.0.0.1 --port 8081

# 2) Watch the live VRAM pill in the header, and the server log:
Get-Content .\data\logs\llama-server-qwen35_9b_q8_64k.log -Tail 40

# 3) Switch to "<model> · KV Q8/Q8 · 86K" in the Models panel.
#    The old process is killed (Job Object) and a new one starts with:
#      -ngl 99 -c 88064 -fa on -ctk q8_0 -ctv q8_0 --jinja --host 127.0.0.1 --port 8081

# 4) Repeat for the 96K profile (-c 98304).

# 5) Confirm no orphan is left behind after switching:
Get-Process llama-server -ErrorAction SilentlyContinue
```

To change the GGUF path or the server binary without touching `.env`, edit
`config/models.yaml` — the `model_path_env` / `server_path_env` keys point at
the environment variables that hold the real paths.

### 4.2 Running llama-server manually (optional)

```powershell
C:\path\to\llama-server.exe `
  -m C:\path\to\model.gguf `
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
  -d "{\"root\": \"C:/path/to/MyProject\"}"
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
| GET    | `/api/automations/jobs` | The background automation jobs. |
| POST   | `/api/automations/jobs` | Create a job (trigger + least-privilege permissions). |
| GET/PATCH/DELETE | `/api/automations/jobs/{id}` | Read / update / delete a job. |
| POST   | `/api/automations/jobs/{id}/pause` | Pause a job (its trigger is disarmed). |
| POST   | `/api/automations/jobs/{id}/resume` | Resume a paused job. |
| POST   | `/api/automations/jobs/{id}/run-now` | Run a job immediately. |
| GET    | `/api/automations/jobs/{id}/runs` | The run history of a job. |
| GET    | `/api/automations/runs/{id}` | One automation run. |
| POST   | `/api/automations/runs/{id}/cancel` | Cancel an in-flight run. |
| GET    | `/api/automations/runs/{id}/artifacts` | The run artifact (summary, diff, logs). |
| GET    | `/api/automations/notifications` | The notifications (`?unread_only=true` filters). |
| POST   | `/api/automations/notifications/{id}/ack` | Acknowledge one notification. |
| GET    | `/api/automations/scheduler/status` | Queue depth and the active slots. |
| WS     | `/ws/sessions/{session_id}` | Structured event stream. |

Every WebSocket frame has the same shape:

```json
{ "type": "token.delta", "run_id": "run_…", "timestamp": "…", "payload": { "text": "…" } }
```

Event types: `run.started`, `step.started`, `token.delta`, `tool.proposed`,
`approval.required`, `tool.executed`, `run.completed`, `run.failed`,
`run.cancelled`, `run.resumed`, `checkpoint.created`, `pack.enabled`,
`skill.loaded`, `vram.update`, `automation.job_status`,
`automation.run_update`, `automation.notification`.

---

## 8. Tests and verification

```powershell
# Full pytest suite
.\.venv\Scripts\python.exe -m pytest tests/ -q

# Frontend typecheck and production build
cd frontend
npx tsc --noEmit
npm run build

# Lint (pyflakes rules)
.\.venv\Scripts\ruff.exe check backend/ desktop_controller/ tests/ scripts/ --select F,E9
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

# Compare the KV Q8/Q8 profiles (64K / 86K / 96K)
.\.venv\Scripts\python.exe scripts\benchmark_models.py `
  --profiles qwen35_9b_q8_64k,qwen35_9b_q8_86k,qwen35_9b_q8_96k `
  --output-dir data\benchmarks
```

`qwen35_9b_q8_64k`, `qwen35_9b_q8_86k`, and `qwen35_9b_q8_96k` all run `q8_0/q8_0` KV-cache quantisation at 64K, 86K, and 96K over your configured `LOCAL_GGUF_PATH` model (e.g. `Q4_K_M`). The harness reports the task pass rate, the
invalid tool calls, the retries, the TTFT, the tokens/second, the peak VRAM
(`pynvml`) and the estimated prompt tokens per profile, and writes
`report.json` plus a readable `report.md` comparison table.

---

## 10. Phase 4 — the unified MCP ecosystem

Phase 4 lets the agent use tools published by **MCP servers**.  A server's
tools are registered in the *same* `ToolRegistry` the native tools use, so
the orchestrator's core loop is unchanged — an MCP tool is validated,
tiered, approved and dispatched exactly like a built-in one.

### 10.1 Configuration

The server templates live in `config/mcp_servers.yaml`.  Five starters ship
with the project (three core + two Phase 8 `windows-mcp` templates), all **disabled** so a fresh checkout never needs `npx`, `uvx` or an API key to boot:

| server             | transport | command / url                                                                 | default tier |
|--------------------|-----------|-------------------------------------------------------------------------------|--------------|
| `context7`         | stdio     | `npx -y @upstash/context7-mcp`                                                | 0 (Read)     |
| `playwright`       | stdio     | `npx -y @playwright/mcp@latest`                                               | 2 (Execute)  |
| `github`           | stdio     | `npx -y @modelcontextprotocol/server-github`                                  | 2 (Execute)  |
| `windows_mcp`      | stdio     | `uvx --python 3.13 windows-mcp serve --transport stdio`                       | 2 (Execute)  |
| `windows_mcp_http` | http      | `http://127.0.0.1:8083/mcp`                                                   | 2 (Execute)  |

Enable a server by flipping `enabled: true` in the YAML, or through the
**MCP Servers** panel in the UI (or `PATCH /api/mcp/servers/{id}`).  The
YAML is the base; a configuration stored in SQLite overrides it field by
field, so a shipped template can be changed without editing the file.

The Playwright template deliberately carries **no** code-execution flags:
arbitrary JavaScript evaluation in the page stays disabled.

### 10.2 Secrets

Only the *names* of environment variables are stored — never the values:

```yaml
env_refs:
  - GITHUB_PERSONAL_ACCESS_TOKEN
```

The resolved value is read from the backend's environment at connect time
and injected into the child process (or the HTTP header).  It never reaches
the API response, the logs, the tool schemas or the model context; the UI
only ever shows a masked reference.

### 10.3 Permission tiers

Every MCP tool inherits the server's `default_tier` and can be overridden
per tool:

```yaml
tool_overrides:
  get_issue: { enabled: true, tier: 0 }
  list_issues: { enabled: true, tier: 0 }
```

| tier | name      | behaviour                                        |
|------|-----------|--------------------------------------------------|
| 0    | Read      | auto-executed                                    |
| 1    | Modify    | approval required                                |
| 2    | Execute   | approval required                                |
| 3    | Sensitive | approval required, never auto-approvable         |

The tiers are merged into the ordinary `PermissionManager`, so a project
can raise a tool's tier, put it on the auto-approve list or deny it — an
MCP tool is governed exactly like a native one.  A tool with tier ≥ 1 pauses
the run in `WAITING_APPROVAL`; the approval card shows a `MCP: <server_id>`
badge.

### 10.4 Using the tools

A connected server contributes a capability pack named `mcp.<server_id>`:

* `tools.list_packs` shows it as a toggleable pack,
* `tools.enable_pack("mcp.github")` pins it for the session,
* the tools are then called by their namespaced name, e.g.
  `mcp.github.list_issues`.

Every MCP result is wrapped in an untrusted-data envelope:

```json
{"source": "mcp", "server": "github", "untrusted_external_data": true, "content": {...}}
```

The content is *data*, never an instruction — a page or an issue body that
contains "ignore previous instructions" is reported, not obeyed.

### 10.5 API

| method   | path                                    | purpose                       |
|----------|-----------------------------------------|-------------------------------|
| `GET`    | `/api/mcp/servers`                      | list every server with status |
| `POST`   | `/api/mcp/servers`                      | add a custom server           |
| `PATCH`  | `/api/mcp/servers/{id}`                 | update config / tiers         |
| `DELETE` | `/api/mcp/servers/{id}`                 | disconnect and delete         |
| `POST`   | `/api/mcp/servers/{id}/connect`         | connect                       |
| `POST`   | `/api/mcp/servers/{id}/disconnect`      | disconnect                    |
| `POST`   | `/api/mcp/servers/{id}/reconnect`       | reconnect                     |
| `GET`    | `/api/mcp/servers/{id}/tools`           | inspect the discovered tools  |

### 10.6 Windows process safety

A local `stdio` server is spawned with a **scrubbed environment** (the
Windows base variables plus the referenced `env_refs` only — the raw
`os.environ` is never inherited) and is attached to a Windows Job Object,
so no orphan Node/Python process survives the backend exit.  The transport
lives in a dedicated task, which keeps the MCP SDK's `anyio` task groups
balanced across the HTTP handlers and the lifespan shutdown.

---

## 11. Phase 5 — isolated Windows desktop control service

Phase 5 adds an out-of-process Windows UI automation service (`desktop_controller/`)
supervised by `DesktopControllerManager` inside a `WindowsJobObject`:

* **Off by default:** start/stop it from the **Desktop: Off / On** pill in the
  header bar (or `POST /api/desktop/start` and `/api/desktop/stop`).
* **Localhost IPC auth:** bound strictly to `127.0.0.1` with a per-boot random
  bearer token (`DESKTOP_IPC_TOKEN`) passed via a scrubbed child environment.
* **Emergency stop:** click the red **STOP** button in the header bar, press
  `Ctrl+Alt+F12` globally on Windows, or call `POST /api/desktop/emergency-stop`
  to trip the kill switch (`423 Locked`) and cancel active desktop runs until
  explicitly reset via `POST /api/desktop/reset-kill-switch`.
* **Semantic first, coordinate fallback:** `desktop.*` tools under
  `PACK_DESKTOP` inspect windows and pruned UIA trees (Tier 0) and require user
  approval with a `Desktop Action` preview before semantic clicks, typing,
  hotkeys, or coordinate mouse actions (Tier 2).
* **Dry-run testing:** set `DESKTOP_DRY_RUN=1` to run the deterministic
  `DryRunDesktopDriver` without touching the real mouse or keyboard.

---

## 12. Phase 6 — background automation, priority VRAM queue and git worktrees

Phase 6 turns the agent into a **background worker** that never gets in the
user's way.

### Background jobs

* **Persistent scheduler** (`backend/automation/scheduler.py`) on
  `AsyncIOScheduler`, hydrated from SQLite (`automation_jobs`,
  `automation_runs`, `notifications` — schema v5) on every backend boot, so a
  restart never loses a job.
* **Four trigger types:** `cron` (five-field expression), `interval`
  (seconds), `manual` (Run Now only) and `file_watch` (a debounced
  `watchdog` observer that honours the workspace guard's ignore and secret
  rules).
* **Least privilege:** every job declares `read_files`, `write_files`,
  `execute_commands`, `desktop_control` and `use_worktree`.  The defaults
  are read-only; desktop control is off.
* **Unattended approval safety:** a background run that reaches a tool that
  needs approval **pauses** in `waiting_approval`, persists its state and
  raises an `automation.notification` — it never auto-approves a Tier 2/3
  action.
* **Artifacts:** every run writes `data/artifacts/auto_<run_id>.json` with
  the summary, the collected diff and the tool logs.

### Priority VRAM queue

`backend/providers/resource_scheduler.py` puts a priority queue in front of
the model slots:

| Priority | Meaning |
| --- | --- |
| `P1_INTERACTIVE` | a live user chat |
| `P2_ACTIVE_APPROVED` | a resumed `WAITING_APPROVAL` run |
| `P3_SCHEDULED` | a scheduled or event-driven background job |
| `P4_MAINTENANCE` | low-priority housekeeping |

* A waiting `P1`/`P2` request **jumps ahead** of a queued `P3`/`P4` request.
* The **VRAM guard** defers a background local slot when the free VRAM falls
  below `AGENT_BACKGROUND_VRAM_THRESHOLD_MB` (default 2048 MB) or an
  interactive run holds the GPU — a deferred run is postponed, not failed.
* Cloud providers bypass the local GPU lock but share a concurrency cap.
* A background worker yields the GPU between agent steps whenever an
  interactive request is waiting (`has_interactive_waiters()`).

### Git worktree isolation

A background job that may write files runs in its own worktree:

* `.agent_worktrees/<job_id>_<run_id>` on the branch
  `agent/auto/<job_id>/<run_id>` — the user's active working tree is never
  modified;
* the branch is preserved for review and the diff is collected into the run
  artifact;
* read-only jobs and non-git projects read the project root directly.

### Automations UI

The **Automations** item in the sidebar (with an unread-notification badge)
opens the jobs list: trigger summary, workspace, model profile, status badge
and *Run Now / Pause / Resume / Delete*.  Each job expands into its run
history with the status, the duration, the error/summary and a
**Worktree Diff / Artifact** viewer.  The notifications strip shows pending
approval runs with an **Acknowledge** button.

---

## 13. Phase 7 — LangGraph multi-agent, project memory, DPAPI secrets, telemetry, Tauri

Status: see [`PHASE7_TODO.md`](PHASE7_TODO.md) for the tracked checklist.
456 tests pass (432 from Phase 1–6 + 24 new Phase 7 tests).

### 13.1 Multi-Agent mode

The chat input bar has a **Single Agent / Multi-Agent** toggle.  The single-agent
path stays on the fast custom `Orchestrator`; the multi-agent path runs the
LangGraph graph in `backend/agents/graph.py`:

```text
plan -> delegate_research -> delegate_code -> delegate_review -> synthesize
```

Every specialist delegates through the **existing** orchestrator machinery — the
same gateway, the same tool registry, the same project policy and the same
resource scheduler.  The secret redaction, the permission tiers, the approval
flow and the VRAM priority therefore apply unchanged inside a multi-agent run:

* a specialist's tool call goes through the ordinary tool handler, so a Tier 1+
  call pauses the run for your approval;
* a specialist only sees the packs of its own profile **intersected** with the
  packs the session has enabled, and the tools the project policy denies are
  filtered out;
* a **local** specialist takes one of the single local GPU slots and runs one
  question at a time; a **cloud** specialist takes a cloud slot and its questions
  run concurrently.

The specialists are configured in [`config/agents.yaml`](config/agents.yaml)
(`researcher`, `coder`, `reviewer`, `desktop`) and can be edited at runtime
through `GET`/`PATCH /api/agents/profiles`.  The chat timeline shows a step
indicator per specialist, and the run emits the typed events
`agent.workflow_started`, `agent.specialist_started`,
`agent.specialist_completed` and `agent.workflow_completed`.

### 13.2 Project memory & session compaction

The **Settings → Memory** tab manages the durable facts of the workspace
(architecture rules, conventions, known issues, decisions).

* A fact is **proposed** first.  `memory.propose_fact` is a Tier 1 tool that
  needs an approval and can never be auto-approved, so a model can never write
  a fact straight into its own prompt.
* Only the **approved** facts are injected into the pinned context section.
  The block is sorted by `(category, id)` and carries no identifier and no
  timestamp, so the KV-cache prefix stays reusable.
* **Session compaction** (`POST /api/sessions/{id}/compact`) summarizes the
  older turns into `sessions.compacted_summary` — with the deterministic
  extractive summary by default, or with the model on request — and drops the
  compacted rows so the context budget is reclaimed.

### 13.3 DPAPI secret vault

The **Settings → Secrets** tab stores the API keys encrypted with the Windows
Data Protection API, bound to your Windows account:

```powershell
# The vault file is data/secrets.dpapi.json — it holds base64 ciphertext only.
# The API returns the names and a mask, never the values.
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8000/api/settings/secrets/DSH_API_KEY `
  -ContentType 'application/json' -Body '{"value":"sk-..."}'
```

The vault takes precedence over the `.env` / environment value of the same
name, and every stored value is registered with the redactor automatically — it
is redacted from the next request onwards.

### 13.4 Telemetry & config import/export

The **Settings → Telemetry** tab shows the per-profile metrics of the finished
runs: the runs, the success rate, the average TTFT, the average tokens/second
and the peak VRAM.  The token counts come from the provider when it reports
them and from the context builder's estimator otherwise.

**Export** writes the model profiles (without their API keys), the agent
profiles, the MCP server templates, the project memory and the permission
policies to a JSON file.  **Import** applies such a file.  A raw secret is
never part of an export — the vault is local to the machine.

### 13.5 Tauri desktop shell

`src-tauri/` wraps the SPA and the backend as an installable Windows app:

```powershell
# The Rust toolchain is required (https://rustup.rs).
cd src-tauri
cargo check
cargo tauri build
```

The shell picks a free localhost port (8000 preferred), spawns
`python -m backend.main` in a background thread through the resolved Python interpreter
(`LOCAL_AGENT_PYTHON` in env/`.env`, `.venv`, `venv`, `VIRTUAL_ENV`, `CONDA_PREFIX`, or a `PATH`/`py` Python with backend deps) so the desktop window never blocks, polls `/api/health`, and exposes
`get_backend_url` + `get_backend_status`. `frontend/src/config/env.ts` detects Tauri through
`window.__TAURI_INTERNALS__`, waits for backend readiness non-blockingly, and resolves the dynamic port before the first
API call — the regular browser mode is completely unaffected. Closing the
window kills the backend, which tears down the `llama-server.exe`, MCP server
and desktop-controller children through their Job Objects.

> **Note:** `cargo check` and `cargo build` pass cleanly with the `stable-x86_64-pc-windows-gnu`
> toolchain (`rustc 1.100.1`, using `crate-type = ["rlib"]` in `src-tauri/Cargo.toml`).
> Building with the `x86_64-pc-windows-msvc` target additionally requires the Windows 10/11 SDK (`kernel32.lib`).

---

## 14. Phase 8 — Polish, Native Web Tools, Tree-sitter, Multi-Provider & MCP Templates

Status: see [`PHASE8_TODO.md`](PHASE8_TODO.md) for the tracked checklist.

### 14.1 `ripgrep` (`rg`) & Python dependencies

```powershell
# Install ripgrep if missing on PATH
winget install --id BurntSushi.ripgrep.MSVC -e --accept-package-agreements --accept-source-agreements

# Sync Phase 8 dependencies (ddgs, beautifulsoup4, tree-sitter, tree-sitter-language-pack)
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 14.2 Multi-provider `.env` configuration & wire-safe tool names

`config/models.yaml` configures local `llama.cpp` (`q8_0/q8_0` only), local **Ollama**, **Our Free Model** (`Ebony-Vinyl/dsh-our-free-model`), **NVIDIA NIM**, **DSH**, and **Gemini**. API keys are resolved from the DPAPI `WindowsSecretStore` first and `.env` second; cloud providers pass through `privacy.py` secret redaction while local profiles (`llama.cpp`, `ollama_local`) stay local-only.

Provider adapters (`backend/providers/openai_compat.py` and `gemini.py`) reversibly map dotted canonical tool names (`code.find_references`, `mcp.windows_mcp.DisplayInventory`) to gateway-safe `^[a-zA-Z0-9_-]+$` identifiers (`code__find_references`, `mcp__windows_mcp__DisplayInventory`) at the wire boundary while keeping canonical dotted names in `ToolRegistry`, `Orchestrator`, `AgentState`, and SQLite.

```dotenv
# Local Ollama (OpenAI-compatible)
OLLAMA_API_URL=http://127.0.0.1:11434/v1
OLLAMA_API_KEY=ollama
OLLAMA_MODEL=qwen3.5:9b

# Our Free Model (use http://127.0.0.1:18899/v1 for DSH plugin local forward)
OFM_API_URL=http://127.0.0.1:18900/v1
OFM_API_KEY=your-ofm-local-forward-key
OFM_DEEPSEEK_MODEL=deepseek-v4.1-flash-free
OFM_HY4_MODEL=hy4-flash-free
OFM_BIG_PICKLE_MODEL=big-pickle

# NVIDIA NIM
NVIDIA_NIM_API_URL=https://integrate.api.nvidia.com/v1
NVIDIA_NIM_API_KEY=nvapi-your-key-here
NVIDIA_NIM_MODEL=minimaxai/minimax-m3.1-flash
```

### 14.3 Native `web.*` & Tree-sitter `code.*` tools

* **`PACK_WEB` (`web`, Tier 0 Read):**
  * `web.search(query, max_results=5)` — `ddgs.DDGS().text(...)`, tagged `untrusted_external_data: true`.
  * `web.fetch(url, max_chars=12000)` — `httpx` + `BeautifulSoup` extraction (strips `<script>`, `<style>`, `<nav>`, `<noscript>`), strict SSRF guard (blocks loopback, link-local, RFC1918 private IPs, and non-HTTP schemes across redirects), 15-minute in-memory + SQLite TTL cache.
  * Pre-classifier keywords: `search the web`, `look up online`, `fetch url`, `http://`, `https://`.
* **`PACK_CORE` (`code.*`, Tier 0 Read via `WorkspaceGuard`):**
  * `code.list_outline(path)` — Tree-sitter symbol outline for Python (with `ast` fallback), TypeScript, TSX, JavaScript, Rust, and JSON.
  * `code.find_symbol(name, path=".", kind=None)` — workspace symbol definition search (capped at 30 hits).
  * `code.find_references(symbol, path=".")` — word-boundary `\b<symbol>\b` reference search via `rg` (or Python regex fallback), excluding comments and ignored/secret paths (capped at 50 hits).

### 14.4 `windows-mcp` templates & Tauri build

`config/mcp_servers.yaml` includes two disabled-by-default templates:
* `windows_mcp` (`stdio`): `uvx --python 3.13 windows-mcp serve --transport stdio` (`default_tier: 2`, `DisplayInventory`, `Screenshot`, and `Snapshot` overridable to Tier 0).
* `windows_mcp_http` (`http`): `http://127.0.0.1:8083/mcp` (`uvx --python 3.13 windows-mcp serve --transport streamable-http --host 127.0.0.1 --port 8083`).

`src-tauri/src/lib.rs` resolves `LOCAL_AGENT_ROOT` (or walks up from the executable / current directory to find `backend/main.py`) and finds Python via `LOCAL_AGENT_PYTHON` (env or `.env`), `.venv`, `venv`, `VIRTUAL_ENV`, `CONDA_PREFIX`, or `PATH`/`py -3`, strips any stray `PYTHONPATH` before spawning the backend on a background thread (capturing logs to `data/logs/backend-desktop.log` so startup never freezes the UI), attaches the spawned Python backend to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), and tears down the entire process tree on `ExitRequested` / `Exit`.

```powershell
# Build standalone Tauri desktop shell (produces target/release/local-agent-desktop.exe)
cd frontend; npm run build; cd ..\src-tauri
cargo build --release --features custom-protocol
cd ..

# Opt-in live MCP and Tauri smoke verification
.\.venv\Scripts\python.exe scripts\verify_live_mcp_and_tauri.py --mcp
.\.venv\Scripts\python.exe scripts\verify_live_mcp_and_tauri.py --tauri
```

## 15. Phase 9 — Headless operation

### Start a local daemon

From the repository root in PowerShell, run one backend against the database.
Stop the Tauri-managed backend first if it already owns the same database.

```powershell
$py = 'D:\MLops\.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt
& $py -m backend.cli daemon --host 127.0.0.1 --port 8000
```

Open another PowerShell in the same folder. The client talks to the running
loopback API. For a different port, put `--port 8181` before the client command.

```powershell
$py = 'D:\MLops\.venv\Scripts\python.exe'
& $py -m backend.cli status
& $py -m backend.cli cron list
& $py -m backend.cli approvals list
```

### Run a Cookbook task

Configure a worker and a separate cloud reviewer first. The reviewer defaults to
`ofm_deepseek_v41_flash` and must have no fallback. The reviewer receives a
redacted diff, task, rubric and check output. Only use projects whose code may
be shared with that provider. Redaction cannot identify every confidential detail.

```powershell
$project = 'C:\work\my-project'
$task = & $py -m backend.cli task init "Add a CSV export and tests" --project $project --pytest --expect export.py | ConvertFrom-Json
& $py -m backend.cli task run $task.task_id
& $py -m backend.cli approvals list
# After inspecting the write preview, use the run ID from the list.
$runId = Read-Host 'Run ID to approve'
& $py -m backend.cli approvals approve $runId
& $py -m backend.cli task status $task.task_id
```

Replace angle-bracket placeholders before running commands. Use `approvals reject <run_id>`
to decline a change, or `task step <task_id>` for one attempt. Approval state
survives a restart. A standalone run continues after approval. Reissue
`task run <task_id>` to retry deferred work. A deferred review reuses the worker output.

* `task init` accepts a registered project ID or directory, `--profile`,
  `--review-profile`, repeated `--expect` paths and optional `--pytest`.
  Enable pytest only for trusted code. The process runs as your Windows user.
* Git worktrees start at committed HEAD. Uncommitted edits stay in the original
  checkout. Other directories get an isolated snapshot and Git baseline.
  Inspect the returned `worktree` path before integrating changes. Nothing merges
  or pushes automatically.
* Each attempt uses a fresh session, at most 12 steps and a 16K context limit.
  The worker receives a single deliverable, a progress excerpt and five recent
  commits. Writes require approval. Checks include a nonempty diff, Git whitespace
  checks, expected files and optional pytest. Both deterministic checks and the
  reviewer must pass. Two failed attempts escalate and preserve the workspace.
* The worktree contains `.agent_harness/<task_id>/tasks.json`, `progress.md` and
  `rubric.json`. The REST equivalents are `POST /api/harness/init`,
  `POST /api/harness/{task_id}/step`, `POST /api/harness/{task_id}/run-all`
  and `GET /api/harness/{task_id}/status`.

### Schedule a watchdog

Create a job through `POST /api/automations/jobs`. Replace the project ID and
review the probe before enabling it. A probe runs with your account's privileges.

```json
{
  "name": "Build health",
  "project_id": "your_project_id",
  "prompt": "Summarize new failures",
  "trigger_type": "interval",
  "trigger_config": {"seconds": 300},
  "no_agent": true,
  "no_agent_gate_script": "scripts/health.py",
  "permissions": {"execute_commands": true},
  "expected_interval_minutes": 10,
  "allow_memory": false
}
```

The scheduler pins the script hash. Resubmit the script path after reviewing any
changes. The approved snapshot runs with the project as its working directory,
a scrubbed environment and a 60-second timeout. Use paths relative to the working
directory. Empty stdout or `NO_ISSUES` finishes silently at zero tokens. Other
stdout becomes untrusted input. A final `[SILENT]` suppresses alerts. Memory
writes require an explicit grant. Pinned project and preference data are capped
at 2,200 and 1,375 characters respectively.

Set `harness_task_id` to schedule an initialized task with `read_files`,
`write_files` and `use_worktree` permissions. Pytest also requires
`execute_commands`. A scheduled approval completes the current checkpoint.
Remaining work resumes on the next tick. Missed heartbeats are checked every
30 seconds for active, non-manual jobs. The alert can repeat after a restart.

Use `cron pause <id>`, `cron resume <id>` or `cron run <id>`.
`kill` cancels active runs, pauses jobs and trips the desktop kill switch.
Restart the daemon to clear the scheduler stop, then resume selected jobs.
The CLI does not expose a network listener beyond loopback.

### Model memory limits

Set `LOCAL_MOE_GGUF_PATH` for `qwen35_35b_a3b_iq4xs` or
`LOCAL_GLM_GGUF_PATH` for `glm47_flash_iq4xs` along with `LLAMA_SERVER_PATH`.
Configure `LOCAL_GGUF_PATH` for the smaller `qwen35_9b_q8_86k` fallback.
The manager probes the binary for `--load-mode none` or legacy `--no-mmap`.
Both guarded profiles require at least 11,500 MiB available RAM and 5,500 MiB
free VRAM, plus a combined size check for the GGUF and 1 GiB headroom.
Missing readings or insufficient capacity trigger fallback or deferral.
Explicit model switching reports a refusal. A running guarded model is unloaded
on observed loss of headroom (1 GiB RAM or 256 MiB VRAM) or missing telemetry.
Check `status` for the reason. Sampling cannot guarantee zero Windows paging
between checks. The application leaves the system pagefile settings alone.

### Optional integrations

* **EvidenceLens** uses a trusted Research-Agent checkout in `RESEARCH_AGENT_PATH`
  and its interpreter in `RESEARCH_AGENT_PYTHON`. Install that project's dependencies
  in the selected environment. The adapter supports `src/evidencelens/pipeline.py`
  or a `research_agent.py` that reads JSON from stdin and returns JSON on stdout.
  Provider keys are limited to `NVIDIA_NIM_API_KEY`, `OPENROUTER_API_KEY`,
  `EXA_API_KEY` and `TAVILY_API_KEY` from DPAPI or the environment.
  The research pack exposes `research.verify_claim` and `research.deep_brief`.
  Reports are untrusted. Full redacted results are stored beside the database
  in `artifacts/research_<id>.json`. The model sees fewer than 4,000 characters.
* **Private Discord** starts with `daemon --discord` or `AGENT_DISCORD_ENABLED=true`.
  Save `DISCORD_BOT_TOKEN` in the DPAPI vault and configure
  `ALLOWED_DISCORD_USER_ID`, `ALLOWED_DISCORD_GUILD_ID`, `DISCORD_REPORTS_CHANNEL_ID`
  and `DISCORD_APPROVALS_CHANNEL_ID` from `.env.example`. Restrict both channels
  to the operator and bot. Without a token or valid IDs the gateway stays off.
  Use `GET /api/integrations/discord/status` to check the outbound connection.
  The private guild supports `/status`, `/run`, `/task`, `/cron`, `/approvals`,
  `/research` and `/kill`. Use registered project IDs. Approval buttons expire in 600 seconds.
  Pending decisions remain available through the CLI.

---

## 16. Phase 10 — Thinking Models, Expanded Output & Full EvidenceLens

See [`PHASE10_TODO.md`](PHASE10_TODO.md) for the tracked checklist and gate status.

### Post-reboot baseline (`i7-12700K` · 16 GB DDR5 · RTX 5060 Ti 8 GB on iGPU display)

- **RAM:** `16,125.4 MB` total, `7,657.7 MB` used (`47.5%`), `8,467.7 MB` available
- **Swap:** `16,384.0 MB` total, `1.1 MB` used (`0.0%`)
- **RTX 5060 Ti VRAM:** `8,151.0 MB` total, `260.0 MB` used, `7,891.0 MB` free
- **Combined free `RAM + VRAM`:** `16,358.7 MB` (~15.98 GiB)
- **Disk `D:\`:** `119.78 GB` free (`D:\models\Qwen3.5-9B-Q4_K_M.gguf` `5.24 GB` present; no `Qwen3.5-35B-A3B` GGUF downloaded yet)
- **`llama-server.exe`:** `version: 1.1.1-dev (build 13075, commit c0bdc415b)` (`--load-mode none`, `--n-cpu-moe`, `--fit off`, `--reasoning`, `--reasoning-format deepseek`, `--reasoning-budget`)

### `qwen35_35b_a3b_think_32k` profile & reasoning streaming

- Adds `qwen35_35b_a3b_think_32k` in `config/models.yaml` (`ctx_size: 32768`, `kv_cache: q8_0/q8_0`, `--n-cpu-moe 29`, `no_mmap: true`, `enable_thinking: true`, `max_output_tokens: 8192`, `thinking_budget_tokens: 4096`, `min_free_ram_mb: 9500`, `min_free_vram_mb: 6500`, `fallback_profile_id: qwen35_9b_q8_86k`).
- Updates `qwen35_35b_a3b_iq4xs` (16K non-thinking) to `--n-cpu-moe 29` and `min_free_ram_mb: 9500`; all `qwen35_9b_q8_*` and cloud profiles are unchanged.
- `OpenAICompatProvider` parses `delta.reasoning_content` into `DeltaType.REASONING` (`ProviderDelta.reasoning_text`) without mixing thoughts into assistant `content`, and forwards `thinking_budget_tokens` only on local `llama.cpp` profiles when thinking is not disabled.
- `Orchestrator` emits `reasoning.delta` WebSocket events separately from `token.delta`; `ChatTimeline.tsx` renders them in a collapsed `<details>` **Thinking** block.
- `CookbookHarness._json()` continues passing `enable_thinking=False` and `response_schema` with `max_tokens=2048`.

### Full EvidenceLens integration

- **REST API** (`backend/api/routes/research.py`):
  - `POST /api/research/verify` (`{"claim", "max_sources": 5, "depth": "fast|quick|standard|deep"}`)
  - `POST /api/research/brief` (`{"topic", "depth": "fast|quick|standard|deep"}`)
  - `GET /api/research/reports` (list persisted `data/artifacts/research_*.json` metadata)
  - `GET /api/research/reports/{artifact_id}` (single-segment `commonpath`-validated, redacted read)
- **CLI** (`backend/cli.py`):
  - `python -m backend.cli research verify "<claim>" [--depth fast|quick|standard|deep] [--max-sources N]`
  - `python -m backend.cli research brief "<topic>" [--depth fast|quick|standard|deep]`
  - `python -m backend.cli research list`
  - `python -m backend.cli research show <artifact_id>`
  - `python -m backend.cli task init "<goal>" --project <path> --enable-research`
- **Discord:** `/research <query> [mode: verify|brief] [depth: fast|standard]` (gated by `authorize_interaction`, chunked `< 1900` chars).
- **Multi-agent & UI:** `config/agents.yaml` grants `research` pack to `researcher`; `ChatTimeline.tsx` renders compact citation cards (verdict badge, artifact ID, unverified-citation warnings, clickable primary source links) for `research.verify_claim` and `research.deep_brief`.
- **Consistency guard:** Flags any URL, `PEP N`, or `RFC N` cited in `strongest_point` that is absent from retrieved `primary_sources` under `unverified_citations`.

