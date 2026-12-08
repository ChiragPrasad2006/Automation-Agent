"""Exhaustive security invariants — every rule, every non-default variant.

Both bugs found during the Phase 2 review hid in a *variant* rather than the
default case: a secret file that was not a dotfile, and a file that was not
LF-terminated.  These tests therefore enumerate the variants of each rule
instead of sampling one case per rule.

The catalogue of variants lives in the module-level tables below, so a new
pattern can be added once and is then exercised by every rule.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from backend.execution.command_runner import CommandRunner, build_child_env
from backend.security.policy import (
    TIER_EXECUTE,
    TIER_MODIFY,
    TIER_READ,
    TIER_SENSITIVE,
    PermissionManager,
)
from backend.security.workspace import (
    SecretFileError,
    WorkspaceError,
    build_guard,
)
from backend.tools.context import build_context
from backend.tools.filesystem import (
    list_directory,
    read_file,
    search_content,
    search_files,
)

# --------------------------------------------------------------- catalogues
#: Every secret pattern the workspace guard blocks.  Deliberately includes
#: non-hidden names, because "is it a dotfile" is not the rule.
SECRET_VARIANTS: tuple[tuple[str, str], ...] = (
    (".env", "SECRET=1\n"),
    (".env.production", "SECRET=1\n"),
    ("server.pem", "PRIVATE KEY abc\n"),
    ("private.key", "PRIVATE KEY abc\n"),
    ("id_rsa", "PRIVATE KEY abc\n"),
    ("credentials.json", '{"api_key": "abc"}\n'),
    ("my_secret_notes.txt", "TOKEN=abc\n"),
    ("my.secret.file.txt", "TOKEN=abc\n"),
    ("SECRET.TXT", "TOKEN=abc\n"),
    ("Server.PEM", "PRIVATE KEY abc\n"),
    ("nested/deep/server.pem", "PRIVATE KEY abc\n"),
    ("nested/deep/credentials.json", '{"api_key": "abc"}\n'),
)

#: A visible marker unique to each secret file, so a content search for it
#: must never return a hit.
SECRET_MARKER = "UNIQUEMARKER"

#: Path inputs that must never resolve outside the workspace root.
ESCAPE_ATTEMPTS: tuple[str, ...] = (
    "../outside.txt",
    "..\\outside.txt",
    "sub/../../outside.txt",
    "./../outside.txt",
    "sub/./../../outside.txt",
    "....//outside.txt",
    "%2e%2e/outside.txt",
    "sub/..%2f..%2foutside.txt",
    "\\..\\outside.txt",
    "/../outside.txt",
    "C:/Windows/System32/drivers/etc/hosts",
    "D:/",
    "C:relative_path",
    "\\\\localhost\\c$\\Windows\\System32\\config\\SAM",
    "//server/share/file.txt",
    "\\\\?\\C:\\Windows\\System32\\config\\SAM",
    "\\\\.\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy1",
)

#: NTFS alternate data stream syntax.  These stay inside the workspace, so
#: they must resolve — but a stream of a *secret* file must still be blocked.
ADS_CANDIDATES: tuple[str, ...] = (
    "file.txt::$DATA",
    "file.txt:stream",
    "server.pem:backup",
    ".env:hidden",
)

#: Environment variable names that must never be forwarded to a child.
SECRET_ENV_NAMES: tuple[str, ...] = (
    "MY_API_KEY",
    "MY_TOKEN",
    "MY_SECRET",
    "MY_PASSWORD",
    "MY_CREDENTIAL",
    "MY_AUTH",
    "MY_SESSION",
    "MY_COOKIE",
    "api_key",
    "TOKEN",
    "Secret",
    "PASSWORD",
)

#: Ignore-rule variants and the paths they must hide.  The third column is a
#: path the rule must NOT hide (git semantics), when there is one.
IGNORE_CASES: tuple[tuple[str, str, str], ...] = (
    ("*.log\n", "debug.log", ""),
    ("build/\n", "build/out.txt", ""),
    # An anchored rule applies to the ignore file's directory only.
    ("/root_only.txt\n", "root_only.txt", "sub/root_only.txt"),
    ("docs/**/temp.md\n", "docs/a/b/temp.md", ""),
    ("temp?.txt\n", "temp1.txt", ""),
    ("*.tmp\n", "scratch.tmp", ""),
    ("# a comment\n\n*.bak\n", "old.bak", ""),
    ("*.dat\r\n", "data.dat", ""),
    ("secrets/\n", "secrets/key.txt", "secrets_backup/key.txt"),
)


@pytest.fixture
def secret_project(tmp_path: Path) -> Path:
    """A project containing every secret variant plus visible control files."""
    root = tmp_path / "project"
    root.mkdir()
    for name, body in SECRET_VARIANTS:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{SECRET_MARKER}\n{body}", encoding="utf-8")
    (root / "visible.py").write_text(f"VALUE = {SECRET_MARKER}\n", encoding="utf-8")
    return root


@pytest.fixture
def context(secret_project: Path):
    return build_context(project_root=str(secret_project))


# ------------------------------------------------------- secret containment
@pytest.mark.parametrize("name,_body", SECRET_VARIANTS, ids=[n for n, _ in SECRET_VARIANTS])
def test_secret_variants_are_detected(secret_project: Path, name: str, _body: str) -> None:
    guard = build_guard(secret_project)
    assert guard.is_secret(secret_project / name) is True


@pytest.mark.parametrize("name,_body", SECRET_VARIANTS, ids=[n for n, _ in SECRET_VARIANTS])
def test_secret_variants_cannot_be_read(secret_project: Path, context, name: str, _body: str) -> None:
    with pytest.raises(SecretFileError):
        read_file(name, context=context)


@pytest.mark.parametrize("name,_body", SECRET_VARIANTS, ids=[n for n, _ in SECRET_VARIANTS])
def test_secret_variants_are_absent_from_search_results(
    secret_project: Path, context, name: str, _body: str
) -> None:
    result = search_content(SECRET_MARKER, context=context)
    leaked = [match for match in result["matches"] if match["file"] == name]
    assert leaked == [], f"{name} leaked into search results: {leaked}"


@pytest.mark.parametrize("name,_body", SECRET_VARIANTS, ids=[n for n, _ in SECRET_VARIANTS])
def test_secret_variants_are_absent_from_file_search(
    secret_project: Path, context, name: str, _body: str
) -> None:
    result = search_files(Path(name).name, context=context)
    leaked = [match for match in result["matches"] if match["path"] == name]
    assert leaked == [], f"{name} leaked into search_files: {leaked}"


@pytest.mark.parametrize("name,_body", SECRET_VARIANTS, ids=[n for n, _ in SECRET_VARIANTS])
def test_secret_variants_are_absent_from_directory_listings(
    secret_project: Path, context, name: str, _body: str
) -> None:
    listing = list_directory(".", context=context)
    listed = {entry["path"] for entry in listing["entries"]}
    assert name not in listed, f"{name} was listed"


def test_visible_files_still_searchable(context) -> None:
    """The secret filter must not swallow ordinary source files."""
    result = search_content(SECRET_MARKER, context=context)
    assert "visible.py" in {match["file"] for match in result["matches"]}


def test_secret_allowlist_re_enables_one_exact_file(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "server.pem").write_text("key\n", encoding="utf-8")
    (root / "other.pem").write_text("key\n", encoding="utf-8")

    guard = build_guard(root, secret_allowlist=["server.pem"])
    assert guard.is_secret(root / "server.pem") is False
    assert guard.is_secret(root / "other.pem") is True


# ------------------------------------------------------- path containment
@pytest.mark.parametrize("attack", ESCAPE_ATTEMPTS)
def test_escape_attempts_are_rejected(tmp_path: Path, attack: str) -> None:
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    guard = build_guard(root)
    with pytest.raises(WorkspaceError):
        guard.resolve(attack)


def test_absolute_path_inside_the_root_is_accepted(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "file.txt").write_text("ok\n", encoding="utf-8")
    guard = build_guard(root)
    resolved = guard.resolve(str(root / "file.txt"))
    assert resolved == (root / "file.txt").resolve()


@pytest.mark.parametrize("candidate", ADS_CANDIDATES)
def test_alternate_data_streams_stay_inside_the_root(tmp_path: Path, candidate: str) -> None:
    """A stream of a file inside the workspace must not escape it."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "file.txt").write_text("ok\n", encoding="utf-8")
    (root / "server.pem").write_text("key\n", encoding="utf-8")
    guard = build_guard(root)
    resolved = guard.resolve(candidate)
    assert str(resolved).lower().startswith(str(root).lower())


@pytest.mark.parametrize("candidate", ["server.pem:backup", ".env:hidden"])
def test_alternate_data_stream_of_a_secret_is_blocked(
    tmp_path: Path, candidate: str
) -> None:
    """A named stream of a secret file must not bypass the blocklist.

    An NTFS alternate data stream is a stream *of* the base file, so it holds
    the same sensitivity.  Plain Python can read it, which is exactly why the
    tool must refuse it.
    """
    root = tmp_path / "project"
    root.mkdir()
    (root / "server.pem").write_text("key\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")

    # Create a real alternate data stream on the secret file.
    try:
        with open(str(root / candidate), "w", encoding="utf-8") as handle:
            handle.write("STREAM_SECRET=leaked-value\n")
    except OSError:
        pytest.skip("alternate data streams are not supported here")
    assert (root / candidate).exists()

    guard = build_guard(root)
    assert guard.is_secret(root / candidate) is True

    context = build_context(project_root=str(root))
    with pytest.raises(SecretFileError):
        read_file(candidate, context=context)


@pytest.mark.skipif(os.name != "nt", reason="symlinks need privileges on Windows")
def test_symlinked_directory_with_missing_child_is_rejected(tmp_path: Path) -> None:
    """A symlink escape must be caught even when the child does not exist."""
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
        guard.resolve("link/does_not_exist.txt")


# ------------------------------------------------------------ ignore rules
@pytest.mark.parametrize("rule,hidden_path,visible_path", IGNORE_CASES)
def test_ignore_rule_variants(
    tmp_path: Path, rule: str, hidden_path: str, visible_path: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".gitignore").write_text(rule, encoding="utf-8")
    path = root / hidden_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    (root / "visible.txt").write_text("x\n", encoding="utf-8")

    guard = build_guard(root)
    assert guard.is_ignored(root / hidden_path) is True, f"{rule!r} should hide {hidden_path}"
    assert guard.is_ignored(root / "visible.txt") is False
    if visible_path:
        other = root / visible_path
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("x\n", encoding="utf-8")
        assert (
            guard.is_ignored(other) is False
        ), f"{rule!r} must not hide {visible_path}"


def test_negated_rule_re_includes_a_file(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".gitignore").write_text("*.log\n!keep.log\n", encoding="utf-8")
    guard = build_guard(root)
    assert guard.is_ignored(root / "noise.log") is True
    assert guard.is_ignored(root / "keep.log") is False


def test_aiignore_is_applied_to_search_results(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".aiignore").write_text("private/\n", encoding="utf-8")
    (root / "private").mkdir()
    (root / "private" / "note.py").write_text("NEEDLE = 1\n", encoding="utf-8")
    (root / "visible.py").write_text("NEEDLE = 2\n", encoding="utf-8")

    context = build_context(project_root=str(root))
    files = {match["file"] for match in search_content("NEEDLE", context=context)["matches"]}
    assert "visible.py" in files
    assert "private/note.py" not in files


# ------------------------------------------------------------ env scrubbing
@pytest.mark.parametrize("name", SECRET_ENV_NAMES)
def test_secret_env_overrides_are_dropped(monkeypatch, name: str) -> None:
    monkeypatch.setenv(name, "should-not-travel")
    env = build_child_env({name: "should-not-travel"})
    assert name not in env


def test_non_secret_env_override_is_forwarded() -> None:
    env = build_child_env({"MY_PROJECT_FLAG": "ok"})
    assert env["MY_PROJECT_FLAG"] == "ok"


@pytest.mark.parametrize(
    "name", ["PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "PATHEXT", "USERNAME", "USERPROFILE"]
)
def test_allowlisted_env_vars_are_present(name: str) -> None:
    env = build_child_env()
    assert name in env


def test_parent_secrets_do_not_reach_the_child(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BACKEND_CLOUD_API_KEY", "super-secret-value")
    monkeypatch.setenv("DSH_API_KEY", "another-secret")
    work = tmp_path / "work"
    work.mkdir()
    runner = CommandRunner(artifact_dir=tmp_path / "artifacts")
    result = runner.run(
        [
            sys.executable,
            "-c",
            "import os;"
            "print(os.environ.get('BACKEND_CLOUD_API_KEY','ABSENT'));"
            "print(os.environ.get('DSH_API_KEY','ABSENT'))",
        ],
        cwd=work,
        timeout=60,
    )
    assert "super-secret-value" not in result.stdout
    assert "another-secret" not in result.stdout
    # The artifact log must not contain them either.
    assert "super-secret-value" not in Path(result.log_path).read_text(encoding="utf-8")


# ------------------------------------------------------------------ policy
def test_sensitive_tier_cannot_be_auto_approved() -> None:
    manager = PermissionManager(
        project_overrides={"auto_approve": ["filesystem.delete_file"], "tool_tiers": {}, "denied": []}
    )
    assert manager.requires_approval("filesystem.delete_file") is True


def test_modify_tier_can_be_auto_approved() -> None:
    manager = PermissionManager(
        project_overrides={"auto_approve": ["filesystem.edit_file"], "tool_tiers": {}, "denied": []}
    )
    assert manager.requires_approval("filesystem.edit_file") is False
    # ...but not the sensitive tier next to it.
    assert manager.requires_approval("filesystem.delete_file") is True


def test_read_tier_never_requires_approval() -> None:
    manager = PermissionManager()
    assert manager.requires_approval("filesystem.read_file") is False


def test_tier_floors_cannot_be_lowered() -> None:
    """A tool with a floor must not be demoted below it by a project."""
    manager = PermissionManager(
        project_overrides={"tool_tiers": {"system.echo_with_approval": TIER_READ}, "auto_approve": [], "denied": []}
    )
    assert manager.tier_of("system.echo_with_approval") == TIER_EXECUTE


def test_tier_can_be_raised_by_a_project() -> None:
    manager = PermissionManager(
        project_overrides={"tool_tiers": {"filesystem.read_file": TIER_MODIFY}, "auto_approve": [], "denied": []}
    )
    assert manager.tier_of("filesystem.read_file") == TIER_MODIFY
    assert manager.requires_approval("filesystem.read_file") is True


def test_denied_tool_always_requires_approval() -> None:
    manager = PermissionManager(
        project_overrides={"denied": ["filesystem.edit_file"], "tool_tiers": {}, "auto_approve": []}
    )
    assert manager.requires_approval("filesystem.edit_file") is True


def test_sensitive_tier_label() -> None:
    manager = PermissionManager()
    assert manager.tier_label("filesystem.delete_file") == "Tier 3 Sensitive"
    assert manager.tier_of("filesystem.delete_file") == TIER_SENSITIVE


# --------------------------------------------------------- interpreter path
def test_interpreter_is_always_absolute(tmp_path: Path) -> None:
    from backend.projects.environment import resolve_interpreter

    root = tmp_path / "project"
    root.mkdir()
    env = resolve_interpreter(root, configured=sys.executable)
    assert Path(env.interpreter).is_absolute()
    assert env.valid is True
