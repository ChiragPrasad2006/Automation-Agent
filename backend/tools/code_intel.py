"""Tree-sitter symbol intelligence tools (Phase 8).

Registered under ``PACK_CORE`` (Tier 0 — Auto) so the agent can inspect file
outlines, locate symbol definitions, and find word-boundary references without
reading entire files.  Every path is strictly validated through
:class:`~backend.security.workspace.WorkspaceGuard`.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.security.workspace import WorkspaceGuard
from backend.tools.context import ExecutionContext
from backend.tools.filesystem import ToolInputError, _is_binary, _read_text_file, guard_for
from backend.tools.packs import PACK_CORE
from backend.tools.registry import TIER_AUTO, ToolRegistry

CODE_INTEL_TOOL_NAMES: tuple[str, ...] = (
    "code.list_outline",
    "code.find_symbol",
    "code.find_references",
)

MAX_SYMBOL_HITS = 30
MAX_REFERENCE_HITS = 50
MAX_OUTLINE_SYMBOLS = 200

LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".rs": "rust",
    ".json": "json",
}

_COMMENT_LINE_PREFIXES = ("#", "//", "/*", "*", "*/", "--")


class ListOutlineArgs(BaseModel):
    path: str = Field(min_length=1, description="Workspace-relative file path to outline")


class FindSymbolArgs(BaseModel):
    name: str = Field(min_length=1, description="Symbol name (exact or substring)")
    path: str = Field(default=".", description="File or directory relative to project root")
    kind: str | None = Field(
        default=None,
        description="Optional symbol kind filter (class, function, method, struct, interface, etc.)",
    )


class FindReferencesArgs(BaseModel):
    symbol: str = Field(min_length=1, description="Exact symbol identifier to search for")
    path: str = Field(default=".", description="File or directory relative to project root")


# ------------------------------------------------------------------ parser helpers
def language_for_path(path: Path) -> str | None:
    return LANGUAGE_BY_SUFFIX.get(path.suffix.lower())


def _get_ts_parser(language: str) -> Any:
    import tree_sitter_language_pack as tslp

    return tslp.get_parser(language)


def _node_text(node: Any, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _signature_from_node(node: Any, source_lines: list[str]) -> str:
    start_row = int(node.start_point[0])
    if start_row < 0 or start_row >= len(source_lines):
        return ""
    line = source_lines[start_row].strip()
    if len(line) > 200:
        return line[:197] + "..."
    return line


def _make_symbol(
    name: str,
    kind: str,
    start_line: int,
    end_line: int,
    signature: str,
    *,
    parent: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "start_line": int(start_line),
        "end_line": int(end_line),
        "signature": signature,
    }
    if parent:
        item["parent"] = parent
    return item


# --------------------------------------------------------------- Python AST fallback
def _outline_python_ast(source: str) -> list[dict[str, Any]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    symbols: list[dict[str, Any]] = []

    def _visit_body(body: list[ast.stmt], parent: str | None = None) -> None:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                end = getattr(stmt, "end_lineno", stmt.lineno) or stmt.lineno
                sig = lines[stmt.lineno - 1].strip()[:200] if stmt.lineno <= len(lines) else f"class {stmt.name}"
                symbols.append(
                    _make_symbol(stmt.name, "class", stmt.lineno, end, sig, parent=parent)
                )
                _visit_body(stmt.body, parent=stmt.name)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end = getattr(stmt, "end_lineno", stmt.lineno) or stmt.lineno
                sig = lines[stmt.lineno - 1].strip()[:200] if stmt.lineno <= len(lines) else f"def {stmt.name}"
                kind = "method" if parent else "function"
                symbols.append(
                    _make_symbol(stmt.name, kind, stmt.lineno, end, sig, parent=parent)
                )
            elif parent is None and isinstance(stmt, ast.Assign):
                end = getattr(stmt, "end_lineno", stmt.lineno) or stmt.lineno
                sig = lines[stmt.lineno - 1].strip()[:200] if stmt.lineno <= len(lines) else ""
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        symbols.append(
                            _make_symbol(target.id, "variable", stmt.lineno, end, sig)
                        )
            elif parent is None and isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                end = getattr(stmt, "end_lineno", stmt.lineno) or stmt.lineno
                sig = lines[stmt.lineno - 1].strip()[:200] if stmt.lineno <= len(lines) else ""
                symbols.append(
                    _make_symbol(stmt.target.id, "variable", stmt.lineno, end, sig)
                )

    _visit_body(tree.body)
    return symbols[:MAX_OUTLINE_SYMBOLS]


# --------------------------------------------------------------- Tree-sitter walkers
def _outline_python_ts(root: Any, source_bytes: bytes, lines: list[str]) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []

    def _walk(node: Any, parent: str | None = None) -> None:
        for child in node.children:
            ntype = child.type
            if ntype == "decorated_definition":
                _walk(child, parent=parent)
                continue
            if ntype == "class_definition":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source_bytes)
                    symbols.append(
                        _make_symbol(
                            name,
                            "class",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
                    body = child.child_by_field_name("body")
                    if body is not None:
                        _walk(body, parent=name)
            elif ntype == "function_definition":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source_bytes)
                    symbols.append(
                        _make_symbol(
                            name,
                            "method" if parent else "function",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif parent is None and ntype in {"assignment", "expression_statement"}:
                assign_nodes = (
                    [child]
                    if ntype == "assignment"
                    else [sub for sub in child.children if sub.type == "assignment"]
                )
                for sub in assign_nodes:
                    left = sub.child_by_field_name("left")
                    if left is not None and left.type == "identifier":
                        symbols.append(
                            _make_symbol(
                                _node_text(left, source_bytes),
                                "variable",
                                sub.start_point[0] + 1,
                                sub.end_point[0] + 1,
                                _signature_from_node(sub, lines),
                            )
                        )

    _walk(root)
    return symbols[:MAX_OUTLINE_SYMBOLS]


def _outline_js_ts(root: Any, source_bytes: bytes, lines: list[str]) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []

    def _walk(node: Any, parent: str | None = None) -> None:
        for child in node.children:
            ntype = child.type
            if ntype == "export_statement":
                _walk(child, parent=parent)
                continue
            if ntype == "class_declaration":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source_bytes)
                    symbols.append(
                        _make_symbol(
                            name,
                            "class",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
                    body = child.child_by_field_name("body")
                    if body is not None:
                        _walk(body, parent=name)
            elif ntype in {"function_declaration", "generator_function_declaration"}:
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            "function",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif ntype == "method_definition":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            "method",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif ntype == "interface_declaration":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            "interface",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif ntype == "type_alias_declaration":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            "type",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif ntype == "enum_declaration":
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            "enum",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif parent is None and ntype in {"lexical_declaration", "variable_declaration"}:
                for decl in child.children:
                    if decl.type != "variable_declarator":
                        continue
                    name_node = decl.child_by_field_name("name")
                    val_node = decl.child_by_field_name("value")
                    if name_node is None or name_node.type != "identifier":
                        continue
                    kind = (
                        "function"
                        if val_node is not None
                        and val_node.type in {"arrow_function", "function_expression", "function"}
                        else "variable"
                    )
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            kind,
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                        )
                    )

    _walk(root)
    return symbols[:MAX_OUTLINE_SYMBOLS]


def _outline_rust(root: Any, source_bytes: bytes, lines: list[str]) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    kind_map = {
        "struct_item": "struct",
        "enum_item": "enum",
        "trait_item": "trait",
        "type_item": "type",
        "const_item": "const",
        "static_item": "static",
        "mod_item": "module",
    }

    def _walk(node: Any, parent: str | None = None) -> None:
        for child in node.children:
            ntype = child.type
            if ntype in {"function_item", "function_signature_item"}:
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    symbols.append(
                        _make_symbol(
                            _node_text(name_node, source_bytes),
                            "method" if parent else "function",
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
            elif ntype == "impl_item":
                type_node = child.child_by_field_name("type")
                impl_name = (
                    _node_text(type_node, source_bytes)
                    if type_node is not None
                    else "impl"
                )
                symbols.append(
                    _make_symbol(
                        impl_name,
                        "impl",
                        child.start_point[0] + 1,
                        child.end_point[0] + 1,
                        _signature_from_node(child, lines),
                    )
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    _walk(body, parent=impl_name)
            elif ntype in kind_map:
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source_bytes)
                    symbols.append(
                        _make_symbol(
                            name,
                            kind_map[ntype],
                            child.start_point[0] + 1,
                            child.end_point[0] + 1,
                            _signature_from_node(child, lines),
                            parent=parent,
                        )
                    )
                    if ntype in {"trait_item", "mod_item"}:
                        body = child.child_by_field_name("body")
                        if body is not None:
                            _walk(body, parent=name)

    _walk(root)
    return symbols[:MAX_OUTLINE_SYMBOLS]


def _outline_json(root: Any, source_bytes: bytes, lines: list[str]) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []

    def _walk_object(obj_node: Any, parent: str | None = None, depth: int = 0) -> None:
        if depth > 1:
            return
        for child in obj_node.children:
            if child.type != "pair":
                continue
            key_node = child.child_by_field_name("key")
            val_node = child.child_by_field_name("value")
            if key_node is None:
                continue
            raw_key = _node_text(key_node, source_bytes)
            try:
                key_name = str(json.loads(raw_key))
            except ValueError:
                key_name = raw_key.strip('"\'')
            symbols.append(
                _make_symbol(
                    key_name,
                    "key",
                    child.start_point[0] + 1,
                    child.end_point[0] + 1,
                    _signature_from_node(child, lines),
                    parent=parent,
                )
            )
            if val_node is not None and val_node.type == "object":
                _walk_object(val_node, parent=key_name, depth=depth + 1)

    for child in root.children:
        if child.type == "object":
            _walk_object(child)
            break
    return symbols[:MAX_OUTLINE_SYMBOLS]


def extract_outline(path: Path, source_text: str) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(language, symbols)`` for a supported file."""
    language = language_for_path(path)
    if language is None:
        raise ToolInputError(
            f"Unsupported file type {path.suffix!r} for outline; supported: "
            + ", ".join(sorted(LANGUAGE_BY_SUFFIX))
        )
    source_bytes = source_text.encode("utf-8", errors="replace")
    lines = source_text.splitlines()
    try:
        parser = _get_ts_parser(language)
        tree = parser.parse(source_bytes)
        root = tree.root_node
        if language == "python":
            return language, _outline_python_ts(root, source_bytes, lines)
        if language in {"typescript", "tsx", "javascript"}:
            return language, _outline_js_ts(root, source_bytes, lines)
        if language == "rust":
            return language, _outline_rust(root, source_bytes, lines)
        if language == "json":
            return language, _outline_json(root, source_bytes, lines)
    except Exception:  # noqa: BLE001 - graceful Python AST fallback
        if language == "python":
            return "python-ast", _outline_python_ast(source_text)
        raise
    return language, []


# --------------------------------------------------------------- guard helpers
def _validate_target_file(guard: WorkspaceGuard, path: str) -> Path:
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"File not found: {path}")
    if target.is_dir():
        raise ToolInputError(f"{path} is a directory, not a file")
    guard.ensure_not_secret(target, action="inspect")
    if guard.is_ignored(target):
        raise ToolInputError(f"Refusing to inspect ignored path: {path}")
    if _is_binary(target):
        raise ToolInputError(f"Refusing to inspect binary file: {path}")
    return target


def _find_rg_binary() -> str | None:
    found = shutil.which("rg")
    if found:
        return found
    winget_rg = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "rg.exe"
    if winget_rg.is_file():
        return str(winget_rg)
    return None


def _is_comment_only_match(line_text: str, word_re: re.Pattern[str]) -> bool:
    stripped = line_text.lstrip()
    if stripped.startswith(_COMMENT_LINE_PREFIXES):
        return True
    # Strip trailing inline `# ...` or `// ...` comments when not inside quotes (heuristic).
    code_part = line_text
    for marker in ("//", "#"):
        idx = code_part.find(marker)
        if idx != -1:
            prefix = code_part[:idx]
            if prefix.count('"') % 2 == 0 and prefix.count("'") % 2 == 0:
                code_part = prefix
    return not bool(word_re.search(code_part))


# ---------------------------------------------------------------------- tools
def list_outline(
    path: str,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Return classes, functions, methods and top-level symbols with line ranges."""
    guard = guard_for(context)
    target = _validate_target_file(guard, path)
    source = _read_text_file(target)
    language, symbols = extract_outline(target, source)
    return {
        "path": guard.relative(target),
        "language": language,
        "symbols": symbols,
        "count": len(symbols),
    }


def find_symbol(
    name: str,
    path: str = ".",
    kind: str | None = None,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Search workspace files for matching symbol definitions (max 30 hits)."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"Path not found: {path}")
    if target.is_file():
        guard.ensure_not_secret(target, action="inspect")
        if guard.is_ignored(target):
            raise ToolInputError(f"Refusing to inspect ignored path: {path}")
        candidates = [target]
    else:
        candidates = list(guard.iter_files(start=target))

    query = name.strip().lower()
    kind_filter = kind.strip().lower() if kind else None
    exact_hits: list[dict[str, Any]] = []
    partial_hits: list[dict[str, Any]] = []

    for candidate in candidates:
        if language_for_path(candidate) is None:
            continue
        if guard.is_secret(candidate) or guard.is_ignored(candidate) or _is_binary(candidate):
            continue
        try:
            source = _read_text_file(candidate)
            _lang, symbols = extract_outline(candidate, source)
        except Exception:  # noqa: BLE001 - skip unparsable files cleanly
            continue
        rel = guard.relative(candidate)
        for sym in symbols:
            if kind_filter and sym["kind"].lower() != kind_filter:
                continue
            sym_name = sym["name"].lower()
            if query not in sym_name:
                continue
            hit = {
                "file": rel,
                "name": sym["name"],
                "kind": sym["kind"],
                "start_line": sym["start_line"],
                "end_line": sym["end_line"],
                "signature": sym["signature"],
            }
            if "parent" in sym:
                hit["parent"] = sym["parent"]
            if sym_name == query:
                exact_hits.append(hit)
            else:
                partial_hits.append(hit)
            if len(exact_hits) >= MAX_SYMBOL_HITS:
                break
        if len(exact_hits) >= MAX_SYMBOL_HITS:
            break

    combined = (exact_hits + partial_hits)[:MAX_SYMBOL_HITS]
    truncated = (len(exact_hits) + len(partial_hits)) > MAX_SYMBOL_HITS
    return {
        "query": name,
        "kind": kind_filter,
        "matches": combined,
        "count": len(combined),
        "truncated": truncated,
    }


def find_references(
    symbol: str,
    path: str = ".",
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Find word-boundary references to ``symbol``, excluding comments and ignored dirs."""
    guard = guard_for(context)
    target = guard.resolve(path)
    if not target.exists():
        raise ToolInputError(f"Path not found: {path}")
    if target.is_file():
        guard.ensure_not_secret(target, action="search")
        if guard.is_ignored(target):
            raise ToolInputError(f"Refusing to search ignored path: {path}")

    clean_symbol = symbol.strip()
    pattern = rf"\b{re.escape(clean_symbol)}\b"
    word_re = re.compile(pattern)

    engine = "python"
    matches: list[dict[str, Any]] = []
    truncated = False

    rg_bin = _find_rg_binary()
    if rg_bin is not None:
        engine = "ripgrep"
        args = [rg_bin, "--json", "--line-number", "--no-messages", "--regexp", pattern]
        aiignore = guard.root / ".aiignore"
        if aiignore.exists():
            args.extend(["--ignore-file", str(aiignore)])
        args.append(str(target))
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
                line_number = int(data.get("line_number") or 0)
                snippet = ((data.get("lines") or {}).get("text") or "").rstrip("\r\n")
                if not file_path:
                    continue
                candidate = Path(file_path)
                if guard.is_secret(candidate) or guard.is_ignored(candidate):
                    continue
                if _is_comment_only_match(snippet, word_re):
                    continue
                matches.append(
                    {
                        "file": guard.relative(candidate),
                        "line": line_number,
                        "snippet": snippet.strip()[:400],
                    }
                )
                if len(matches) >= MAX_REFERENCE_HITS:
                    truncated = True
                    break
        except (OSError, subprocess.SubprocessError):
            engine = "python"
            matches = []
            truncated = False

    if engine == "python":
        candidates = [target] if target.is_file() else guard.iter_files(start=target)
        for candidate in candidates:
            if guard.is_secret(candidate) or guard.is_ignored(candidate) or _is_binary(candidate):
                continue
            try:
                content = _read_text_file(candidate)
            except OSError:
                continue
            for number, line_text in enumerate(content.splitlines(), start=1):
                if not word_re.search(line_text):
                    continue
                if _is_comment_only_match(line_text, word_re):
                    continue
                matches.append(
                    {
                        "file": guard.relative(candidate),
                        "line": number,
                        "snippet": line_text.strip()[:400],
                    }
                )
                if len(matches) >= MAX_REFERENCE_HITS:
                    truncated = True
                    break
            if truncated:
                break

    return {
        "symbol": clean_symbol,
        "engine": engine,
        "matches": matches,
        "count": len(matches),
        "truncated": truncated,
    }


def register_code_intel_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register ``code.list_outline``, ``code.find_symbol``, and ``code.find_references``."""
    registry.register(
        name="code.list_outline",
        description=(
            "Parse a source file with Tree-sitter (Python, TS, TSX, JS, Rust, JSON) "
            "and list classes, functions, methods and top-level symbols with exact "
            "1-indexed (start_line, end_line) ranges."
        ),
        args_model=ListOutlineArgs,
        handler=list_outline,
        tier=TIER_AUTO,
        tags=["code", "read", "treesitter"],
        pack=PACK_CORE,
    )
    registry.register(
        name="code.find_symbol",
        description=(
            "Search workspace files for matching class/function/method symbol "
            "definitions and return file paths, line ranges and signatures (max 30 hits)."
        ),
        args_model=FindSymbolArgs,
        handler=find_symbol,
        tier=TIER_AUTO,
        tags=["code", "read", "treesitter"],
        pack=PACK_CORE,
    )
    registry.register(
        name="code.find_references",
        description=(
            "Find word-boundary references to a symbol across the workspace using "
            "ripgrep (or Python fallback), excluding comments and ignored/secret paths."
        ),
        args_model=FindReferencesArgs,
        handler=find_references,
        tier=TIER_AUTO,
        tags=["code", "read", "search"],
        pack=PACK_CORE,
    )
    return registry


__all__ = [
    "CODE_INTEL_TOOL_NAMES",
    "FindReferencesArgs",
    "FindSymbolArgs",
    "ListOutlineArgs",
    "extract_outline",
    "find_references",
    "find_symbol",
    "language_for_path",
    "list_outline",
    "register_code_intel_tools",
]
