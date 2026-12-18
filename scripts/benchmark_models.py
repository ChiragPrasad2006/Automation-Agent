"""Local model benchmark harness.

Compares model profiles (local ``llama.cpp`` with ``q8_0/q8_0`` KV cache at 64K / 86K / 96K,
Ollama, or cloud OpenAI-compatible profiles) on ten realistic coding/agent tasks.

Every task runs against an **isolated** copy of its fixture: the harness
copies ``benchmarks/fixtures/<fixture>`` into a fresh temporary directory for
every (profile, task) pair, so no task can observe the leftovers of another
one.

Grading is deterministic — file assertions and pytest — never an LLM
self-report.

Usage::

    python scripts/benchmark_models.py --profiles qwen35_9b_q8_64k,qwen35_9b_q8_86k
    python scripts/benchmark_models.py --mock --output-dir data/benchmarks

``--mock`` replaces the model with a scripted provider, so the harness itself
can be exercised without ``llama-server.exe``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.core.context_builder import (  # noqa: E402
    DEFAULT_CONTEXT_LENGTH,
    ContextBuilder,
    estimate_messages_tokens,
    estimate_tokens,
    estimate_tool_schema_tokens,
)
from backend.core.state import ChatMessage, ToolCall  # noqa: E402
from backend.providers.base import (  # noqa: E402
    ChatRequest,
    DeltaType,
    ModelProvider,
    ProviderDelta,
)
from backend.security.policy import PermissionManager  # noqa: E402
from backend.skills.manager import get_skill_manager  # noqa: E402
from backend.tools.builtin_phase1 import register_builtin_tools  # noqa: E402
from backend.tools.code_intel import register_code_intel_tools  # noqa: E402
from backend.tools.context import build_context  # noqa: E402
from backend.tools.discovery import register_discovery_tools  # noqa: E402
from backend.tools.packs import classify_prompt, normalize_enabled_packs  # noqa: E402
from backend.tools.phase2 import register_phase2_tools  # noqa: E402
from backend.tools.registry import ToolRegistry  # noqa: E402
from backend.tools.web_tools import register_web_tools  # noqa: E402

DEFAULT_TASKS_PATH = REPO_ROOT / "benchmarks" / "tasks.yaml"
FIXTURES_ROOT = REPO_ROOT / "benchmarks" / "fixtures"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "benchmarks"


# --------------------------------------------------------------------- tasks
@dataclass
class Task:
    """One benchmark task."""

    id: str
    title: str = ""
    description: str = ""
    prompt: str = ""
    fixture: str = ""
    tools: list[str] = field(default_factory=list)
    mock_tool_calls: list[dict[str, Any]] = field(default_factory=list)
    mock_answer: str = ""
    verify: list[dict[str, Any]] = field(default_factory=list)
    max_steps: int = 6
    timeout_s: int = 300
    git_init: bool = False
    padding: dict[str, Any] | None = None

    @property
    def fixture_path(self) -> Path:
        return FIXTURES_ROOT / (self.fixture or self.id)


def load_tasks(path: Path | str = DEFAULT_TASKS_PATH) -> list[Task]:
    """Load the task definitions from the YAML file."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    defaults = raw.get("defaults") or {}
    tasks: list[Task] = []
    for entry in raw.get("tasks") or []:
        tasks.append(
            Task(
                id=str(entry.get("id") or ""),
                title=str(entry.get("title") or entry.get("id") or ""),
                description=str(entry.get("description") or "").strip(),
                prompt=str(entry.get("prompt") or "").strip(),
                fixture=str(entry.get("fixture") or entry.get("id") or ""),
                tools=[str(tool) for tool in (entry.get("tools") or [])],
                mock_tool_calls=list(entry.get("mock_tool_calls") or []),
                mock_answer=str(entry.get("mock_answer") or ""),
                verify=list(entry.get("verify") or []),
                max_steps=int(entry.get("max_steps") or defaults.get("max_steps") or 6),
                timeout_s=int(entry.get("timeout_s") or defaults.get("timeout_s") or 300),
                git_init=bool(entry.get("git_init", False)),
                padding=entry.get("padding"),
            )
        )
    return tasks


# ------------------------------------------------------------------ fixtures
def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )


def write_padding(task: Task, workdir: Path) -> str:
    """Write the synthetic padding file of the long-context task."""
    padding = task.padding or {}
    file_name = str(padding.get("file") or "padding.txt")
    lines = int(padding.get("lines") or 1000)
    needle = str(padding.get("needle") or "NEEDLE")
    value = str(padding.get("value") or "VALUE")
    needle_line = f"{needle} {value}"
    body: list[str] = []
    middle = max(1, lines // 2)
    for index in range(lines):
        if index == middle:
            body.append(needle_line)
        else:
            body.append(
                f"FILLER {index:05d} " + ("lorem ipsum dolor sit amet " * 3).strip()
            )
    (workdir / file_name).write_text("\n".join(body) + "\n", encoding="utf-8")
    return needle_line


def remove_tree(path: Path) -> None:
    """Remove a directory tree, including read-only git objects on Windows."""
    if not path.exists():
        return

    def _make_writable(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    try:
        shutil.rmtree(path, onexc=_make_writable)
        return
    except TypeError:  # pragma: no cover - Python < 3.12
        pass
    except OSError:
        pass
    try:
        shutil.rmtree(path, onerror=_make_writable)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def prepare_fixture(task: Task, workdir: Path) -> Path:
    """Copy the fixture of a task into an isolated working directory."""
    remove_tree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    source = task.fixture_path
    if source.is_dir():
        shutil.copytree(source, workdir, dirs_exist_ok=True)
    if task.padding:
        write_padding(task, workdir)
    if task.git_init:
        _git(workdir, "init")
        _git(workdir, "config", "user.email", "bench@example.com")
        _git(workdir, "config", "user.name", "Benchmark")
        _git(workdir, "add", "-A")
        _git(workdir, "commit", "-m", "fixture")
    return workdir


# ------------------------------------------------------------------ provider
class MockProvider(ModelProvider):
    """A scripted provider: the mock tool calls, then the mock answer."""

    name = "mock"
    is_local = True

    def __init__(self, task: Task) -> None:
        self.task = task
        self.turns = 0

    async def stream_chat(self, request: ChatRequest):  # type: ignore[override]
        self.turns += 1
        if self.turns == 1:
            for index, call in enumerate(self.task.mock_tool_calls, start=1):
                yield ProviderDelta(
                    type=DeltaType.TOOL_CALL,
                    tool_call=ToolCall(
                        id=f"mock-{index}",
                        name=str(call.get("name") or ""),
                        arguments=dict(call.get("arguments") or {}),
                    ),
                )
        else:
            yield ProviderDelta(type=DeltaType.TEXT, text=self.task.mock_answer)
        yield ProviderDelta(type=DeltaType.DONE, finish_reason="stop")


def build_registry() -> ToolRegistry:
    """The registry the benchmark drives (Phase 1 + Phase 2 + discovery + Phase 8)."""
    registry = ToolRegistry()
    register_builtin_tools(registry)
    register_phase2_tools(registry)
    register_discovery_tools(registry)
    register_code_intel_tools(registry)
    register_web_tools(registry)
    return registry


# ------------------------------------------------------------------- metrics
def peak_vram_mb() -> float:
    """The current VRAM usage in MB (0 when pynvml is unavailable)."""
    try:
        import pynvml  # type: ignore
    except Exception:  # noqa: BLE001 - the metric is optional
        return 0.0
    try:
        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        info = pynvml.nvmlDeviceGetMemoryInfo(handle)
        return round(float(info.used) / (1024 * 1024), 2)
    except Exception:  # noqa: BLE001 - the metric is optional
        return 0.0


def run_pytest(workdir: Path, timeout: int = 180) -> int:
    """Run pytest inside the fixture; returns the exit code."""
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 1
    return completed.returncode


# -------------------------------------------------------------------- grading
def grade_task(
    task: Task,
    workdir: Path,
    *,
    tool_names: Sequence[str],
    answer: str,
    enabled_packs: Iterable[str],
    loaded_skills: Iterable[str],
) -> tuple[bool, list[dict[str, Any]]]:
    """Grade a task deterministically."""
    called = set(tool_names)
    packs = set(enabled_packs)
    skills = set(loaded_skills)
    checks: list[dict[str, Any]] = []
    for check in task.verify:
        kind = str(check.get("type") or "")
        ok = False
        detail = ""
        if kind == "tool_called":
            ok = str(check.get("name") or "") in called
            detail = f"tool {check.get('name')} called={ok}"
        elif kind == "file_exists":
            target = workdir / str(check.get("path") or "")
            ok = target.exists()
            detail = f"{target.name} exists={ok}"
        elif kind == "file_contains":
            target = workdir / str(check.get("path") or "")
            text = str(check.get("text") or "")
            ok = target.exists() and text in target.read_text(
                encoding="utf-8", errors="replace"
            )
            detail = f"{target.name} contains {text!r}={ok}"
        elif kind == "pytest_passes":
            code = run_pytest(workdir)
            ok = code == 0
            detail = f"pytest exit code={code}"
        elif kind == "answer_contains":
            text = str(check.get("text") or "")
            ok = text in answer
            detail = f"answer contains {text!r}={ok}"
        elif kind == "pack_enabled":
            name = str(check.get("pack") or "")
            ok = name in packs
            detail = f"pack {name} enabled={ok}"
        elif kind == "skill_loaded":
            name = str(check.get("skill") or "")
            ok = name in skills
            detail = f"skill {name} loaded={ok}"
        else:
            detail = f"unknown check type {kind!r}"
        checks.append({"type": kind, "ok": ok, "detail": detail})
    return all(check["ok"] for check in checks), checks


# ----------------------------------------------------------------- task loop
async def run_task(
    profile_id: str,
    task: Task,
    workdir: Path,
    provider: ModelProvider,
    *,
    registry: ToolRegistry | None = None,
    context_length: int = DEFAULT_CONTEXT_LENGTH,
) -> dict[str, Any]:
    """Run one task against one provider and grade it."""
    reg = registry or build_registry()
    enabled_packs = set(normalize_enabled_packs(classify_prompt(task.prompt)))
    loaded_skills: set[str] = set()
    pinned_skills: list[dict[str, str]] = []
    skill_manager = get_skill_manager()
    builder = ContextBuilder(context_length=context_length)
    metadata = {"session_id": f"bench-{profile_id}-{task.id}", "profile_id": profile_id}
    context = build_context(
        project_root=str(workdir),
        session_id=f"bench-{profile_id}-{task.id}",
        run_id=f"bench-{task.id}",
        policy=PermissionManager().resolve(),
        enabled_packs=sorted(enabled_packs),
        loaded_skills=[],
    )

    history: list[ChatMessage] = [ChatMessage(role="user", content=task.prompt)]
    tool_names: list[str] = []
    invalid_tool_calls = 0
    retries = 0
    seen_calls: set[tuple[str, str]] = set()
    ttft_ms: float | None = None
    total_gen_ms = 0.0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    answer = ""
    estimated_prompt_tokens = 0

    for _step in range(max(1, task.max_steps)):
        schemas = reg.schemas_for_packs(sorted(enabled_packs))
        messages = builder.build(
            history,
            metadata,
            skills=pinned_skills,
            context_length=context_length,
        )
        request = ChatRequest(messages=messages, tools=schemas)
        estimated_prompt_tokens = max(
            estimated_prompt_tokens,
            estimate_messages_tokens(messages) + estimate_tool_schema_tokens(schemas),
        )
        started = time.perf_counter()
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        turn_prompt_tokens: int | None = None
        turn_completion_tokens: int | None = None
        async for delta in provider.stream_chat(request):
            if delta.type is DeltaType.TEXT:
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - started) * 1000, 3)
                text_parts.append(delta.text)
            elif delta.type is DeltaType.TOOL_CALL and delta.tool_call is not None:
                calls.append(delta.tool_call)
            elif delta.type is DeltaType.DONE:
                if delta.prompt_tokens is not None:
                    turn_prompt_tokens = int(delta.prompt_tokens)
                if delta.completion_tokens is not None:
                    turn_completion_tokens = int(delta.completion_tokens)
        total_gen_ms += (time.perf_counter() - started) * 1000
        turn_text = "".join(text_parts)
        if text_parts:
            answer = turn_text
        if turn_prompt_tokens is not None:
            total_prompt_tokens += turn_prompt_tokens
        if turn_completion_tokens is not None:
            total_completion_tokens += turn_completion_tokens
        else:
            # Fallback to chars / 3.8 only when the provider omits usage telemetry.
            fallback_chars = len(turn_text)
            if not fallback_chars and calls:
                fallback_chars = sum(
                    len(call.name) + len(json.dumps(call.arguments or {}, default=str))
                    for call in calls
                )
            total_completion_tokens += (
                estimate_tokens("x" * fallback_chars) if fallback_chars else 0
            )
        if not calls:
            break

        history.append(
            ChatMessage(role="assistant", content=answer, tool_calls=calls)
        )
        for call in calls:
            key = (
                call.name,
                json.dumps(call.arguments or {}, sort_keys=True, default=str),
            )
            if key in seen_calls:
                retries += 1
            seen_calls.add(key)

            spec = reg.get(call.name)
            if spec is None:
                invalid_tool_calls += 1
                result: Any = {"error": f"Unknown tool '{call.name}'"}
            else:
                try:
                    result = await reg.execute(
                        call.name, call.arguments, context=context
                    )
                except Exception as exc:  # noqa: BLE001 - counted as an invalid call
                    invalid_tool_calls += 1
                    result = {"error": str(exc)}

            if isinstance(result, dict) and result.get("action") == "enable_pack":
                enabled_packs = set(
                    normalize_enabled_packs(list(result.get("enabled_packs") or []))
                )
                context.enabled_packs = sorted(enabled_packs)
            if isinstance(result, dict) and result.get("action") == "load_skill":
                loaded_skills = {
                    str(skill) for skill in (result.get("loaded_skills") or [])
                }
                context.loaded_skills = sorted(loaded_skills)
                pinned_skills = []
                for skill_name in context.loaded_skills:
                    try:
                        doc = skill_manager.load(skill_name, workdir)
                        pinned_skills.append(
                            {"name": doc.name, "instructions": doc.instructions}
                        )
                    except Exception:  # noqa: BLE001
                        continue

            tool_names.append(call.name)
            history.append(
                ChatMessage(
                    role="tool",
                    content=json.dumps(result, ensure_ascii=False, default=str),
                    name=call.name,
                    tool_call_id=call.id,
                )
            )

    passed, checks = grade_task(
        task,
        workdir,
        tool_names=tool_names,
        answer=answer,
        enabled_packs=enabled_packs,
        loaded_skills=loaded_skills,
    )
    tokens_per_sec = (
        round((total_completion_tokens / (total_gen_ms / 1000)), 2)
        if total_gen_ms > 0
        else 0.0
    )
    return {
        "task_id": task.id,
        "title": task.title,
        "profile_id": profile_id,
        "passed": passed,
        "checks": checks,
        "tool_calls": tool_names,
        "invalid_tool_calls": invalid_tool_calls,
        "retries": retries,
        "ttft_ms": ttft_ms or 0.0,
        "gen_ms": round(total_gen_ms, 3),
        "completion_tokens": total_completion_tokens,
        "prompt_tokens": total_prompt_tokens,
        "tokens_per_sec": tokens_per_sec,
        "estimated_prompt_tokens": estimated_prompt_tokens,
        "peak_vram_mb": peak_vram_mb(),
        "workdir": str(workdir),
        "answer": answer,
    }


# ----------------------------------------------------------------- benchmark
async def run_benchmark(
    profiles: Sequence[str],
    tasks: Sequence[Task],
    output_dir: Path,
    *,
    mock: bool = True,
    keep_workdirs: bool = False,
) -> dict[str, Any]:
    """Run every task against every profile and return the report."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    work_root = output_dir / "workdirs"
    work_root.mkdir(parents=True, exist_ok=True)
    registry = build_registry()

    results: list[dict[str, Any]] = []
    for profile_id in profiles:
        live_provider: ModelProvider | None = None
        cleanup = None
        context_length = _profile_context_length(profile_id)
        try:
            if not mock:
                live_provider, cleanup, context_length = await _open_live_provider(
                    profile_id
                )
            for task in tasks:
                workdir = work_root / profile_id / task.id
                prepare_fixture(task, workdir)
                provider = MockProvider(task) if mock else live_provider
                assert provider is not None
                try:
                    result = await run_task(
                        profile_id,
                        task,
                        workdir,
                        provider,
                        registry=registry,
                        context_length=context_length,
                    )
                except Exception as exc:  # noqa: BLE001 - a broken task must not kill the run
                    result = {
                        "task_id": task.id,
                        "title": task.title,
                        "profile_id": profile_id,
                        "passed": False,
                        "checks": [],
                        "tool_calls": [],
                        "invalid_tool_calls": 0,
                        "retries": 0,
                        "ttft_ms": 0.0,
                        "tokens_per_sec": 0.0,
                        "estimated_prompt_tokens": 0,
                        "peak_vram_mb": 0.0,
                        "workdir": str(workdir),
                        "answer": "",
                        "error": str(exc),
                    }
                if not keep_workdirs:
                    remove_tree(workdir)
                results.append(result)
        finally:
            if cleanup is not None:
                await cleanup()

    summary = _summarise(profiles, tasks, results)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "mock" if mock else "live",
        "profiles": list(profiles),
        "task_count": len(tasks),
        "results": results,
        "summary": summary,
    }


def _summarise(
    profiles: Sequence[str],
    tasks: Sequence[Task],
    results: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Aggregate the per-task results per profile."""
    summary: list[dict[str, Any]] = []
    for profile_id in profiles:
        rows = [row for row in results if row["profile_id"] == profile_id]
        passed = [row for row in rows if row["passed"]]
        total = len(rows) or 1
        ttft = [row["ttft_ms"] for row in rows if row["ttft_ms"]]
        speed = [row["tokens_per_sec"] for row in rows if row["tokens_per_sec"]]
        total_comp_tokens = sum(int(row.get("completion_tokens") or 0) for row in rows)
        total_gen_ms = sum(float(row.get("gen_ms") or 0.0) for row in rows)
        avg_tok_per_sec = (
            round(total_comp_tokens / (total_gen_ms / 1000), 2)
            if total_gen_ms > 0
            else (round(sum(speed) / len(speed), 2) if speed else 0.0)
        )
        vram = [row["peak_vram_mb"] for row in rows if row["peak_vram_mb"]]
        summary.append(
            {
                "profile_id": profile_id,
                "tasks_total": len(rows),
                "tasks_passed": len(passed),
                "pass_rate": round(len(passed) / total, 4),
                "invalid_tool_calls": sum(row["invalid_tool_calls"] for row in rows),
                "retries": sum(row["retries"] for row in rows),
                "avg_ttft_ms": round(sum(ttft) / len(ttft), 2) if ttft else 0.0,
                "avg_tokens_per_sec": avg_tok_per_sec,
                "peak_vram_mb": max(vram) if vram else 0.0,
                "estimated_prompt_tokens": sum(
                    row["estimated_prompt_tokens"] for row in rows
                ),
                "failed_tasks": [
                    row["task_id"] for row in rows if not row["passed"]
                ],
            }
        )
    return summary


# -------------------------------------------------------------------- report
def render_markdown(report: dict[str, Any]) -> str:
    """A readable comparison table."""
    lines: list[str] = []
    lines.append("# Model benchmark report")
    lines.append("")
    lines.append(f"- Generated: `{report.get('generated_at')}`")
    lines.append(f"- Mode: `{report.get('mode')}`")
    lines.append(f"- Tasks: {report.get('task_count')}")
    lines.append("")
    lines.append("## Comparison")
    lines.append("")
    lines.append(
        "| Profile | Passed | Pass rate | Invalid calls | Retries | "
        "Avg TTFT (ms) | Avg tok/s | Peak VRAM (MB) | Prompt tokens |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in report.get("summary") or []:
        lines.append(
            "| {profile_id} | {tasks_passed}/{tasks_total} | {pass_rate:.0%} | "
            "{invalid_tool_calls} | {retries} | {avg_ttft_ms} | {avg_tokens_per_sec} | "
            "{peak_vram_mb} | {estimated_prompt_tokens} |".format(**row)
        )
    lines.append("")
    lines.append("## Per task")
    lines.append("")
    lines.append("| Profile | Task | Result | Notes |")
    lines.append("| --- | --- | --- | --- |")
    for row in report.get("results") or []:
        notes = "; ".join(
            f"{check['type']}={'ok' if check['ok'] else 'FAIL'}"
            for check in row.get("checks") or []
        )
        if row.get("error"):
            notes = f"error: {row['error']}"
        lines.append(
            f"| {row['profile_id']} | {row['task_id']} | "
            f"{'PASS' if row['passed'] else 'FAIL'} | {notes} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_reports(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    """Write ``report.json`` and ``report.md``; returns both paths."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "report.json"
    md_path = output_dir / "report.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


# --------------------------------------------------------------- live models
def _profile_context_length(profile_id: str) -> int:
    try:
        from backend.config import get_settings, load_profiles

        profiles = load_profiles(get_settings())
        profile = profiles.get(profile_id)
        if profile and profile.ctx_size:
            return int(profile.ctx_size)
    except Exception:  # noqa: BLE001 - fallback when config is absent
        pass
    return DEFAULT_CONTEXT_LENGTH


async def _open_live_provider(
    profile_id: str,
) -> tuple[ModelProvider, Any, int]:
    """Resolve and start a live provider once per profile, returning cleanup."""
    from backend.config import get_settings, load_profiles
    from backend.providers.gateway import ProviderRouter
    from backend.providers.llama_manager import LlamaServerManager

    settings = get_settings()
    profiles = load_profiles(settings)
    profile = profiles.get(profile_id)
    if profile is None:
        raise KeyError(f"Unknown model profile: {profile_id}")

    manager = LlamaServerManager(log_dir=settings.resolved_db_path().parent / "logs")
    if profile.kind.value == "llama":
        status = await manager.start(profile)
        if status.health != "running":
            await manager.stop()
            raise RuntimeError(f"llama-server did not start: {status.error}")

    router = ProviderRouter(profiles, manager)
    provider = router.provider_for(profile)
    ctx_length = int(profile.ctx_size or DEFAULT_CONTEXT_LENGTH)

    async def _cleanup() -> None:
        try:
            await provider.close()
        finally:
            await manager.stop()

    return provider, _cleanup, ctx_length


# ----------------------------------------------------------------------- cli
def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description="Benchmark the local model profiles on the agent task suite."
    )
    parser.add_argument(
        "--profiles",
        default="qwen35_9b_q8_64k,qwen35_9b_q8_86k",
        help="Comma separated list of model profile ids.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Dry run: use the scripted mock provider instead of a real model.",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Where report.json and report.md are written.",
    )
    parser.add_argument(
        "--tasks",
        default=str(DEFAULT_TASKS_PATH),
        help="Path of the task definition file.",
    )
    parser.add_argument(
        "--task",
        action="append",
        default=[],
        help="Only run this task id (repeatable).",
    )
    parser.add_argument(
        "--keep-workdirs",
        action="store_true",
        help="Keep the isolated fixture copies for inspection.",
    )
    return parser.parse_args(argv)


async def _main(args: argparse.Namespace) -> int:
    profiles = [item.strip() for item in args.profiles.split(",") if item.strip()]
    tasks = load_tasks(args.tasks)
    if args.task:
        wanted = set(args.task)
        tasks = [task for task in tasks if task.id in wanted]
    if not tasks:
        print("No tasks selected.", file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    report = await run_benchmark(
        profiles,
        tasks,
        output_dir,
        mock=bool(args.mock),
        keep_workdirs=bool(args.keep_workdirs),
    )
    json_path, md_path = write_reports(report, output_dir)
    for row in report["summary"]:
        print(
            f"{row['profile_id']}: {row['tasks_passed']}/{row['tasks_total']} passed "
            f"({row['pass_rate']:.0%})"
        )
    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """The CLI entry point."""
    args = parse_args(argv)
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
