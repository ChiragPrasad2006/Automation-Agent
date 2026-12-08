"""Filesystem tools: reading, searching, the block editor and diff previews."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.security.policy import TIER_MODIFY, TIER_READ, TIER_SENSITIVE
from backend.security.workspace import SecretFileError
from backend.tools.context import build_context
from backend.tools.filesystem import (
    EditBlock,
    ToolInputError,
    create_file,
    delete_file,
    edit_file,
    list_directory,
    move_file,
    preview_create_file,
    preview_edit_file,
    read_file,
    search_content,
    search_files,
)
from backend.tools.registry import ToolRegistry
from backend.tools.phase2 import register_phase2_tools


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    (root / "src" / "util.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    (root / "README.md").write_text("# Project\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=abc\n", encoding="utf-8")
    # Non-hidden secret files: a pattern such as "*.pem" is not a dotfile,
    # so hidden-file filtering alone does not exclude them.
    (root / "server.pem").write_text("PRIVATE_KEY = abc123\n", encoding="utf-8")
    (root / "credentials.json").write_text('{"api_key": "AKIA-SECRET"}\n', encoding="utf-8")
    (root / "my_secret_notes.txt").write_text("TOKEN=hunter2\n", encoding="utf-8")
    (root / "config.key").write_text("ssh-rsa AAAA-SECRET\n", encoding="utf-8")
    (root / "notes.log").write_text("ignored\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    return root


@pytest.fixture
def context(project: Path):
    return build_context(
        project_root=str(project),
        project_id="proj_test",
        session_id="sess_test",
        run_id="run_test",
    )


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    register_phase2_tools(reg)
    return reg


# ------------------------------------------------------------------ read_file
def test_read_file_returns_line_numbered_content(context) -> None:
    result = read_file("src/app.py", context=context)
    assert result["path"] == "src/app.py"
    assert result["total_lines"] == 6
    assert result["content"].splitlines()[0].endswith("def add(a, b):")


def test_read_file_honours_the_line_range(context) -> None:
    result = read_file("src/app.py", start_line=2, end_line=3, context=context)
    assert "return a + b" in result["content"]
    assert "def sub" not in result["content"]
    assert result["start_line"] == 2
    assert result["end_line"] == 3


def test_read_file_caps_the_window(context) -> None:
    big = context.root_path / "big.txt"
    big.write_text("\n".join(f"line {n}" for n in range(1000)), encoding="utf-8")
    result = read_file("big.txt", context=context)
    assert result["end_line"] - result["start_line"] + 1 <= 400
    assert result["truncated"] is True


def test_read_file_refuses_a_secret_file(context) -> None:
    with pytest.raises(SecretFileError):
        read_file(".env", context=context)


def test_read_file_refuses_a_binary_file(context) -> None:
    binary = context.root_path / "blob.bin"
    binary.write_bytes(b"\x00\x01\x02binary")
    with pytest.raises(ToolInputError):
        read_file("blob.bin", context=context)


def test_read_file_rejects_a_path_outside_the_project(context) -> None:
    with pytest.raises(Exception):
        read_file("../outside.txt", context=context)


# -------------------------------------------------------------- search_files
def test_search_files_finds_matching_names(context) -> None:
    result = search_files("*.py", context=context)
    paths = {match["path"] for match in result["matches"]}
    assert "src/app.py" in paths
    assert "src/util.py" in paths


def test_search_files_respects_gitignore(context) -> None:
    result = search_files("*.log", context=context)
    assert result["matches"] == []


# ------------------------------------------------------------ search_content
def test_search_content_returns_file_line_and_snippet(context) -> None:
    result = search_content("def add", context=context)
    assert result["count"] >= 2
    first = result["matches"][0]
    assert "file" in first and "line" in first and "snippet" in first
    assert "def add" in first["snippet"]


def test_search_content_is_case_insensitive_by_default(context) -> None:
    result = search_content("DEF ADD", context=context)
    assert result["count"] >= 1


def test_search_content_respects_the_glob_filter(context) -> None:
    result = search_content("def add", glob="util.py", context=context)
    assert result["count"] == 1
    assert result["matches"][0]["file"] == "src/util.py"


def test_search_content_caps_the_number_of_matches(context) -> None:
    result = search_content("a", max_results=2, context=context)
    assert len(result["matches"]) <= 2


def test_search_content_skips_binary_files(context) -> None:
    binary = context.root_path / "blob.bin"
    binary.write_bytes(b"\x00def add\x00")
    result = search_content("def add", context=context)
    assert all("blob.bin" not in match["file"] for match in result["matches"])


# ------------------------------------------------- secrets must stay invisible
@pytest.mark.parametrize(
    "name",
    ["server.pem", "credentials.json", "my_secret_notes.txt", "config.key", ".env"],
)
def test_search_content_never_returns_secret_files(context, name: str) -> None:
    """A secret must not leak through search results.

    Secret patterns such as ``*.pem`` are not dotfiles, so hidden-file
    filtering alone does not exclude them — the secret rules must.
    """
    result = search_content("SECRET", context=context)
    leaked = [match for match in result["matches"] if match["file"] == name]
    assert leaked == [], f"{name} leaked into search results: {leaked}"


def test_search_content_does_not_leak_secret_values(context) -> None:
    result = search_content("abc123", context=context)
    assert result["count"] == 0
    result = search_content("AKIA", context=context)
    assert result["count"] == 0
    result = search_content("hunter2", context=context)
    assert result["count"] == 0


def test_search_content_still_finds_normal_files(context) -> None:
    """The secret filter must not over-block ordinary source files."""
    result = search_content("def add", context=context)
    assert result["count"] >= 2
    assert all(not match["file"].endswith((".pem", ".key")) for match in result["matches"])


def test_search_files_does_not_return_secret_files(context) -> None:
    result = search_files("*.pem", context=context)
    assert result["matches"] == []
    result = search_files("credentials.json", context=context)
    assert result["matches"] == []


def test_list_directory_hides_secret_files(context) -> None:
    """Listing a directory must not reveal that secret files exist."""
    result = list_directory(".", context=context)
    names = {entry["name"] for entry in result["entries"]}
    for secret in ("server.pem", "credentials.json", "my_secret_notes.txt", "config.key"):
        assert secret not in names
    assert "app.py" in names


def test_read_file_still_blocks_non_hidden_secrets(context) -> None:
    with pytest.raises(SecretFileError):
        read_file("server.pem", context=context)
    with pytest.raises(SecretFileError):
        read_file("credentials.json", context=context)


def test_search_content_respects_aiignore(tmp_path: Path) -> None:
    """The ripgrep path must honour .aiignore too, not just .gitignore."""
    root = tmp_path / "project"
    root.mkdir()
    (root / ".aiignore").write_text("hidden_by_ai/\n", encoding="utf-8")
    (root / "hidden_by_ai").mkdir()
    (root / "hidden_by_ai" / "note.py").write_text("NEEDLE = 1\n", encoding="utf-8")
    (root / "visible.py").write_text("NEEDLE = 2\n", encoding="utf-8")

    context = build_context(project_root=str(root))
    result = search_content("NEEDLE", context=context)
    files = {match["file"] for match in result["matches"]}
    assert "visible.py" in files
    assert "hidden_by_ai/note.py" not in files


# ----------------------------------------------------------------- edit_file
def test_edit_file_applies_an_exact_match(context) -> None:
    result = edit_file(
        "src/app.py",
        [EditBlock(search="return a + b", replace="return a + b + 0")],
        context=context,
    )
    assert result["changed"] is True
    assert "return a + b + 0" in (context.root_path / "src" / "app.py").read_text(
        encoding="utf-8"
    )


def test_edit_file_matches_after_whitespace_normalization(context) -> None:
    target = context.root_path / "src" / "app.py"
    target.write_text(
        "def add(a, b):   \n    return a + b\n", encoding="utf-8"
    )
    result = edit_file(
        "src/app.py",
        [EditBlock(search="def add(a, b):\n    return a + b", replace="def add(a, b):\n    return a + b + 1")],
        context=context,
    )
    assert result["changed"] is True
    assert "return a + b + 1" in target.read_text(encoding="utf-8")


def test_edit_file_rejects_an_ambiguous_block(context) -> None:
    target = context.root_path / "src" / "app.py"
    target.write_text(
        "def add(a, b):\n    return a + b\n\n\ndef add2(a, b):\n    return a + b\n",
        encoding="utf-8",
    )
    with pytest.raises(ToolInputError) as excinfo:
        edit_file(
            "src/app.py",
            [EditBlock(search="return a + b", replace="return 0")],
            context=context,
        )
    message = str(excinfo.value)
    assert "matched" in message
    assert "context" in message


def test_edit_file_rejects_a_missing_block(context) -> None:
    with pytest.raises(ToolInputError) as excinfo:
        edit_file(
            "src/app.py",
            [EditBlock(search="this text does not exist", replace="x")],
            context=context,
        )
    message = str(excinfo.value)
    assert "not found" in message


def test_edit_file_preserves_crlf_line_endings(tmp_path: Path) -> None:
    """A CRLF file must keep CRLF endings.

    Rewriting it with LF would change every line of the file, so the diff the
    user approved would not match what git reports afterwards.
    """
    root = tmp_path / "crlf"
    root.mkdir()
    original = b"def add(a, b):\r\n    return a - b\r\n"
    (root / "calc.py").write_bytes(original)

    context = build_context(project_root=str(root))
    result = edit_file(
        "calc.py",
        [EditBlock(search="    return a - b", replace="    return a + b")],
        context=context,
    )
    assert result["changed"] is True
    assert result["newline"] == "crlf"

    after = (root / "calc.py").read_bytes()
    assert after == b"def add(a, b):\r\n    return a + b\r\n"
    assert b"\r\n" in after
    assert after.replace(b"\r\n", b"").count(b"\n") == 0


def test_edit_file_preserves_lf_line_endings(tmp_path: Path) -> None:
    root = tmp_path / "lf"
    root.mkdir()
    (root / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")

    context = build_context(project_root=str(root))
    result = edit_file(
        "calc.py",
        [EditBlock(search="    return a - b", replace="    return a + b")],
        context=context,
    )
    assert result["newline"] == "lf"
    assert (root / "calc.py").read_bytes() == b"def add(a, b):\n    return a + b\n"


def test_crlf_preview_matches_what_git_reports(tmp_path: Path) -> None:
    """The approved diff must match the change git actually sees.

    With ``core.autocrlf=false`` a repository stores the line endings
    verbatim, so a CRLF file rewritten with LF shows up as *every* line
    changed.  The preview would then promise a one-line fix while git
    reports a whole-file rewrite.
    """
    import subprocess

    root = tmp_path / "repo"
    root.mkdir()
    (root / "calc.py").write_bytes(
        b"def add(a, b):\r\n    return a - b\r\n\r\ndef sub(a, b):\r\n    return a - b\r\n"
    )
    for args in (
        ["init", "-q"],
        ["config", "user.email", "agent@example.com"],
        ["config", "user.name", "Agent"],
        # Store the line endings verbatim, like a repo without autocrlf.
        ["config", "core.autocrlf", "false"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-qm", "init"], check=True, capture_output=True
    )

    context = build_context(project_root=str(root))
    block = EditBlock(
        search="def add(a, b):\r\n    return a - b",
        replace="def add(a, b):\r\n    return a + b",
    )
    preview = preview_edit_file("calc.py", [block], context=context)
    edit_file("calc.py", [block], context=context)

    numstat = subprocess.run(
        ["git", "-C", str(root), "diff", "--numstat"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    added, deleted, _name = numstat.split("\t")

    preview_changed = sum(
        1
        for line in preview["diff"].splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )
    assert preview_changed == int(added) + int(deleted)
    # A one-line fix must stay a one-line fix.
    assert preview_changed == 2


def test_edit_file_does_not_write_when_a_block_fails(context) -> None:
    before = (context.root_path / "src" / "app.py").read_text(encoding="utf-8")
    with pytest.raises(ToolInputError):
        edit_file(
            "src/app.py",
            [
                EditBlock(search="return a + b", replace="return 0"),
                EditBlock(search="nope nope nope", replace="x"),
            ],
            context=context,
        )
    after = (context.root_path / "src" / "app.py").read_text(encoding="utf-8")
    assert before == after


# --------------------------------------------------------------- previews
def test_preview_edit_file_produces_a_unified_diff(context) -> None:
    preview = preview_edit_file(
        "src/app.py",
        [EditBlock(search="return a + b", replace="return a + b + 0")],
        context=context,
    )
    assert preview["kind"] == "diff"
    assert preview["path"] == "src/app.py"
    assert "--- a/src/app.py" in preview["diff"]
    assert "+++ b/src/app.py" in preview["diff"]
    assert "-    return a + b" in preview["diff"]
    assert "+    return a + b + 0" in preview["diff"]


def test_preview_does_not_modify_the_file(context) -> None:
    target = context.root_path / "src" / "app.py"
    before = target.read_text(encoding="utf-8")
    preview_edit_file(
        "src/app.py",
        [EditBlock(search="return a + b", replace="return 42")],
        context=context,
    )
    assert target.read_text(encoding="utf-8") == before


def test_preview_create_file_produces_a_diff(context) -> None:
    preview = preview_create_file("new_module.py", content="x = 1\n", context=context)
    assert preview["kind"] == "diff"
    assert "+x = 1" in preview["diff"]
    assert not (context.root_path / "new_module.py").exists()


def test_preview_create_file_rejects_an_existing_file(context) -> None:
    with pytest.raises(ToolInputError):
        preview_create_file("src/app.py", content="x\n", context=context)


# -------------------------------------------------------------- create/delete
def test_create_file_writes_the_content(context) -> None:
    result = create_file("pkg/new.py", content="VALUE = 42\n", context=context)
    assert result["created"] is True
    assert (context.root_path / "pkg" / "new.py").read_text(encoding="utf-8") == "VALUE = 42\n"


def test_create_file_refuses_to_overwrite_without_the_flag(context) -> None:
    with pytest.raises(ToolInputError):
        create_file("src/app.py", content="x\n", context=context)


def test_create_file_overwrites_when_asked(context) -> None:
    result = create_file("src/app.py", content="x = 1\n", overwrite=True, context=context)
    assert result["overwritten"] is True
    assert (context.root_path / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"


def test_delete_file_removes_the_file(context) -> None:
    result = delete_file("README.md", context=context)
    assert result["deleted"] is True
    assert not (context.root_path / "README.md").exists()


def test_move_file_renames_inside_the_project(context) -> None:
    result = move_file("README.md", "docs/README.md", context=context)
    assert result["moved"] is True
    assert (context.root_path / "docs" / "README.md").exists()
    assert not (context.root_path / "README.md").exists()


def test_move_file_cannot_escape_the_project(context) -> None:
    with pytest.raises(Exception):
        move_file("README.md", "../escaped.md", context=context)


# ------------------------------------------------------------------ listing
def test_list_directory_returns_entries_with_types(context) -> None:
    result = list_directory("src", context=context)
    names = {entry["name"] for entry in result["entries"]}
    assert {"app.py", "util.py"} <= names
    entry = next(e for e in result["entries"] if e["name"] == "app.py")
    assert entry["type"] == "file"
    assert entry["size"] > 0


def test_list_directory_hides_ignored_files(context) -> None:
    result = list_directory(".", context=context)
    names = {entry["name"] for entry in result["entries"]}
    assert "notes.log" not in names


# ------------------------------------------------------------------ registry
def test_phase2_tools_are_registered_with_the_right_tiers(registry: ToolRegistry) -> None:
    assert registry.require("filesystem.read_file").permission_tier == TIER_READ
    assert registry.require("filesystem.edit_file").permission_tier == TIER_MODIFY
    assert registry.require("filesystem.delete_file").permission_tier == TIER_SENSITIVE


def test_edit_tool_registers_a_preview_hook(registry: ToolRegistry) -> None:
    assert registry.require("filesystem.edit_file").preview is not None
    assert registry.require("filesystem.read_file").preview is None


def test_search_content_works_on_a_single_file_and_blocks_secret_file(context) -> None:
    hit = search_content("def add", path="src/app.py", context=context)
    assert hit["count"] == 1
    assert hit["matches"][0]["file"] == "src/app.py"

    with pytest.raises(SecretFileError):
        search_content("SECRET", path=".env", context=context)


def test_search_content_ignores_nested_skip_directories(tmp_path: Path) -> None:
    from backend.security.workspace import build_guard

    root = tmp_path / "project"
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "index.js").write_text("NEEDLE\n", encoding="utf-8")
    (root / "app.js").write_text("NEEDLE\n", encoding="utf-8")

    guard = build_guard(root)
    assert guard.is_ignored(root / "node_modules" / "pkg" / "index.js") is True

    ctx = build_context(project_root=str(root))
    result = search_content("NEEDLE", context=ctx)
    files = {match["file"] for match in result["matches"]}
    assert files == {"app.js"}
