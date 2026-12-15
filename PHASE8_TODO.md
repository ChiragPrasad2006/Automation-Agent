# Phase 8 — Polish, Native Web Tools, Tree-sitter Code Intelligence, Multi-Provider Config & MCP Templates

## Checklist

### 1. Dependencies & `rg` Setup
- [x] Add `ddgs>=9.0`, `beautifulsoup4>=4.12`, `tree-sitter>=0.23`, `tree-sitter-language-pack>=0.7` to `requirements.txt` and install into `D:\MLops\.venv`
- [x] Check `rg.exe` on PATH; install via `winget` (`BurntSushi.ripgrep.MSVC` 16.0.0 installed cleanly)

### 2. Multi-Provider Config & `.env.example`
- [x] Keep only `q8_0/q8_0` `llama.cpp` profiles in `config/models.yaml` (`qwen35_9b_q8_96k`, `qwen35_9b_q8_86k`, `qwen35_9b_q8_64k`); remove `q8_0/q4_0` hybrid profiles
- [x] Add `ollama_local` (local, OpenAI-compat), `ofm_deepseek_v41_flash`, `ofm_tencent_hy4_flash`, and `nvidia_minimax_m31_flash` to `config/models.yaml` (preserving `deepseek_v41_flash_dsh` and `gemini_cloud`)
- [x] Update `.env.example`, `backend/config.py`, `backend/providers/gateway.py`, `backend/api/routes/models.py`, and `backend/tools/builtin_phase1.py` (DPAPI vault first, `.env`/env fallback second; local Ollama stays unredacted, cloud providers pass through `privacy.py`)

### 3. Benchmark `Avg tok/s` Telemetry Fix
- [x] Update `scripts/benchmark_models.py` to accumulate `ProviderDelta.completion_tokens` / `prompt_tokens` and `gen_ms` (falling back to `chars / 3.8` only if provider omits usage)
- [x] Update default `--profiles` in `scripts/benchmark_models.py` to remove deleted hybrid profile

### 4. Native Web Search & Fetch (`PACK_WEB = "web"`)
- [x] Implement `backend/tools/web_tools.py` (`web.search`, `web.fetch`) with strict SSRF guard, SQLite/in-memory 15m TTL cache, and `untrusted_external_data: True` tagging
- [x] Register `PACK_WEB = "web"` + pre-classifier keywords in `backend/tools/packs.py`, tier mappings in `backend/security/policy.py`, and tool registration in `backend/main.py`

### 5. Tree-sitter Code Intelligence (`PACK_CORE`)
- [x] Implement `backend/tools/code_intel.py` (`code.list_outline`, `code.find_symbol`, `code.find_references`) supporting Python (including top-level `assignment` nodes in Tree-sitter 0.23+ and `ast` fallback), TypeScript, TSX, JavaScript, Rust, JSON (with `rg`/regex references)
- [x] Enforce `WorkspaceGuard` secret/ignore filtering and register under `PACK_CORE` (Tier 0)

### 6. MCP Templates & Tauri Process-Tree Safety
- [x] Add `windows_mcp` (`stdio`, `serve --transport stdio`) and `windows_mcp_http` (`http`) templates (disabled by default, with `DisplayInventory`/`Screenshot`/`Snapshot` Tier 0 overrides) to `config/mcp_servers.yaml`
- [x] Harden `src-tauri/src/lib.rs` on Windows with a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), `PYTHONPATH` removal for the spawned backend, and clean `Exit` / `ExitRequested` process-tree teardown; set `crate-type = ["rlib"]` in `src-tauri/Cargo.toml` for Windows GNU builds

### 7. Tests, Verification Script, Docs & Sanity Checks
- [x] Add `tests/test_web_tools.py`, `tests/test_code_intel.py`, `tests/test_phase8_providers_and_benchmark.py` (and update `tests/test_phase3_api.py` for `PACK_WEB`)
- [x] Add `scripts/verify_live_mcp_and_tauri.py` (`--mcp`, `--tauri`)
- [x] Update `README.md` and `.gitignore` for Phase 8
- [x] Verify `ruff` (`--select F,E9`), full `pytest` suite (485 passed), `npx tsc --noEmit && npm run build`, `cargo build` + Tauri sidecar cleanup (0 orphan processes), and live `McpManager` smoke tests (`context7`, `playwright`, `windows_mcp`, `windows_mcp_http`)
