# Phase 10 TODO — Post-Reboot Memory Audit, MoE Thinking & EvidenceLens Integration

Repo: `C:\Users\Kmai1\Documents\GitHub\Automation-Agent` (base: `main` @ `c1f6780`)

## Checkpoint 1 — Post-Reboot Memory Audit & `Qwen3.5-35B-A3B` 32K Thinking Setup
- [x] Capture post-reboot RAM, swap, RTX 5060 Ti VRAM, disk `D:\`, and top processes
  - RAM: `16,125.4 MB` total, `7,657.7 MB` used (`47.5%`), `8,467.7 MB` available
  - Swap: `16,384.0 MB` total, `1.1 MB` used (`0.0%`), `16,382.9 MB` free
  - RTX 5060 Ti VRAM: `8,151.0 MB` total, `260.0 MB` used, `7,891.0 MB` free (display confirmed off dGPU)
  - Combined free `RAM + VRAM`: `16,358.7 MB` (~15.98 GiB)
  - Disk `D:\`: `214.65 GB` total, `94.86 GB` used, `119.78 GB` free
- [x] Inspect unwanted running apps (no browser/Discord/Steam/Slack/Ollama running; only Antigravity + Windows shell + active MCP servers)
- [x] Check `D:\models\` and `Downloads` for `Qwen3.5-35B-A3B` GGUF
  - Found only `D:\models\Qwen3.5-9B-Q4_K_M.gguf` (`5.24 GB`). Missing `Qwen3.5-35B-A3B` GGUF.
  - **Gate pause (no >15 GB download without confirmation):** `IQ4_XS` (~16.4 GB) / `UD-IQ4_XS` (~17.5 GB) exceed current combined free `RAM + VRAM` (`16,358.7 MB`) before KV cache & compute headroom. Confirm quant (`IQ3_XXS`/`UD-IQ3_XXS`/`IQ3_XS` vs `IQ4_XS` with IDE closed) before downloading.
- [x] Probe `D:\llama.cpp\llama-server.exe --version` and `--help`
  - Version: `1.1.1-dev (build 13075, commit c0bdc415b)`, Clang 22.1.8 Windows x86_64
  - Confirmed flags: `--load-mode none`, `--n-cpu-moe`, `--fit off`, `--flash-attn on`, `-ctk q8_0`, `-ctv q8_0`, `-np 1`, `-t 8`, `-c 32768`, `-ub 2048`, `--jinja`, `--temp`, `--top-p`, `--top-k`, `--min-p`, `--reasoning`, `--reasoning-format`, `--reasoning-budget`, `--reasoning-budget-message`, `--reasoning-preserve`
- [x] Add `qwen35_35b_a3b_think_32k` profile in `config/models.yaml` and update `.env.example`
- [ ] Live smoke benchmarks (blocked until `Qwen3.5-35B-A3B` GGUF is confirmed and downloaded):
  - [ ] Thinking + long output (>1,500 tokens)
  - [ ] Tool calling with thinking enabled (1-turn + 2-turn)
  - [ ] Long-context needle @ 24K–28K prompt tokens
  - [ ] Empirical `--n-cpu-moe` sweep (`32 -> 34 -> 36 -> 38`) and zero-swap verification

## Checkpoint 2 — First-Class Thinking & Large-Output Backend Wiring
- [x] Extend `ModelProfile` (`backend/config.py`) with `max_output_tokens` and `thinking_budget_tokens`
- [x] Extend `ProviderDelta` (`reasoning_text`, `DeltaType.REASONING`) and `ChatRequest` (`thinking_budget_tokens`) in `backend/providers/base.py`
- [x] Parse `delta.reasoning_content` and forward `thinking_budget_tokens` on local `llama.cpp` profiles in `backend/providers/openai_compat.py`
- [x] Wire `max_output_tokens` and `thinking_budget_tokens` through `backend/providers/gateway.py`
- [x] Add `EventType.REASONING_DELTA = "reasoning.delta"` in `backend/core/events.py`
- [x] Emit `reasoning.delta` separately from `token.delta` and honor profile output/budget controls in `backend/core/orchestrator.py`
- [x] Confirm `CookbookHarness._json()` continues passing `enable_thinking: False` + `response_schema`
- [x] Render minimal collapsed `<details>` Thinking block in `frontend/src/components/ChatTimeline.tsx`
- [x] Add unit tests in `tests/test_phase10_moe_thinking.py`

## Checkpoint 3 — Complete EvidenceLens (`Research-Agent`) Integration
- [x] Harden `backend/tools/research_tools.py` (`fast`/`quick`/`standard`/`deep` modes, structured claims + primary source details + caveats + deterministic `unverified_citations`, `GEMINI_API_KEY`, report listing/reading with `commonpath` + `SecretRedactor`)
- [x] Add REST API `backend/api/routes/research.py` and mount in `backend/main.py`
- [x] Update `config/agents.yaml` so `researcher` includes `research` pack and instructions
- [x] Add `enable_research: bool = False` to Cookbook `Options` / `_policy()` / `_start()`
- [x] Add `research` CLI subcommands (`verify`, `brief`, `list`, `show`) in `backend/cli.py`
- [x] Add `/research` Discord slash command in `backend/integrations/discord_bot.py` & `backend/operator_service.py`
- [x] Add compact EvidenceLens citation card in `frontend/src/components/ChatTimeline.tsx`
- [x] Add unit tests in `tests/test_phase10_evidencelens_full.py`
- [x] Live verification: `POST /api/research/verify` (HTTP 200, `research_5ced6a2f2f9d`), CLI `research verify` (rc 0, `research_2419f6ab536e`), `research list` (rc 0), 10 artifacts scanned with 0 secret leaks, 0 real orphan processes

## Verification Gates
- [x] `D:\MLops\.venv\Scripts\ruff.exe check backend/ desktop_controller/ tests/ scripts/ --select F,E9` (`All checks passed!`)
- [x] Targeted Phase 9/10 pytest run (`63 passed in 14.70s`)
- [x] Full `D:\MLops\.venv\Scripts\python.exe -m pytest tests/ -q` (`602 passed in 120.72s`)
- [x] `cd frontend && npx tsc --noEmit && npm run build` (built cleanly in 529 ms)
- [x] Update `README.md` with measured baseline, thinking profile, and EvidenceLens usage
