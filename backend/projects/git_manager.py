"""Git operations for the coding agent, including shadow checkpoints.

A *shadow checkpoint* is a commit object created with ``git stash create``:
it snapshots the current working tree **without** touching the user's working
tree, index or stash list.  The resulting commit SHA is stored in SQLite so a
later rollback can restore the tracked files to that state.
"""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

GIT_TIMEOUT = 60

#: The directory (relative to the repo root) that holds the agent worktrees.
WORKTREE_DIR = ".agent_worktrees"

#: Characters that are illegal in a git branch name segment.
_INVALID_BRANCH_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


class GitError(RuntimeError):
    """Raised when a git command fails."""


def sanitize_branch_segment(value: str) -> str:
    """Turn an arbitrary identifier into a legal git branch segment."""
    cleaned = _INVALID_BRANCH_CHARS.sub("-", str(value or "")).strip("-.")
    return cleaned or "run"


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


@dataclass
class WorktreeInfo:
    """An isolated git worktree used by a background automation run.

    The worktree lives inside the repository under ``.agent_worktrees/`` on
    its own branch, so a background job can never mutate the user's active
    working tree.
    """

    path: Path
    branch: str
    job_id: str
    run_id: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["path"] = str(self.path)
        return payload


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

    def _git_in(
        self, directory: Path | str, *args: str
    ) -> subprocess.CompletedProcess[str]:
        """Run a git command inside another directory (a worktree)."""
        command = ["git", "-C", str(Path(directory)), *args]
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

    def _git_optional_in(
        self, directory: Path | str, *args: str
    ) -> subprocess.CompletedProcess[str] | None:
        try:
            return self._git_in(directory, *args)
        except GitError:
            return None

    def _git_diff_no_index(
        self, directory: Path | str, path: str
    ) -> str:
        """Diff an untracked file against an empty file.

        ``git diff --no-index`` exits with 1 when the files differ, which is
        the normal case here — so the exit code is not an error.
        """
        command = [
            "git",
            "-C",
            str(Path(directory)),
            "diff",
            "--no-color",
            "--no-index",
            "/dev/null",
            path,
        ]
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
        except (FileNotFoundError, subprocess.SubprocessError):
            return ""
        if completed.returncode not in (0, 1):
            return ""
        return completed.stdout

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

    # ---------------------------------------------------------------- worktrees
    def _ensure_worktree_dir_ignored(self) -> None:
        """Make sure ``.agent_worktrees/`` never shows up in the user's status."""
        completed = self._git_optional("check-ignore", "-q", WORKTREE_DIR)
        if completed is not None:
            return
        # ``.git/info/exclude`` is local-only and does not touch the tracked
        # ``.gitignore`` — the user's working tree must stay untouched.
        exclude = self.root / ".git" / "info" / "exclude"
        try:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            existing = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
            if WORKTREE_DIR not in existing:
                if existing and not existing.endswith("\n"):
                    existing += "\n"
                exclude.write_text(
                    existing + f"{WORKTREE_DIR}/\n", encoding="utf-8"
                )
        except OSError as exc:  # pragma: no cover - best effort
            logger.debug("Could not update .git/info/exclude: %s", exc)

    def create_worktree(self, job_id: str, run_id: str) -> WorktreeInfo:
        """Create an isolated worktree for a background run.

        The worktree is ``.agent_worktrees/<job_id>_<run_id>`` on the branch
        ``agent/auto/<job_id>/<run_id>``.  The user's active working tree is
        never modified.
        """
        from backend.core.state import utc_now

        if not self.is_repo():
            raise GitError(f"{self.root} is not a git repository")

        self._ensure_worktree_dir_ignored()

        job_segment = sanitize_branch_segment(job_id)
        run_segment = sanitize_branch_segment(run_id)
        branch = f"agent/auto/{job_segment}/{run_segment}"
        target = self.root / WORKTREE_DIR / f"{job_segment}_{run_segment}"

        if target.exists():
            # A leftover worktree from a crashed run — clear it first.
            self.remove_worktree(target)

        try:
            self._git("worktree", "add", "-b", branch, str(target))
        except GitError:
            # The branch may survive a crashed run; reuse it if it is free.
            exists = self._git_optional("rev-parse", "--verify", branch)
            if exists is None:
                raise
            self._git("worktree", "add", str(target), branch)

        return WorktreeInfo(
            path=target,
            branch=branch,
            job_id=str(job_id),
            run_id=str(run_id),
            created_at=utc_now(),
        )

    def get_worktree_diff(self, worktree_path: Path | str) -> str:
        """Capture the full diff and status summary of a worktree."""
        path = Path(worktree_path)
        if not path.exists():
            return ""

        status = self._git_in(path, "status", "--porcelain", "-uall").stdout
        diff = self._git_in(path, "diff", "--no-color").stdout
        staged = self._git_in(path, "diff", "--no-color", "--cached").stdout

        sections: list[str] = []
        branch = self._git_in(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch:
            sections.append(f"## branch: {branch}")
        if status.strip():
            sections.append("## status\n" + status.strip())
        if staged.strip():
            sections.append("## staged diff\n" + staged.strip())
        if diff.strip():
            sections.append("## diff\n" + diff.strip())

        # Untracked files are not part of ``git diff`` — show them as adds.
        untracked = [
            line[3:].strip().strip('"')
            for line in status.splitlines()
            if line.startswith("?? ")
        ]
        for name in untracked:
            addition = self._git_diff_no_index(path, name)
            body = "\n".join(
                line for line in addition.splitlines() if not line.startswith("warning:")
            )
            if body.strip():
                sections.append(f"## untracked: {name}\n{body.strip()}")

        return "\n\n".join(sections)

    def remove_worktree(
        self, worktree_path: Path | str, delete_branch: bool = False
    ) -> bool:
        """Remove a worktree (and optionally its branch).

        Returns ``True`` when the worktree was removed.
        """
        path = Path(worktree_path)
        branch = ""
        try:
            branch = self._git_in(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        except GitError:
            branch = ""

        removed = False
        if path.exists():
            self._git("worktree", "remove", "--force", str(path))
            removed = True
        else:
            # The directory is gone but git may still track the worktree.
            self._git_optional("worktree", "prune")
        self._git_optional("worktree", "prune")

        if delete_branch and branch and branch != "HEAD":
            self._git_optional("branch", "-D", branch)
        return removed

    def list_worktrees(self) -> list[dict[str, str]]:
        """Every worktree registered with this repository."""
        completed = self._git_optional("worktree", "list", "--porcelain")
        if completed is None:
            return []
        entries: list[dict[str, str]] = []
        current: dict[str, str] = {}
        for line in completed.stdout.splitlines():
            line = line.strip()
            if not line:
                if current:
                    entries.append(current)
                    current = {}
                continue
            if line.startswith("worktree "):
                current = {"path": line[len("worktree ") :], "branch": ""}
            elif line.startswith("branch "):
                current["branch"] = line[len("branch ") :]
        if current:
            entries.append(current)
        return entries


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
