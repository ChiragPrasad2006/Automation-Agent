"""Workspace security: path containment, secret blocking and ignore rules."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.security.workspace import (
    SecretFileError,
    WorkspaceError,
    WorkspaceGuard,
    build_guard,
)


@pytest.fixture
def workspace(tmp_path: Path) -> WorkspaceGuard:
    root = tmp_path / "project"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=abc\n", encoding="utf-8")
    (root / "server.pem").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    (root / "id_rsa").write_text("private\n", encoding="utf-8")
    (root / "credentials.json").write_text("{}\n", encoding="utf-8")
    (root / "my_secret_notes.txt").write_text("nope\n", encoding="utf-8")
    (root / ".gitignore").write_text("ignored/\n*.log\nbuild_output/\n", encoding="utf-8")
    (root / "ignored").mkdir()
    (root / "ignored" / "hidden.py").write_text("x = 1\n", encoding="utf-8")
    (root / "debug.log").write_text("noise\n", encoding="utf-8")
    (root / "build_output").mkdir()
    (root / "build_output" / "out.txt").write_text("x\n", encoding="utf-8")
    return build_guard(root)


# ------------------------------------------------------------------ containment
def test_resolve_returns_a_path_inside_the_root(workspace: WorkspaceGuard) -> None:
    resolved = workspace.resolve("src/app.py")
    assert resolved == (workspace.root / "src" / "app.py").resolve()
    assert workspace.root in resolved.parents


def test_parent_traversal_is_rejected(workspace: WorkspaceGuard) -> None:
    with pytest.raises(WorkspaceError):
        workspace.resolve("../outside.txt")


def test_nested_parent_traversal_is_rejected(workspace: WorkspaceGuard) -> None:
    with pytest.raises(WorkspaceError):
        workspace.resolve("src/../../outside.txt")


def test_absolute_path_outside_the_root_is_rejected(workspace: WorkspaceGuard) -> None:
    outside = str(workspace.root.parent / "outside.txt")
    with pytest.raises(WorkspaceError):
        workspace.resolve(outside)


def test_unc_path_is_rejected(workspace: WorkspaceGuard) -> None:
    with pytest.raises(WorkspaceError):
        workspace.resolve(r"\\server\share\file.txt")


def test_absolute_path_inside_the_root_is_accepted(workspace: WorkspaceGuard) -> None:
    inside = str(workspace.root / "src" / "app.py")
    resolved = workspace.resolve(inside)
    assert resolved == (workspace.root / "src" / "app.py").resolve()


@pytest.mark.skipif(os.name != "nt", reason="symlinks need privileges on Windows")
def test_symlink_escaping_the_workspace_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("nope\n", encoding="utf-8")
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation not permitted")
    guard = build_guard(root)
    with pytest.raises(WorkspaceError):
        guard.resolve("link/secret.txt")


def test_symlinked_parent_pointing_outside_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation not permitted")
    guard = build_guard(root)
    with pytest.raises(WorkspaceError):
        guard.resolve("link/secret.txt")


# ---------------------------------------------------------------------- secrets
@pytest.mark.parametrize(
    "name",
    [".env", "server.pem", "private.key", "id_rsa", "credentials.json", "my_secret_notes.txt"],
)
def test_secret_files_are_blocked(workspace: WorkspaceGuard, name: str) -> None:
    assert workspace.is_secret(workspace.root / name) is True
    with pytest.raises(SecretFileError):
        workspace.ensure_not_secret(workspace.root / name, action="read")


def test_env_variant_is_blocked(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env.production").write_text("SECRET=1\n", encoding="utf-8")
    guard = build_guard(root)
    assert guard.is_secret(root / ".env.production") is True


def test_normal_files_are_not_secret(workspace: WorkspaceGuard) -> None:
    assert workspace.is_secret(workspace.root / "src" / "app.py") is False


def test_secret_allowlist_permits_an_explicitly_allowed_file(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "config.pem").write_text("x\n", encoding="utf-8")
    guard = build_guard(root, secret_allowlist=["config.pem"])
    assert guard.is_secret(root / "config.pem") is False


# --------------------------------------------------------------------- ignores
def test_gitignore_directory_is_ignored(workspace: WorkspaceGuard) -> None:
    assert workspace.is_ignored(workspace.root / "ignored") is True
    assert workspace.is_ignored(workspace.root / "ignored" / "hidden.py") is True


def test_gitignore_glob_is_ignored(workspace: WorkspaceGuard) -> None:
    assert workspace.is_ignored(workspace.root / "debug.log") is True


def test_aiignore_is_respected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".aiignore").write_text("private_notes/\n", encoding="utf-8")
    (root / "private_notes").mkdir()
    (root / "private_notes" / "note.md").write_text("x\n", encoding="utf-8")
    (root / "visible.md").write_text("x\n", encoding="utf-8")
    guard = build_guard(root)
    assert guard.is_ignored(root / "private_notes") is True
    assert guard.is_ignored(root / "visible.md") is False


def test_walk_skips_ignored_entries(workspace: WorkspaceGuard) -> None:
    names = {path.name for path, _depth in workspace.walk(max_depth=3)}
    assert "ignored" not in names
    assert "debug.log" not in names
    assert "app.py" in names


def test_walk_skips_virtualenv_and_build_directories(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    for name in (".venv", "venv", "node_modules", "__pycache__", "dist", "build"):
        (root / name).mkdir()
        (root / name / "junk.py").write_text("x\n", encoding="utf-8")
    (root / "keep.py").write_text("x\n", encoding="utf-8")
    guard = build_guard(root)
    names = {path.name for path, _depth in guard.walk(max_depth=3)}
    assert "keep.py" in names
    for skipped in (".venv", "venv", "node_modules", "__pycache__", "dist", "build"):
        assert skipped not in names


def test_iter_files_only_yields_files(workspace: WorkspaceGuard) -> None:
    files = {path.name for path in workspace.iter_files()}
    assert "app.py" in files
    assert "src" not in files


def test_gitignore_negation_can_re_include_a_file(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".gitignore").write_text("*.log\n!keep.log\n", encoding="utf-8")
    guard = build_guard(root)
    assert guard.is_ignored(root / "noise.log") is True
    assert guard.is_ignored(root / "keep.log") is False
