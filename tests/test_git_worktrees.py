"""Phase 6 — git worktree isolation for background jobs.

A background job must never mutate the user's active working tree: it runs
in its own worktree on its own branch, and the diff is collected for review.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from backend.projects.git_manager import GitError, GitManager


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=True,
    )
    return completed.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.email", "agent@example.com")
    git(root, "config", "user.name", "Agent")
    (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "README.md").write_text("# Repo\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-m", "initial")
    return root


def test_a_worktree_is_created_on_its_own_branch(repo: Path) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")

    assert info.path.exists()
    assert info.branch == "agent/auto/job1/run1"
    assert info.path == repo / ".agent_worktrees" / "job1_run1"
    assert git(info.path, "rev-parse", "--abbrev-ref", "HEAD").strip() == info.branch


def test_an_edit_in_the_worktree_leaves_the_main_working_tree_untouched(
    repo: Path,
) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")

    (info.path / "app.py").write_text("VALUE = 42\n", encoding="utf-8")

    # The user's tree still has the original content and a clean status.
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    status = git(repo, "status", "--porcelain").strip()
    assert status == "", f"the main working tree must stay clean, got: {status!r}"


def test_the_worktree_diff_captures_the_change(repo: Path) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")
    (info.path / "app.py").write_text("VALUE = 42\n", encoding="utf-8")

    diff = manager.get_worktree_diff(info.path)
    assert "-VALUE = 1" in diff
    assert "+VALUE = 42" in diff
    assert "app.py" in diff


def test_the_worktree_diff_also_shows_untracked_files(repo: Path) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")
    (info.path / "new_module.py").write_text("ADDED = True\n", encoding="utf-8")

    diff = manager.get_worktree_diff(info.path)
    assert "new_module.py" in diff
    assert "+ADDED = True" in diff


def test_the_worktree_diff_handles_nested_untracked_directory(repo: Path) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")
    nested = info.path / "pkg" / "sub"
    nested.mkdir(parents=True)
    (nested / "helper.py").write_text("NESTED = 99\n", encoding="utf-8")

    diff = manager.get_worktree_diff(info.path)
    assert "helper.py" in diff
    assert "+NESTED = 99" in diff


def test_a_worktree_is_removed_cleanly(repo: Path) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")
    (info.path / "app.py").write_text("VALUE = 42\n", encoding="utf-8")

    assert manager.remove_worktree(info.path) is True
    assert not info.path.exists()
    # The worktree is no longer registered with the repository.
    assert all(entry["path"] != str(info.path) for entry in manager.list_worktrees())


def test_removing_a_worktree_can_also_delete_its_branch(repo: Path) -> None:
    manager = GitManager(repo)
    info = manager.create_worktree("job1", "run1")

    manager.remove_worktree(info.path, delete_branch=True)

    branches = git(repo, "branch", "--list").strip()
    assert info.branch not in branches


def test_a_worktree_on_a_non_repository_raises(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    manager = GitManager(plain)
    with pytest.raises(GitError):
        manager.create_worktree("job1", "run1")
