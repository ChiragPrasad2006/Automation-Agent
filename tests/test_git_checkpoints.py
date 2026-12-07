"""Git shadow checkpoints: creation without side effects and clean rollback."""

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


def test_status_reports_the_branch_and_clean_tree(repo: Path) -> None:
    manager = GitManager(repo)
    status = manager.get_status()
    assert status.is_repo is True
    assert status.clean is True
    assert status.branch


def test_status_reports_modified_and_untracked_files(repo: Path) -> None:
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "new.txt").write_text("hello\n", encoding="utf-8")
    manager = GitManager(repo)
    status = manager.get_status()
    assert status.clean is False
    assert "app.py" in status.unstaged
    assert "new.txt" in status.untracked


def test_diff_contains_the_change(repo: Path) -> None:
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    diff = GitManager(repo).get_diff()
    assert "-VALUE = 1" in diff
    assert "+VALUE = 2" in diff


def test_checkpoint_does_not_disturb_the_working_tree(repo: Path) -> None:
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    manager = GitManager(repo)
    before_status = manager.get_status()
    before_stash = git(repo, "stash", "list")

    checkpoint = manager.create_shadow_checkpoint(label="before edit")

    assert checkpoint.commit_sha, "a shadow checkpoint must capture a commit"
    assert manager.get_status().unstaged == before_status.unstaged
    assert git(repo, "stash", "list") == before_stash
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def test_checkpoint_records_the_changed_files(repo: Path) -> None:
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "new.txt").write_text("hello\n", encoding="utf-8")
    checkpoint = GitManager(repo).create_shadow_checkpoint(label="before edit")
    assert "app.py" in checkpoint.files
    assert "new.txt" in checkpoint.files


def test_rollback_restores_the_original_file(repo: Path) -> None:
    original = (repo / "app.py").read_text(encoding="utf-8")
    manager = GitManager(repo)
    checkpoint = manager.create_shadow_checkpoint(label="before edit")

    (repo / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 999\n"

    restored = manager.rollback_checkpoint(checkpoint)
    assert (repo / "app.py").read_text(encoding="utf-8") == original
    assert isinstance(restored, list)


def test_rollback_of_a_clean_checkpoint_restores_the_committed_state(repo: Path) -> None:
    original = (repo / "app.py").read_text(encoding="utf-8")
    manager = GitManager(repo)
    checkpoint = manager.create_shadow_checkpoint(label="clean")
    # A clean tree still yields a restorable snapshot (HEAD).
    assert checkpoint.commit_sha

    (repo / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
    manager.rollback_checkpoint(checkpoint)
    assert (repo / "app.py").read_text(encoding="utf-8") == original


def test_checkpoint_on_a_non_repository_raises(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    manager = GitManager(plain)
    assert manager.is_repo() is False
    assert manager.get_status().is_repo is False
    assert manager.get_diff() == ""
    with pytest.raises(GitError):
        manager.create_shadow_checkpoint(label="nope")


def test_checkpoints_do_not_pile_up_in_the_stash_list(repo: Path) -> None:
    manager = GitManager(repo)
    for index in range(3):
        (repo / "app.py").write_text(f"VALUE = {index}\n", encoding="utf-8")
        manager.create_shadow_checkpoint(label=f"cp{index}")
    assert git(repo, "stash", "list").strip() == ""
