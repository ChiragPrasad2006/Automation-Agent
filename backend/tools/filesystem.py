"""Filesystem and project-inspection tools for the Phase 2 coding agent.

All path handling goes through :class:`WorkspaceGuard`, so every tool is
confined to the registered project root and blocked from touching secrets.

``filesystem.edit_file`` is a *search/replace block editor* (not a unified
diff applier).  A block that matches zero or more than one time is rejected
with an actionable error — the model must include more surrounding context
rather than have the agent guess.
"""

from __future__ import annotations

import difflib
import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterable, Sequence

from pydantic import BaseModel, Field

from backend.projects.environment import inspect_packages, resolve_interpreter
from backend.projects.scanner import scan_project
from backend.security.workspace import (
    SecretFileError,
    WorkspaceError,
    WorkspaceGuard,
    build_guard,
)
from backend.tools.context import ExecutionContext

MAX_READ_LINES = 400
MAX_SEARCH_MATCHES = 50
MAX_LIST_ENTRIES = 500
BINARY_SNIFF_BYTES = 8192


class ToolInputError(ValueError):
    """Raised when a tool receives unusable arguments."""


# --------------------------------------------------------------------- schemas
class EmptyArgs(BaseModel):
    pass


class ListDirectoryArgs(BaseModel):
    path: str = Field(default=".", description="Directory relative to the project root")
    depth: int = Field(default=1, ge=1, le=5, description="How deep to list")
    include_hidden: bool = Field(default=False)


class SearchFilesArgs(BaseModel):
    pattern: str = Field(min_length=1, description="Glob pattern, e.g. '*.py'")
    path: str = Field(default=".", description="Directory to search in")
    max_results: int = Field(default=100, ge=1, le=1000)


class SearchContentArgs(BaseModel):
    pattern: str = Field(min_length=1, description="Regular expression to search for")
    path: str = Field(default=".", description="Directory to search in")
    glob: str = Field(default="", description="Only search files matching this glob")
    max_results: int = Field(default=MAX_SEARCH_MATCHES, ge=1, le=200)
    case_sensitive: bool = Field(default=False)


class ReadFileArgs(BaseModel):
    path: str = Field(min_length=1)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class EditBlock(BaseModel):
    search: str = Field(min_length=1, description="Exact text to find")
    replace: str = Field(default="", description="Replacement text")


class EditFileArgs(BaseModel):
    path: str = Field(min_length=1)
    edits: list[EditBlock] = Field(min_length=1)


class CreateFileArgs(BaseModel):
    path: str = Field(min_length=1)
    content: str = Field(default="")
    overwrite: bool = Field(default=False)


class DeleteFileArgs(BaseModel):
    path: str = Field(min_length=1)


class MoveFileArgs(BaseModel):
    source: str = Field(min_length=1)
    destination: str = Field(min_length=1)


# --------------------------------------------------------------------- helpers
def guard_for(context: ExecutionContext | None) -> WorkspaceGuard:
    """Build the workspace guard for a context (raises when unbound)."""
    if context is None or not context.has_project:
        raise ToolInputError(
            "No active project. Register a workspace first — this tool only "
            "operates inside a registered project root."
        )
    allowlist = context.settings.get("secret_allowlist") or []
    return build_guard(context.root_path, secret_allowlist=allowlist)


def _read_text_file(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            chunk = handle.read(BINARY_SNIFF_BYTES)
    except OSError:
        return False
    if b"\x00" in chunk:
        return True
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _relative(guard: WorkspaceGuard, path: Path) -> str:
    return guard.relative(path)


def unified_diff_for(
    guard: WorkspaceGuard,
    path: Path,
    new_content: str,
    *,
    old_label: str | None = None,
    new_label: str | None = None,
) -> str:
    """Build the unified diff between the current file and ``new_content``.

    Labels use the git convention (``--- a/path`` / ``+++ b/path``) so the
    frontend diff viewer can colour them consistently.
    """
    relative = _relative(guard, path)
    old_content = ""
    if path.exists() and path.is_file():
        old_content = _read_text_file(path)
    diff = difflib.unified_diff(
        old_content.splitlines(keepends=True),
        new_content.splitlines(keepends=True),
        fromfile=old_label or f"a/{relative}",
        tofile=new_label or f"b/{relative}",
        n=3,
    )
    return "".join(diff)


def _apply_search_replace(content: str, search: str, replace: str, *, path: str) -> str:
    """Apply one search/replace block with exact then normalized matching."""
    if search in content:
        occurrences = content.count(search)
        if occurrences > 1:
            raise ToolInputError(
                f"The search block for '{path}' matched {occurrences} times. "
                "Include more surrounding context so it matches exactly once."
            )
        return content.replace(search, replace, 1)

    # Normalized fallback: ignore trailing whitespace and line-ending style.
    normalized_content = content.replace("\r\n", "\n").replace("\r", "\n")
    normalized_search = search.replace("\r\n", "\n").replace("\r", "\n")

    content_lines = normalized_content.split("\n")
    search_lines = normalized_search.split("\n")

    matches: list[int] = []
    if search_lines:
        span = len(search_lines)
        for index in range(0, max(0, len(content_lines) - span + 1)):
            window = content_lines[index : index + span]
            if all(
                left.rstrip() == right.rstrip()
                for left, right in zip(window, search_lines)
            ):
                matches.append(index)

    if not matches:
        raise ToolInputError(
            f"The search block for '{path}' was not found. "
            "Re-read the file and copy the exact text to replace, including "
            "enough surrounding context to make it unique."
        )
    if len(matches) > 1:
        raise ToolInputError(
            f"The search block for '{path}' matched {len(matches)} times "
            "(after whitespace normalization). Include more surrounding "
            "context so it matches exactly once."
        )

    index = matches[0]
    replacement_lines = replace.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    replaced_lines = (
        content_lines[:index] + replacement_lines + content_lines[index + len(search_lines) :]
    )
    return "\n".join(replaced_lines)


# ----------------------------------------------------------------------- tools
def list_directory(
    path: str = ".",
    depth: int = 1,
    include_hidden: bool = False,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """List the entries of a directory inside the workspace."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"Directory not found: {path}")
    if not target.is_dir():
        raise ToolInputError(f"Not a directory: {path}")

    entries: list[dict[str, Any]] = []
    for entry, _depth in guard.walk(
        start=target, max_depth=depth, include_hidden=include_hidden
    ):
        try:
            stat = entry.stat()
            size = stat.st_size
        except OSError:
            size = 0
        entries.append(
            {
                "path": _relative(guard, entry),
                "name": entry.name,
                "type": "directory" if entry.is_dir() else "file",
                "size": size,
            }
        )
        if len(entries) >= MAX_LIST_ENTRIES:
            break

    return {
        "path": _relative(guard, target),
        "entries": entries,
        "count": len(entries),
        "truncated": len(entries) >= MAX_LIST_ENTRIES,
    }


def search_files(
    pattern: str,
    path: str = ".",
    max_results: int = 100,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Find files whose name matches a glob pattern."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"Path not found: {path}")

    matches: list[dict[str, Any]] = []
    for candidate in guard.iter_files(start=target if target.is_dir() else target.parent):
        if not fnmatch.fnmatch(candidate.name, pattern):
            relative = _relative(guard, candidate)
            if not fnmatch.fnmatch(relative, pattern):
                continue
        try:
            size = candidate.stat().st_size
        except OSError:
            size = 0
        matches.append({"path": _relative(guard, candidate), "size": size})
        if len(matches) >= max_results:
            break

    return {"pattern": pattern, "matches": matches, "count": len(matches)}


def _search_content_python(
    guard: WorkspaceGuard,
    target: Path,
    pattern: str,
    glob: str,
    max_results: int,
    case_sensitive: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Pure-Python regex search (the fallback when ripgrep is unavailable)."""
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ToolInputError(f"Invalid regular expression: {exc}") from exc

    candidates: Iterable[Path]
    if target.is_file():
        candidates = [target]
    else:
        candidates = guard.iter_files(start=target)

    matches: list[dict[str, Any]] = []
    for candidate in candidates:
        if guard.is_ignored(candidate):
            continue
        if glob and not (
            fnmatch.fnmatch(candidate.name, glob)
            or fnmatch.fnmatch(_relative(guard, candidate), glob)
        ):
            continue
        # Defence in depth: the walker already skips secrets, but never read
        # one even if that rule is relaxed later.
        if guard.is_secret(candidate):
            continue
        if _is_binary(candidate):
            continue
        try:
            content = _read_text_file(candidate)
        except OSError:
            continue
        for number, line in enumerate(content.splitlines(), start=1):
            if regex.search(line):
                matches.append(
                    {
                        "file": _relative(guard, candidate),
                        "line": number,
                        "snippet": line.strip()[:400],
                    }
                )
                if len(matches) >= max_results:
                    return matches, False
    return matches, True


def _ripgrep_available() -> bool:
    return shutil.which("rg") is not None


def search_content(
    pattern: str,
    path: str = ".",
    glob: str = "",
    max_results: int = MAX_SEARCH_MATCHES,
    case_sensitive: bool = False,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Search file contents with ripgrep (or a pure-Python fallback)."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"Path not found: {path}")
    if target.is_file():
        guard.ensure_not_secret(target, action="search")

    engine = "python"
    matches: list[dict[str, Any]] = []
    complete = True

    if _ripgrep_available():
        engine = "ripgrep"
        args = ["rg", "--json", "--line-number", "--no-messages"]
        if not case_sensitive:
            args.append("--ignore-case")
        if glob:
            args.extend(["--glob", glob])
        # ripgrep only knows .gitignore/.ignore — teach it the .aiignore file
        # so the agent never sees paths the user explicitly hid from it.
        aiignore = guard.root / ".aiignore"
        if aiignore.exists():
            args.extend(["--ignore-file", str(aiignore)])
        args.extend(["--regexp", pattern, str(target)])
        try:
            completed = subprocess.run(  # noqa: S603
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            if completed.returncode == 2:
                detail = (completed.stderr or "").strip() or "Invalid regular expression"
                raise ToolInputError(f"Invalid regular expression: {detail}")
            for line in completed.stdout.splitlines():
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if payload.get("type") != "match":
                    continue
                data = payload.get("data") or {}
                file_path = (data.get("path") or {}).get("text") or ""
                line_number = data.get("line_number") or 0
                snippet = (data.get("lines") or {}).get("text") or ""

                # ripgrep does not know our secret rules — drop those hits here.
                if not file_path:
                    continue
                candidate = Path(file_path)
                if guard.is_secret(candidate) or guard.is_ignored(candidate):
                    continue

                matches.append(
                    {
                        "file": _relative(guard, candidate),
                        "line": line_number,
                        "snippet": snippet.strip()[:400],
                    }
                )
                if len(matches) >= max_results:
                    complete = False
                    break
        except (OSError, subprocess.SubprocessError):
            engine = "python"
            matches = []

    if engine == "python":
        matches, complete = _search_content_python(
            guard, target, pattern, glob, max_results, case_sensitive
        )

    return {
        "pattern": pattern,
        "engine": engine,
        "matches": matches,
        "count": len(matches),
        "truncated": not complete,
    }


def read_file(
    path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Read a text file with optional line ranges."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"File not found: {path}")
    if target.is_dir():
        raise ToolInputError(f"{path} is a directory, not a file")
    guard.ensure_not_secret(target, action="read")

    if _is_binary(target):
        raise ToolInputError(f"Refusing to read binary file: {path}")

    content = _read_text_file(target)
    lines = content.splitlines()
    total_lines = len(lines)

    start = max(1, start_line or 1)
    end = min(total_lines, end_line or total_lines)
    if end < start:
        end = start
    window = lines[start - 1 : end]
    if len(window) > MAX_READ_LINES:
        window = window[:MAX_READ_LINES]
        end = start + len(window) - 1

    numbered = "\n".join(
        f"{number:>6}\t{text}" for number, text in enumerate(window, start=start)
    )
    return {
        "path": _relative(guard, target),
        "start_line": start,
        "end_line": end,
        "total_lines": total_lines,
        "truncated": end < total_lines,
        "content": numbered,
    }


def _detect_newline(path: Path) -> str:
    """Return the dominant line ending of an existing file.

    Windows projects commonly use CRLF.  Rewriting such a file with LF would
    change every line in the file, so the diff the user approved would not
    match what git reports afterwards.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return "\n"
    return "\r\n" if b"\r\n" in raw else "\n"


def _apply_newline_style(content: str, newline: str) -> str:
    """Convert LF-normalised content back to the file's original style."""
    if newline == "\r\n":
        return content.replace("\r\n", "\n").replace("\n", "\r\n")
    return content.replace("\r\n", "\n")


def _compute_edit(
    path: str,
    edits: Sequence[EditBlock],
    context: ExecutionContext | None,
) -> tuple[WorkspaceGuard, Path, str, str, str]:
    """Resolve the file and compute the new content (without writing).

    Returns the guard, the target path, the original content, the updated
    content (LF-normalised) and the file's original line-ending style.
    """
    guard = guard_for(context)
    target = guard.resolve(path)
    if target.exists() and target.is_dir():
        raise ToolInputError(f"{path} is a directory, not a file")
    guard.ensure_not_secret(target, action="edit")

    original = _read_text_file(target) if target.exists() else ""
    newline = _detect_newline(target) if target.exists() else "\n"
    updated = original
    for block in edits:
        updated = _apply_search_replace(
            updated, block.search, block.replace, path=_relative(guard, target)
        )
    return guard, target, original, updated, newline


def preview_edit_file(
    path: str,
    edits: list[EditBlock],
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Compute the unified diff of a pending edit (shown before approval)."""
    guard, target, _original, updated, _newline = _compute_edit(path, edits, context)
    diff = unified_diff_for(guard, target, updated)
    return {
        "kind": "diff",
        "path": _relative(guard, target),
        "diff": diff,
        "lines_changed": sum(
            1 for line in diff.splitlines() if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
        ),
    }


def edit_file(
    path: str,
    edits: list[EditBlock],
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Apply search/replace blocks to a file."""
    guard, target, original, updated, newline = _compute_edit(path, edits, context)
    if original == updated:
        return {
            "path": _relative(guard, target),
            "changed": False,
            "diff": "",
            "message": "No changes were produced by the requested edits.",
        }
    diff = unified_diff_for(guard, target, updated)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Keep the file's original line endings so the change on disk stays as
    # small as the diff the user approved.
    target.write_text(
        _apply_newline_style(updated, newline), encoding="utf-8", newline=""
    )
    return {
        "path": _relative(guard, target),
        "changed": True,
        "diff": diff,
        "edits_applied": len(edits),
        "newline": "crlf" if newline == "\r\n" else "lf",
    }


def preview_create_file(
    path: str,
    content: str = "",
    overwrite: bool = False,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Compute the unified diff of a pending file creation."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if target.exists() and not overwrite:
        raise ToolInputError(
            f"File already exists: {_relative(guard, target)}. "
            "Pass overwrite=true to replace it."
        )
    guard.ensure_not_secret(target, action="create")
    diff = unified_diff_for(guard, target, content, old_label="/dev/null")
    return {
        "kind": "diff",
        "path": _relative(guard, target),
        "diff": diff,
        "lines_changed": sum(
            1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")
        ),
    }


def create_file(
    path: str,
    content: str = "",
    overwrite: bool = False,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Create a new file inside the workspace."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if target.exists() and not overwrite:
        raise ToolInputError(
            f"File already exists: {_relative(guard, target)}. "
            "Pass overwrite=true to replace it."
        )
    guard.ensure_not_secret(target, action="create")
    existed = target.exists()
    diff = unified_diff_for(guard, target, content, old_label="/dev/null")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="")
    return {
        "path": _relative(guard, target),
        "created": not existed,
        "overwritten": existed,
        "diff": diff,
        "bytes": len(content.encode("utf-8")),
    }


def delete_file(path: str, context: ExecutionContext | None = None) -> dict[str, Any]:
    """Delete a file inside the workspace (Tier 3 — always approved)."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"File not found: {path}")
    if target.is_dir():
        raise ToolInputError(f"{path} is a directory — use a file path")
    guard.ensure_not_secret(target, action="delete")
    relative = _relative(guard, target)
    size = target.stat().st_size
    target.unlink()
    return {"path": relative, "deleted": True, "bytes": size}


def move_file(
    source: str,
    destination: str,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Move or rename a file inside the workspace (Tier 3 — always approved)."""
    guard = guard_for(context)
    src = guard.resolve(source)
    dst = guard.resolve(destination)
    if not src.exists():
        raise ToolInputError(f"File not found: {source}")
    if src.is_dir():
        raise ToolInputError(f"{source} is a directory — use a file path")
    if dst.exists():
        raise ToolInputError(f"Destination already exists: {_relative(guard, dst)}")
    guard.ensure_not_secret(src, action="move")
    guard.ensure_not_secret(dst, action="move")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.replace(dst)
    return {
        "source": _relative(guard, src),
        "destination": _relative(guard, dst),
        "moved": True,
    }


def get_project_info(context: ExecutionContext | None = None) -> dict[str, Any]:
    """Return the scanned project metadata, git state and Python interpreter."""
    guard = guard_for(context)
    scan = scan_project(guard.root, guard=guard)
    summary = context.project_summary if context else {}
    git_state = summary.get("git_branch", scan.git_branch)

    interpreter = ""
    version = ""
    source = ""
    configured = (context.settings.get("python_interpreter") if context else "") or ""
    if configured:
        env = resolve_interpreter(guard.root, configured=configured)
    elif context is not None and context.resolved_python:
        env = resolve_interpreter(guard.root, configured=context.resolved_python)
    else:
        env = resolve_interpreter(guard.root)
    interpreter = env.interpreter
    version = env.version
    source = env.source

    return {
        "name": context.project_name if context else scan.name,
        "root": guard.root_str,
        "languages": scan.languages,
        "frameworks": scan.frameworks,
        "dependency_files": scan.dependency_files,
        "test_framework": scan.test_framework,
        "entry_points": scan.entry_points,
        "file_count": scan.file_count,
        "is_git_repo": scan.is_git_repo,
        "git_branch": git_state,
        "instructions_file": scan.instructions_file,
        "python": {
            "interpreter": interpreter,
            "version": version,
            "source": source,
        },
    }


__all__ = [
    "CreateFileArgs",
    "DeleteFileArgs",
    "EditBlock",
    "EditFileArgs",
    "ListDirectoryArgs",
    "MoveFileArgs",
    "ReadFileArgs",
    "SearchContentArgs",
    "SearchFilesArgs",
    "SecretFileError",
    "ToolInputError",
    "WorkspaceError",
    "create_file",
    "delete_file",
    "edit_file",
    "get_project_info",
    "inspect_packages",
    "list_directory",
    "move_file",
    "preview_create_file",
    "preview_edit_file",
    "read_file",
    "search_content",
    "search_files",
    "unified_diff_for",
]

_ = (os, Iterable)
