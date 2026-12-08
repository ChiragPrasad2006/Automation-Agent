"""Git operations for the coding agent, including shadow checkpoints.

A *shadow checkpoint* is a commit object created with ``git stash create``:
it snapshots the current working tree **without** touching the user's working
tree, index or stash list.  The resulting commit SHA is stored in SQLite so a
later rollback can restore the tracked files to that state.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

GIT_TIMEOUT = 60


class GitError(RuntimeError):
    """Raised when a git command fails."""


@dataclass
class GitStatus:
    """The porcelain status of a repository."""

    is_repo: bool = False
    branch: str = ""
    clean: bool = True
    staged: list[str] = field(default_factory=list)
    unstaged: list[str] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    conflicted: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Checkpoint:
    """A stored shadow checkpoint."""

    id: str
    project_id: str
    run_id: str
    label: str
    commit_sha: str
    created_at: str
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class GitManager:
    """Thin, safe wrapper around the ``git`` CLI for one project root."""

    def __init__(self, project_root: Path | str, *, timeout: int = GIT_TIMEOUT) -> None:
        self.root = Path(project_root).expanduser().resolve()
        self.timeout = timeout

    # ------------------------------------------------------------------ helpers
    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        command = ["git", "-C", str(self.root), *args]
        try:
            completed = subprocess.run(  # noqa: S603
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitError("git executable not found on PATH") from exc
        except subprocess.SubprocessError as exc:
            raise GitError(f"git {' '.join(args)} failed: {exc}") from exc
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "").strip()
            raise GitError(f"git {' '.join(args)} failed: {message}")
        return completed

    def _git_optional(self, *args: str) -> subprocess.CompletedProcess[str] | None:
        try:
            return self._git(*args)
        except GitError:
            return None

    def is_repo(self) -> bool:
        completed = self._git_optional("rev-parse", "--is-inside-work-tree")
        if completed is None:
            return False
        return completed.stdout.strip() == "true"

    # ------------------------------------------------------------------- status
    def get_status(self) -> GitStatus:
        """Return the porcelain status of the repository."""
        if not self.is_repo():
            return GitStatus(is_repo=False)

        branch_completed = self._git_optional("rev-parse", "--abbrev-ref", "HEAD")
        branch = branch_completed.stdout.strip() if branch_completed else ""

        status = GitStatus(is_repo=True, branch=branch)
        completed = self._git_optional("status", "--porcelain")
        if completed is None:
            return status

        for line in completed.stdout.splitlines():
            if len(line) < 3:
                continue
            index_state = line[0]
            work_state = line[1]
            path = line[3:].strip()
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            if index_state == "?" and work_state == "?":
                status.untracked.append(path)
                continue
            if index_state == "U" or work_state == "U" or (
                index_state == "A" and work_state == "A"
            ):
                status.conflicted.append(path)
                continue
            if index_state not in (" ", "?"):
                status.staged.append(path)
            if work_state not in (" ", "?"):
                status.unstaged.append(path)

        status.clean = not (
            status.staged or status.unstaged or status.untracked or status.conflicted
        )
        return status

    def get_diff(self, path: str | None = None, *, staged: bool = False) -> str:
        """Return the unified diff of the working tree (or one path)."""
        if not self.is_repo():
            return ""
        args: list[str] = ["diff", "--no-color"]
        if staged:
            args.append("--staged")
        if path:
            args.extend(["--", path])
        completed = self._git_optional(*args)
        return completed.stdout if completed else ""

    def list_changed_files(self) -> list[str]:
        """Every path that differs from HEAD (tracked + untracked)."""
        status = self.get_status()
        files: list[str] = []
        for group in (status.staged, status.unstaged, status.untracked, status.conflicted):
            for item in group:
                if item not in files:
                    files.append(item)
        return files

    # -------------------------------------------------------------- checkpoints
    def create_shadow_checkpoint(
        self,
        *,
        run_id: str = "",
        label: str = "",
        project_id: str = "",
        checkpoint_id: str = "",
    ) -> Checkpoint:
        """Snapshot the working tree with ``git stash create``.

        ``git stash create`` builds a commit object from the current working
        tree but does **not** modify the working tree, the index or the stash
        list — exactly what a non-intrusive checkpoint needs.

        When the working tree is clean ``git stash create`` returns nothing,
        so the current ``HEAD`` commit is used as the snapshot instead: it
        still describes the tracked files of the workspace and can be
        restored later.
        """
        from backend.core.state import new_id, utc_now

        if not self.is_repo():
            raise GitError(f"{self.root} is not a git repository")

        completed = self._git_optional("stash", "create", label or "agent checkpoint")
        commit_sha = (completed.stdout or "").strip() if completed else ""
        if not commit_sha:
            # Nothing to snapshot (clean tree) — fall back to HEAD so the
            # checkpoint still records a restorable state.
            head = self._git_optional("rev-parse", "HEAD")
            commit_sha = (head.stdout or "").strip() if head else ""

        files = self.list_changed_files()
        return Checkpoint(
            id=checkpoint_id or new_id("ckpt"),
            project_id=project_id,
            run_id=run_id,
            label=label or "automatic checkpoint",
            commit_sha=commit_sha,
            created_at=utc_now(),
            files=files,
        )

    def restore_checkpoint(self, commit_sha: str) -> list[str]:
        """Restore tracked files to the state captured by a checkpoint commit."""
        if not commit_sha:
            return []
        if not self.is_repo():
            raise GitError(f"{self.root} is not a git repository")

        # Capture the changed paths before checkout makes the tree match commit_sha.
        restored = self._git_optional("diff", "--name-only", commit_sha, "--")
        files = [line.strip() for line in (restored.stdout if restored else "").splitlines()]

        completed = self._git_optional("checkout", commit_sha, "--", ".")
        if completed is None:
            raise GitError(f"Failed to restore checkpoint {commit_sha}")

        return [name for name in files if name]

    def rollback_checkpoint(self, checkpoint: Checkpoint) -> list[str]:
        """Roll the working tree back to a stored checkpoint."""
        return self.restore_checkpoint(checkpoint.commit_sha)


def make_checkpoint_id() -> str:
    """A fresh checkpoint identifier."""
    from backend.core.state import new_id

    return new_id("ckpt")


__all__ = [
    "Checkpoint",
    "GitError",
    "GitManager",
    "GitStatus",
    "make_checkpoint_id",
]

_ = Sequence
