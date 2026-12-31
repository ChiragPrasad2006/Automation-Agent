# Phase 9 implementation log

Base revision e0561a0. All verification uses the host MLops environment and isolated test data.

## Stage 1 — audit and repairs

1. [x] The llama manager already serialized start/swap and stopped once. The installed server advertises `--load-mode`. Added a cached compatibility probe, scrubbed environment, and cleanup on cancelled startup in `backend/providers/llama_manager.py`.
2. [x] Top-level tool description redaction and streamed wire-name joining/decoding already worked. Closed nested schema, literal environment secret, and remote endpoint redaction gaps. Close provider streams before releasing slots (`gateway.py`, `privacy.py`).
3. [x] Unknown profiles already returned HTTP 400 and the settings fixture already copied the models YAML. Fixed portable local labels without a KV suffix, implicit path fallback, and overwriting malformed YAML (`backend/api/routes/settings.py`).
4. [x] Fixed approval races, stale decisions, cancellation, deferral, artifact synchronization and loss of restrictions on restart. Added persisted policy/root/priority and resumption checks against live project denials. Internal probes now use scrubbed Job Objects. Cancellation signals command threads, Windows stdin works, desktop startup cleans up, and each MCP launcher joins its own job without enumerating unrelated children.
5. [x] Tauri used append after truncating on every boot and tolerated job assignment failure. Preserve log history, create the sidecar suspended, require Job Object assignment, then resume it. Reap it by handle on exit.
6. [x] Stage gate passed. Existing suite plus initial regressions passed (509 passed in 198.16s). Later focused reruns passed (34 audit/privacy tests and 2 MCP checks). Rust desktop tests passed (5) with an isolated temporary GNU toolchain. Ruff F,E9 passed.

## Stage 2 — implementation

1. [x] Installed discord.py 2.7.1 and confirmed psutil 7.2.2. Added both RAM profiles and dedicated GGUF paths. Profile launch, API switching and gateway dispatch check memory. Unknown telemetry defers guarded requests.
2. [x] Schema v7, probes, silent runs, memory limits and heartbeat alerts
3. [x] Cookbook harness, worktrees, evaluator, scheduler and REST
4. [x] EvidenceLens pack, isolated structured pipeline adapter, redacted artifacts and compact briefs
5. [x] Headless daemon and loopback CLI with shared operator status, approvals, cron commands and emergency stop
6. [x] Opt-in Discord gateway, guild and operator checks, 600-second approval views, status endpoint and redacted digests
7. [x] Integration review, offline regression tests, build and documentation

## Audit evidence

Line references use the final working tree.

| Area | Already correct | Repair and checks |
| --- | --- | --- |
| Local inference | One lock at `backend/providers/llama_manager.py:170`, swap delegates at line 296 | Cached help detection at line 44, cancellation at line 180 and job assignment at line 246. See `tests/test_audit_providers.py`. |
| Provider gateway | Existing descriptions were filtered. Streamed tool names concatenate and decode at `backend/providers/openai_compat.py:170,191`. | `backend/providers/gateway.py:85,182,246` and `backend/providers/privacy.py:101` cover literal secrets, nested schemas, remote endpoints and stream teardown. |
| Settings | `backend/api/routes/agents.py:61` returns HTTP 400. Existing tests used isolated configs. | `backend/api/routes/settings.py:179,325` preserves portable labels and refuses a missing target or unreadable config. See `tests/test_audit_settings.py`. |
| Approval and cancellation | SQLite stored pending calls. | `backend/core/state.py:86`, `backend/core/orchestrator.py:208,1286,1346,1365` and `backend/automation/worker.py:477` persist restrictions and synchronize resume, deferral and cancellation. See `tests/test_audit_runs.py`. |
| Child processes | Windows Job Object support existed. | `backend/execution/command_runner.py:172,300,474`, `backend/desktop/manager.py:207`, `backend/mcp/client.py:450` and `backend/mcp/stdio_launcher.py:10` supervise commands and isolate concurrent servers. |
| Desktop shell | Append mode followed an unwanted truncate. | `src-tauri/src/lib.rs:218,241,475,685` enforces job assignment before resume, handle-based teardown, environment filtering and persistent logs. |

## Phase 9 source map

| Feature | Main implementation |
| --- | --- |
| Configuration and offload | `requirements.txt`, `.env.example`, `config/models.yaml:152`, `backend/config.py`, `backend/providers/resource_scheduler.py:130`, `backend/providers/llama_manager.py:218`, `backend/providers/gateway.py:216`, `backend/providers/openai_compat.py:122`, `backend/api/routes/models.py` |
| Watchdog and memory | `backend/storage/db.py:291`, `backend/storage/repository.py`, `backend/automation/models.py`, `backend/automation/scheduler.py:152,249`, `backend/automation/worker.py:146,222,240,521`, `backend/core/context_builder.py:58`, `backend/api/routes/automations.py` |
| Cookbook | `backend/automation/harness.py:225,276,305,360,471,477`, `backend/automation/harness_workspace.py:70,127`, `backend/security/workspace.py:185`, `backend/api/routes/harness.py:34` |
| EvidenceLens | `backend/tools/packs.py:193`, `backend/tools/research_tools.py:116`, `backend/tools/evidencelens_entry.py`, `backend/security/policy.py` |
| Terminal and emergency stop | `backend/cli.py:59,94`, `backend/operator_service.py:90`, `backend/api/routes/operator_controls.py`, `backend/automation/scheduler.py:133` |
| Private gateway | `backend/integrations/discord_bot.py:32,79,266,330,406`, `backend/main.py:215,260` |

## Final verification

The first integration run reported one outdated seven-pack assertion. The updated
test requires all eight pack names, both research tools and default isolation.
A separate in-memory mutation changed the guard from `<` to `<=`. All eight
boundary cases caught it. No mutated source was written to disk.

The four `tests/test_phase9_*.py` modules cover the feature set offline.
Integration checks include a v6 database upgrade, a racing probe edit, memory
pressure after launch, Discord button decisions, a supervised research process
and an API approval across restart followed by a failed review and successful repair.

### Python

Both commands exited 0.

```text
D:\MLops\.venv\Scripts\ruff.exe check backend/ desktop_controller/ tests/ scripts/ --select F,E9
All checks passed!

D:\MLops\.venv\Scripts\python.exe -m pytest tests/ -q
585 passed in 143.78s (0:02:23)
```

### Frontend

From `frontend`, `npx tsc --noEmit` exited 0 without output. `npm run build`
also exited 0.

```text
> local-agent-frontend@0.1.0 build
> tsc -b && vite build

vite v5.4.21 building for production...
transforming...
✓ 61 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.45 kB │ gzip:  0.28 kB
dist/assets/index-D_RmIFMx.css   35.46 kB │ gzip:  6.48 kB
dist/assets/index-C63ogeWv.js   242.43 kB │ gzip: 69.98 kB
✓ built in 1.03s
```

### Native shell

An isolated GNU Rust toolchain ran the library tests offline with exit code 0.

```text
cargo +stable-x86_64-pc-windows-gnu test --lib --offline -j 4
test result: ok. 6 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.16s
```

`git diff --check` exited 0. Git reported only LF-to-CRLF conversion notices for
`backend/api/routes/settings.py` and `backend/providers/privacy.py`.

## Limits of verification

The installed llama-server help was inspected. No real model or CUDA load,
pagefile measurement, external reviewer, EvidenceLens provider, Discord connection
or interactive Tauri desktop session was used. Memory sampling and non-mmap
loading cannot guarantee that Windows never pages. The OS configuration is unchanged.
No source files were deleted, no database columns were removed and no commit or push was made.
