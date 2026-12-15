"""Live smoke-test harness for MCP servers and Tauri desktop shell (Phase 8).

Opt-in verification helper meant to be run manually or by Antigravity Hydrogen:

    D:\\MLops\\.venv\\Scripts\\python.exe scripts/verify_live_mcp_and_tauri.py --mcp
    D:\\MLops\\.venv\\Scripts\\python.exe scripts/verify_live_mcp_and_tauri.py --tauri
    D:\\MLops\\.venv\\Scripts\\python.exe scripts/verify_live_mcp_and_tauri.py --all
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.config import get_settings  # noqa: E402
from backend.mcp.client import McpClient  # noqa: E402
from backend.mcp.manager import load_config_file  # noqa: E402


async def verify_mcp_servers(
    only_servers: Sequence[str] | None = None,
    timeout_s: float = 30.0,
) -> list[dict[str, Any]]:
    """Connect to configured MCP templates, list tools, and cleanly disconnect."""
    settings = get_settings()
    configs = load_config_file(settings.resolved_mcp_config())
    selected = set(only_servers or [])
    results: list[dict[str, Any]] = []

    for cfg in configs:
        if selected and cfg.server_id not in selected:
            continue
        client = McpClient(cfg)
        started = time.perf_counter()
        try:
            state = await asyncio.wait_for(client.connect(), timeout=timeout_s)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            results.append(
                {
                    "server_id": cfg.server_id,
                    "transport": cfg.transport.value,
                    "status": state.status.value,
                    "tool_count": len(state.discovered_tools),
                    "error": state.last_error,
                    "elapsed_ms": elapsed_ms,
                }
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                {
                    "server_id": cfg.server_id,
                    "transport": cfg.transport.value,
                    "status": "error",
                    "tool_count": 0,
                    "error": str(exc),
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                }
            )
        finally:
            await client.disconnect()
    return results


def _find_tauri_binary() -> Path | None:
    candidates = [
        REPO_ROOT / "src-tauri" / "target" / "release" / "local-agent-desktop.exe",
        REPO_ROOT / "src-tauri" / "target" / "debug" / "local-agent-desktop.exe",
        REPO_ROOT / "src-tauri" / "target" / "release" / "automation-agent.exe",
        REPO_ROOT / "src-tauri" / "target" / "debug" / "automation-agent.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _list_backend_pids() -> set[int]:
    if sys.platform != "win32":
        return set()
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'backend\\.main' } | Select-Object -ExpandProperty ProcessId",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    pids: set[int] = set()
    for line in completed.stdout.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.add(int(line))
    return pids


def verify_tauri_launch_and_exit(
    binary_path: Path | None = None,
    port: int = 8000,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Launch the Tauri binary, wait for /api/health, kill it, and check for orphans."""
    binary = binary_path or _find_tauri_binary()
    if binary is None or not binary.is_file():
        return {
            "ok": False,
            "error": "No built Tauri binary found under src-tauri/target/{release,debug}",
        }

    before_pids = _list_backend_pids()
    proc = subprocess.Popen(
        [str(binary)],
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    healthy = False
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                resp = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.0)
                if resp.status_code == 200:
                    healthy = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
        time.sleep(1.5)

    after_pids = _list_backend_pids() - before_pids
    return {
        "ok": healthy and not after_pids,
        "binary": str(binary),
        "healthy": healthy,
        "orphan_backend_pids": sorted(after_pids),
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Opt-in live smoke test for Phase 8 MCP servers and Tauri shell."
    )
    parser.add_argument("--mcp", action="store_true", help="Test configured MCP servers.")
    parser.add_argument("--tauri", action="store_true", help="Test Tauri binary launch/exit.")
    parser.add_argument("--all", action="store_true", help="Run both MCP and Tauri checks.")
    parser.add_argument(
        "--server",
        action="append",
        default=[],
        help="Specific MCP server_id to test (repeatable).",
    )
    parser.add_argument("--tauri-bin", default="", help="Optional path to Tauri executable.")
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-check timeout (s).")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run_mcp = bool(args.mcp or args.all)
    run_tauri = bool(args.tauri or args.all)
    if not run_mcp and not run_tauri:
        print("Specify --mcp, --tauri, or --all.", file=sys.stderr)
        return 2

    report: dict[str, Any] = {}
    ok = True
    if run_mcp:
        mcp_results = asyncio.run(
            verify_mcp_servers(only_servers=args.server, timeout_s=args.timeout)
        )
        report["mcp"] = mcp_results
        if any(item["status"] != "connected" for item in mcp_results):
            ok = False

    if run_tauri:
        bin_path = Path(args.tauri_bin) if args.tauri_bin else None
        tauri_result = verify_tauri_launch_and_exit(
            binary_path=bin_path, timeout_s=max(args.timeout, 45.0)
        )
        report["tauri"] = tauri_result
        if not tauri_result.get("ok"):
            ok = False

    print(json.dumps(report, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
