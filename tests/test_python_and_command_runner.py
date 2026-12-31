"""Command runner safety: env scrubbing, timeouts, tree kill, truncation."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.execution.command_runner import (
    CommandRunner,
    build_child_env,
    capture_command,
    read_output_chunk,
    truncate_output,
)
from backend.execution.win_job import IS_WINDOWS
from backend.projects.environment import resolve_interpreter


def process_alive(pid: int) -> bool:
    """True when a Windows process with ``pid`` is still running."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    alive = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    kernel32.CloseHandle(handle)
    return alive


@pytest.fixture
def runner(tmp_path: Path) -> CommandRunner:
    return CommandRunner(artifact_dir=tmp_path / "artifacts")


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    return work


# ------------------------------------------------------------------ env scrub
def test_child_env_only_contains_allowlisted_variables(monkeypatch) -> None:
    monkeypatch.setenv("MY_API_KEY", "super-secret")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    env = build_child_env()
    assert "MY_API_KEY" not in env
    assert "PATH" in env
    assert "SYSTEMROOT" in env or os.name != "nt"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_secret_looking_overrides_are_dropped(monkeypatch) -> None:
    env = build_child_env({"MY_TOKEN": "abc", "OPENAI_API_KEY": "xyz", "SAFE_VAR": "ok"})
    assert "MY_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert env["SAFE_VAR"] == "ok"


def test_secret_in_the_parent_env_is_not_visible_to_the_child(
    runner: CommandRunner, workdir: Path, monkeypatch
) -> None:
    monkeypatch.setenv("LEAKY_SECRET_VALUE", "do-not-leak")
    result = runner.run(
        [sys.executable, "-c", "import os; print(os.environ.get('LEAKY_SECRET_VALUE', 'ABSENT'))"],
        cwd=workdir,
        timeout=60,
    )
    assert result.exit_code == 0
    assert "do-not-leak" not in result.stdout
    assert "ABSENT" in result.stdout


def test_ordinary_env_vars_reach_the_child(runner: CommandRunner, workdir: Path) -> None:
    result = runner.run(
        [sys.executable, "-c", "import os; print(os.environ.get('CUSTOM_VALUE', 'MISSING'))"],
        cwd=workdir,
        timeout=60,
        env_overrides={"CUSTOM_VALUE": "visible"},
    )
    assert "visible" in result.stdout


# ------------------------------------------------------------------- timeouts
def test_command_that_exceeds_the_timeout_is_killed(runner: CommandRunner, workdir: Path) -> None:
    result = runner.run(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=workdir,
        timeout=2,
    )
    assert result.timed_out is True
    assert result.exit_code != 0
    assert result.duration_ms < 20_000


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows Job Object behaviour")
def test_timeout_kills_the_whole_process_tree(runner: CommandRunner, workdir: Path) -> None:
    """A child that spawns a grandchild must have both killed on timeout."""
    marker = workdir / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        f"grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(marker)!r}, 'w').write(str(grandchild.pid))\n"
        "time.sleep(60)\n"
    )
    result = runner.run(
        [sys.executable, "-c", script],
        cwd=workdir,
        timeout=4,
    )
    assert result.timed_out is True

    assert marker.exists(), "the child never reported its grandchild pid"
    grandchild_pid = int(marker.read_text(encoding="utf-8").strip())
    time.sleep(1.0)
    assert not process_alive(grandchild_pid), "the grandchild survived the timeout"


# ---------------------------------------------------------------- truncation
def test_truncate_output_keeps_head_and_tail() -> None:
    text = "\n".join(f"line {n}" for n in range(5000))
    truncated, was_truncated = truncate_output(text, max_bytes=2000)
    assert was_truncated is True
    assert "line 0" in truncated
    assert "line 4999" in truncated
    assert "truncated" in truncated


def test_truncate_output_leaves_small_output_untouched() -> None:
    truncated, was_truncated = truncate_output("hello world", max_bytes=1000)
    assert was_truncated is False
    assert truncated == "hello world"


def test_long_command_output_is_truncated_but_logged(
    runner: CommandRunner, workdir: Path
) -> None:
    script = "print('x' * 100000)"
    result = runner.run([sys.executable, "-c", script], cwd=workdir, timeout=60)
    assert result.truncated is True
    assert len(result.stdout.encode("utf-8")) <= 12 * 1024 + 200
    # The full output is preserved in the artifact log.
    log_text = Path(result.log_path).read_text(encoding="utf-8")
    assert log_text.count("x") >= 100000


def test_read_output_chunk_returns_a_slice(runner: CommandRunner, workdir: Path) -> None:
    script = "print('\\n'.join(f'row {n}' for n in range(500)))"
    result = runner.run([sys.executable, "-c", script], cwd=workdir, timeout=60)
    chunk = read_output_chunk(result.log_path, offset=10, limit=5)
    assert len(chunk["lines"]) == 5
    assert chunk["offset"] == 10
    assert chunk["has_more"] is True
    assert chunk["total_lines"] > 500


def test_read_output_chunk_reports_the_end_of_the_log(
    runner: CommandRunner, workdir: Path
) -> None:
    result = runner.run([sys.executable, "-c", "print('one')"], cwd=workdir, timeout=60)
    chunk = read_output_chunk(result.log_path, offset=0, limit=10_000)
    assert chunk["has_more"] is False


# ------------------------------------------------------------------ artifacts
def test_every_command_writes_an_artifact_log(runner: CommandRunner, workdir: Path) -> None:
    result = runner.run([sys.executable, "-c", "print('hello')"], cwd=workdir, timeout=60)
    assert result.log_id.startswith("cmd_")
    log_path = Path(result.log_path)
    assert log_path.exists()
    assert "hello" in log_path.read_text(encoding="utf-8")


def test_exit_code_is_reported(runner: CommandRunner, workdir: Path) -> None:
    result = runner.run(
        [sys.executable, "-c", "import sys; sys.exit(3)"], cwd=workdir, timeout=60
    )
    assert result.exit_code == 3
    assert result.ok is False


def test_empty_command_is_rejected(runner: CommandRunner, workdir: Path) -> None:
    from backend.execution.command_runner import CommandError

    with pytest.raises(CommandError):
        runner.run([], cwd=workdir)


def test_missing_working_directory_is_rejected(runner: CommandRunner, tmp_path: Path) -> None:
    from backend.execution.command_runner import CommandError

    with pytest.raises(CommandError):
        runner.run(["echo", "hi"], cwd=tmp_path / "does-not-exist")


# ------------------------------------------------------------ interpreter
def test_resolver_prefers_the_project_virtualenv(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    venv_dir = root / ".venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)],
        check=True,
        capture_output=True,
        timeout=180,
    )
    env = resolve_interpreter(root)
    assert env.source == "project-.venv"
    assert env.interpreter.lower().endswith("python.exe")
    assert env.valid is True
    assert env.version


def test_resolver_prefers_venv_over_the_path_interpreter(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    venv_dir = root / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)],
        check=True,
        capture_output=True,
        timeout=180,
    )
    env = resolve_interpreter(root)
    assert env.source == "project-venv"


def test_resolver_honours_the_configured_interpreter(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    env = resolve_interpreter(root, configured=sys.executable)
    assert env.source == "configured"
    assert Path(env.interpreter).exists()


def test_resolver_falls_back_to_a_usable_interpreter(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    env = resolve_interpreter(root)
    assert env.valid is True
    assert env.interpreter
    assert env.source in {"path", "py-launcher", "current"}


@pytest.mark.parametrize(
    "bad_id",
    [
        "../outside",
        "../outside.log",
        "..\\outside.log",
        "sub/cmd_1234",
        "C:/Windows/win.ini",
        "C:cmd_1234",
    ],
)
def test_terminal_read_output_chunk_rejects_path_escape(tmp_path: Path, bad_id: str) -> None:
    from backend.tools.context import build_context
    from backend.tools.filesystem import ToolInputError
    from backend.tools.terminal_tools import read_output_chunk as tool_read_chunk

    root = tmp_path / "project"
    root.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (tmp_path / "outside.log").write_text("SECRET_LOG\n", encoding="utf-8")

    ctx = build_context(project_root=str(root), settings={"artifact_dir": str(artifacts)})
    with pytest.raises(ToolInputError):
        tool_read_chunk(bad_id, context=ctx)


def test_run_tests_reports_passed_false_on_partial_failure(tmp_path: Path) -> None:
    from backend.tools.context import build_context
    from backend.tools.terminal_tools import run_tests

    root = tmp_path / "project"
    root.mkdir()
    (root / "test_sample.py").write_text(
        "def test_ok():\n    assert 1 == 1\n\ndef test_fail():\n    assert 1 == 2\n",
        encoding="utf-8",
    )
    ctx = build_context(
        project_root=str(root),
        resolved_python=sys.executable,
        settings={"artifact_dir": str(tmp_path / "artifacts")},
    )
    result = run_tests(target="test_sample.py", context=ctx)
    assert result["exit_code"] != 0
    assert result["summary"]["passed"] == 1
    assert result["summary"]["failed"] == 1
    assert result["passed"] is False

def test_internal_probes_scrub_environment(monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "private-value")
    result = capture_command(
        [sys.executable, "-c", "import os; print(os.getenv('TEST_API_KEY'))"], timeout=10
    )
    assert result.returncode == 0 and result.stdout.strip() == "None"


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows Job Object cancellation")
async def test_cancel_reaps_command_before_returning(runner, workdir):
    ready = workdir / "ready"
    task = asyncio.create_task(runner.run_async(
        [sys.executable, "-c", "import os, pathlib, sys, time; "
         "assert sys.stdin.read() == 'probe'; "
         "pathlib.Path('ready').write_text(str(os.getpid())); time.sleep(30)"],
        cwd=workdir, stdin_text="probe", timeout=35,
    ))
    try:
        for _ in range(200):
            if ready.exists() and ready.stat().st_size:
                break
            await asyncio.sleep(0.025)
        pid = int(ready.read_text())
        assert process_alive(pid)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=4)
    assert not process_alive(pid)
    assert not list(runner.artifact_dir.glob("*.stdin"))
