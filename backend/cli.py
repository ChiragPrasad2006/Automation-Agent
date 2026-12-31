"""Terminal client for the single loopback daemon that owns live runs."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import httpx

from backend.config import get_settings


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise argparse.ArgumentTypeError("Invalid identifier")
    return value


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m backend.cli")
    root.add_argument("--port", type=int, default=get_settings().port)
    commands = root.add_subparsers(dest="command", required=True)
    daemon = commands.add_parser(
        "daemon", help="Serve the API and scheduler on loopback"
    )
    daemon.add_argument("--port", type=int, default=argparse.SUPPRESS)
    daemon.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    daemon.add_argument("--discord", action="store_true")
    for name in ("status", "kill"):
        commands.add_parser(name)
    task = commands.add_parser("task").add_subparsers(dest="action", required=True)
    init = task.add_parser("init")
    init.add_argument("goal")
    init.add_argument("--project", required=True)
    init.add_argument("--profile", dest="profile_id", default="")
    init.add_argument("--review-profile", default="ofm_deepseek_v41_flash")
    init.add_argument(
        "--pytest",
        action="store_true",
        help="Run project tests in the isolated worktree",
    )
    init.add_argument(
        "--enable-research",
        action="store_true",
        help="Enable EvidenceLens research tools in the harness worker",
    )
    init.add_argument("--expect", dest="expected_files", action="append", default=[])
    for action in ("run", "step", "status"):
        task.add_parser(action).add_argument("id", type=_identifier)
    research = commands.add_parser("research").add_subparsers(
        dest="action", required=True
    )
    verify = research.add_parser("verify", help="Verify a claim with EvidenceLens")
    verify.add_argument("claim")
    verify.add_argument(
        "--depth",
        choices=["fast", "quick", "standard", "deep"],
        default="standard",
    )
    verify.add_argument("--max-sources", type=int, default=5)
    brief = research.add_parser("brief", help="Generate a cited EvidenceLens brief")
    brief.add_argument("topic")
    brief.add_argument(
        "--depth",
        choices=["fast", "quick", "standard", "deep"],
        default="standard",
    )
    research.add_parser("list", help="List persisted research reports")
    research.add_parser("show", help="Show a persisted research report").add_argument(
        "artifact_id", type=_identifier
    )
    for name, actions in (
        ("cron", ("pause", "resume", "run")),
        ("approvals", ("approve", "reject")),
    ):
        sub = commands.add_parser(name).add_subparsers(dest="action", required=True)
        sub.add_parser("list")
        for action in actions:
            sub.add_parser(action).add_argument("id", type=_identifier)
    return root


def dispatch(args: argparse.Namespace, client: httpx.Client) -> httpx.Response:
    if args.command == "task":
        if args.action == "init":
            project = Path(args.project).expanduser()
            return client.post(
                "/api/harness/init",
                json={
                    "goal": args.goal,
                    "project": str(project.resolve())
                    if project.is_dir()
                    else args.project,
                    "profile_id": args.profile_id,
                    "review_profile": args.review_profile,
                    "pytest": args.pytest,
                    "enable_research": args.enable_research,
                    "expected_files": args.expected_files,
                },
            )
        base = f"/api/harness/{args.id}"
        if args.action == "status":
            return client.get(base + "/status")
        return client.post(base + ("/run-all" if args.action == "run" else "/step"))
    if args.command == "research":
        if args.action == "verify":
            return client.post(
                "/api/research/verify",
                json={
                    "claim": args.claim,
                    "max_sources": args.max_sources,
                    "depth": args.depth,
                },
            )
        if args.action == "brief":
            return client.post(
                "/api/research/brief",
                json={"topic": args.topic, "depth": args.depth},
            )
        if args.action == "list":
            return client.get("/api/research/reports")
        return client.get(f"/api/research/reports/{args.artifact_id}")
    if args.command == "cron":
        if args.action == "list":
            return client.get("/api/automations/jobs")
        action = "run-now" if args.action == "run" else args.action
        return client.post(f"/api/automations/jobs/{args.id}/{action}")
    if args.command == "approvals":
        if args.action == "list":
            return client.get("/api/operator/approvals")
        return client.post(f"/api/runs/{args.id}/{args.action}")
    if args.command == "kill":
        return client.post("/api/operator/kill")
    return client.get("/api/operator/status")


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    if not 1 <= args.port <= 65535:
        cli.error("Port must be between 1 and 65535")
    if args.command == "daemon":
        import uvicorn

        from backend.main import create_app

        settings = get_settings()
        resolved = settings.model_copy(
            update={
                "host": args.host,
                "port": args.port,
                "discord_enabled": args.discord or settings.discord_enabled,
            }
        )
        uvicorn.run(create_app(resolved), host=args.host, port=args.port)
        return 0
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{args.port}",
            trust_env=False,
            timeout=httpx.Timeout(None, connect=3.0),
        ) as client:
            response = dispatch(args, client)
            response.raise_for_status()
            payload = response.json()
            print(json.dumps(payload, indent=2))
            return int(args.command == "kill" and bool(payload.get("errors")))
    except httpx.ConnectError:
        print(
            f"No local daemon on port {args.port}. Start backend.cli daemon first.",
            file=sys.stderr,
        )
    except httpx.HTTPStatusError as exc:
        print(
            f"HTTP {exc.response.status_code} {exc.response.text[:500]}",
            file=sys.stderr,
        )
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Local API error: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
