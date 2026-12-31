"""Isolate a Cookbook workspace and stage only visible deliverables."""

from __future__ import annotations

import os
import re
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from backend.execution.command_runner import CommandRunner, capture_command
from backend.security.workspace import WorkspaceGuard


def checked_path(path: Path) -> Path:
    """Reject redirects and hard links to files owned by another workspace."""
    if path.resolve() != path or (path.is_file() and path.stat().st_nlink != 1):
        raise ValueError("Unsafe harness path")
    return path


@contextmanager
def task_lock(folder: Path):
    """Serialize daemon and CLI writers, including across process restarts."""
    with checked_path(folder / "lock").open("a+b") as file:
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Harness task is already running") from exc
        yield


class HarnessWorkspace:
    def __init__(self, folder: Path):
        self.folder = checked_path(folder)
        self.root = checked_path(folder / "workspace")
        self.state = checked_path(self.root / ".agent_harness" / folder.name)
        self.guard = WorkspaceGuard(self.root)

    def git(self, *args: str, cwd: Path | None = None, allow_failure=False) -> str:
        command = [
            "git",
            "-C",
            str(cwd or self.root),
            "--literal-pathspecs",
            "-c",
            f"core.hooksPath={self.folder / 'disabled-hooks'}",
            "-c",
            "user.name=Cookbook Harness",
            "-c",
            "user.email=harness@localhost",
            "-c",
            "commit.gpgSign=false",
            *args,
        ]
        result = capture_command(command, timeout=45)
        if result.returncode and not allow_failure:
            raise ValueError(f"Git {args[0]} failed")
        return result.stdout

    def initialize(self, source: Path) -> str:
        self.folder.mkdir(parents=True, exist_ok=False)
        top = self.git(
            "rev-parse", "--show-toplevel", cwd=source, allow_failure=True
        ).strip()
        if top:
            if Path(top).resolve() != source:
                raise ValueError("Select the Git repository root")
            self.git("worktree", "add", "--detach", str(self.root), "HEAD", cwd=source)
        else:
            if (source / ".git").exists():
                raise ValueError("Cannot resolve Git repository")
            self.root.mkdir()
            guard = WorkspaceGuard(source)
            for base, dirs, files in os.walk(source):
                parent = Path(base)
                dirs[:] = [
                    name
                    for name in dirs
                    if not name.startswith(".")
                    and (parent / name).resolve() == parent / name
                    and not self.folder.is_relative_to(parent / name)
                    and guard.is_visible(parent / name, is_dir=True)
                ]
                for name in files:
                    path = parent / name
                    if (
                        path.resolve() != path
                        or not path.is_file()
                        or not guard.is_visible(path)
                    ):
                        continue
                    target = self.root / path.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)
            self.git("init", "-q")
            self.git("add", "--all")
            self.git("commit", "--allow-empty", "-qm", "Cookbook baseline")
        checked_path(self.state).mkdir(parents=True, exist_ok=False)
        return self.git("rev-parse", "HEAD").strip()

    def expected_path(self, name: str) -> Path:
        if (
            not name
            or Path(name).anchor
            or ":" in name
            or ".." in name.replace("\\", "/").split("/")
        ):
            raise ValueError("Expected files must be workspace-relative")
        path = self.guard.resolve(name)
        if path != self.root / name:
            raise ValueError("Redirected harness path")
        self.guard.ensure_not_secret(path)
        if self.guard.is_ignored(path):
            raise ValueError("Ignored harness path")
        return checked_path(path)

    def verify(
        self, expected_files: list[str], pytest: bool, baseline: str
    ) -> tuple[str, list[str], str]:
        errors = []
        output = []
        if pytest:
            result = CommandRunner(self.folder / "logs", max_inline_bytes=12000).run(
                [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                cwd=self.root,
                timeout=120,
            )
            output.append(
                f"pytest exit code {result.exit_code}\n{result.stdout}\n{result.stderr}"
            )
            if not result.ok:
                errors.append(f"pytest failed with exit code {result.exit_code}")
        for name in expected_files:
            if not self.expected_path(name).is_file():
                errors.append(f"Missing expected file {name}")
        changes = self.git(
            "ls-files", "-z", "--modified", "--others", "--exclude-standard"
        )
        paths = sorted(set(changes.rstrip("\0").split("\0")) - {""})
        for name in paths:
            if name.startswith(".agent_harness/"):
                continue
            if self.guard.is_ignored(self.root / name):
                continue
            path = self.expected_path(name)
            if path.is_symlink():
                raise ValueError("Symlinked deliverable")
            self.git("add", "--", name)
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", baseline):
            raise ValueError("Invalid baseline")
        diff = self.git(
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            baseline,
        )
        if not diff:
            errors.append("No deliverable changes")
        if len(diff) > 64000:
            errors.append("Diff exceeds 64000 characters")
        try:
            self.git("diff", "--cached", "--check", baseline)
            output.append("git diff --cached --check exit code 0")
        except ValueError:
            errors.append("git diff --cached --check failed")
        if self.git("diff", "--cached", "--name-only"):
            self.git("commit", "-qm", "Cookbook worker checkpoint")
        return diff[:64000], errors, "\n".join(output)

    def goal_diff(self, base_commit_sha: str) -> tuple[str, list[str]]:
        """Return cumulative diff and modified paths since the goal baseline commit."""
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base_commit_sha):
            raise ValueError("Invalid baseline")
        raw_names = self.git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-only",
            "-z",
            base_commit_sha,
            "HEAD",
        )
        names = [
            name
            for name in sorted(set(raw_names.rstrip("\0").split("\0")) - {""})
            if not name.startswith(".agent_harness/")
        ]
        if not names:
            return "", []
        diff = self.git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            base_commit_sha,
            "HEAD",
            "--",
            *names,
        )
        return diff[:64000], names
