"""Phase 8 — Tree-sitter symbol intelligence tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.security.policy import TIER_READ, PermissionManager
from backend.security.workspace import SecretFileError, WorkspaceError
from backend.tools.code_intel import (
    find_references,
    find_symbol,
    list_outline,
    register_code_intel_tools,
)
from backend.tools.context import build_context
from backend.tools.filesystem import ToolInputError
from backend.tools.packs import PACK_CORE, pack_for_tool
from backend.tools.registry import ToolRegistry


@pytest.fixture
def sample_workspace(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text(
        """MAX_RETRIES = 3

class WorkerService:
    def process_item(self, item_id: str) -> bool:
        return validate_item(item_id)


def validate_item(item_id: str) -> bool:
    # validate_item comment should not count as a reference
    return bool(item_id)


def validate_item_extra() -> None:
    pass
""",
        encoding="utf-8",
    )
    (tmp_path / "ui.tsx").write_text(
        """export interface PanelProps {
  title: string;
}

export class PanelController {
  renderBody(): string {
    return "ok";
  }
}

export function formatTitle(title: string): string {
  return title.trim();
}
""",
        encoding="utf-8",
    )
    (tmp_path / "lib.rs").write_text(
        """pub struct Engine {
    pub steps: usize,
}

impl Engine {
    pub fn run(&self) -> usize {
        self.steps
    }
}
""",
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        '{"name": "demo-app", "scripts": {"build": "vite build"}}\n',
        encoding="utf-8",
    )
    # Secrets and ignored directories must never be parsed or leaked.
    (tmp_path / ".env").write_text("API_KEY=secret\ndef hidden_secret(): pass\n", encoding="utf-8")
    (tmp_path / "server.pem").write_text("PRIVATE KEY\ndef pem_secret(): pass\n", encoding="utf-8")
    (tmp_path / ".aiignore").write_text("ignored_dir/\n", encoding="utf-8")
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "ignored_dir" / "hidden_logic.py").write_text(
        "def ignored_fn():\n    return validate_item('x')\n", encoding="utf-8"
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.ts").write_text(
        "export function depFn() {}\n", encoding="utf-8"
    )
    return tmp_path


def test_list_outline_python_and_typescript(sample_workspace: Path) -> None:
    ctx = build_context(project_root=str(sample_workspace))

    py_outline = list_outline("app.py", context=ctx)
    assert py_outline["language"] == "python"
    names = [(s["name"], s["kind"], s["start_line"], s["end_line"]) for s in py_outline["symbols"]]
    assert ("MAX_RETRIES", "variable", 1, 1) in names
    assert ("WorkerService", "class", 3, 5) in names
    assert ("process_item", "method", 4, 5) in names
    assert ("validate_item", "function", 8, 10) in names

    ts_outline = list_outline("ui.tsx", context=ctx)
    ts_names = {s["name"]: s["kind"] for s in ts_outline["symbols"]}
    assert ts_names["PanelProps"] == "interface"
    assert ts_names["PanelController"] == "class"
    assert ts_names["renderBody"] == "method"
    assert ts_names["formatTitle"] == "function"

    rs_outline = list_outline("lib.rs", context=ctx)
    rs_names = {s["name"]: s["kind"] for s in rs_outline["symbols"]}
    assert rs_names["Engine"] in {"struct", "impl"}
    assert rs_names["run"] == "method"

    json_outline = list_outline("package.json", context=ctx)
    json_names = {s["name"]: s["kind"] for s in json_outline["symbols"]}
    assert json_names["name"] == "key"
    assert json_names["build"] == "key"


def test_list_outline_python_ast_fallback(
    sample_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = build_context(project_root=str(sample_workspace))
    monkeypatch.setattr(
        "backend.tools.code_intel._get_ts_parser",
        lambda _lang: (_ for _ in ()).throw(RuntimeError("grammar missing")),
    )
    outline = list_outline("app.py", context=ctx)
    assert outline["language"] == "python-ast"
    assert any(s["name"] == "WorkerService" and s["kind"] == "class" for s in outline["symbols"])
    assert any(s["name"] == "process_item" and s["kind"] == "method" for s in outline["symbols"])


def test_find_symbol_respects_kind_and_workspace_guard(sample_workspace: Path) -> None:
    ctx = build_context(project_root=str(sample_workspace))

    hits = find_symbol("process_item", kind="method", context=ctx)
    assert hits["count"] == 1
    assert hits["matches"][0]["file"] == "app.py"
    assert hits["matches"][0]["start_line"] == 4

    # Ignored / secret symbols must never appear.
    assert find_symbol("ignored_fn", context=ctx)["count"] == 0
    assert find_symbol("pem_secret", context=ctx)["count"] == 0
    assert find_symbol("depFn", context=ctx)["count"] == 0


def test_find_references_word_boundary_and_excludes_comments(sample_workspace: Path) -> None:
    ctx = build_context(project_root=str(sample_workspace))
    refs = find_references("validate_item", context=ctx)

    lines = {(m["file"], m["line"]) for m in refs["matches"]}
    # Call site on line 5 and def on line 8 match; comment line 9 and validate_item_extra do not.
    assert ("app.py", 5) in lines
    assert ("app.py", 8) in lines
    assert ("app.py", 9) not in lines
    assert ("app.py", 13) not in lines
    assert all("ignored_dir" not in f for f, _ in lines)


def test_workspace_guard_blocks_secrets_ignored_and_traversal(sample_workspace: Path) -> None:
    ctx = build_context(project_root=str(sample_workspace))

    with pytest.raises(SecretFileError):
        list_outline(".env", context=ctx)
    with pytest.raises(SecretFileError):
        list_outline("server.pem", context=ctx)
    with pytest.raises(ToolInputError):
        list_outline("node_modules/dep.ts", context=ctx)
    with pytest.raises(ToolInputError):
        list_outline("ignored_dir/hidden_logic.py", context=ctx)
    with pytest.raises(WorkspaceError):
        list_outline("../outside.py", context=ctx)


def test_code_intel_tools_are_core_tier_read() -> None:
    registry = ToolRegistry()
    register_code_intel_tools(registry)
    policy = PermissionManager().resolve()
    for name in ("code.list_outline", "code.find_symbol", "code.find_references"):
        assert pack_for_tool(name) == PACK_CORE
        assert registry.require(name).pack == PACK_CORE
        assert policy.tier_of(name) == TIER_READ
