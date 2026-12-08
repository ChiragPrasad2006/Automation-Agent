"""Phase 3 — the local benchmark harness (mock mode)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import benchmark_models as bench  # noqa: E402


@pytest.fixture
def tasks():
    return bench.load_tasks()


def test_the_task_file_defines_ten_tasks(tasks) -> None:
    assert len(tasks) == 10
    ids = [task.id for task in tasks]
    assert len(set(ids)) == 10
    for task in tasks:
        assert task.prompt
        assert task.verify
        assert task.fixture_path.is_dir()


def test_every_task_has_a_deterministic_verification(tasks) -> None:
    known = {
        "tool_called",
        "file_exists",
        "file_contains",
        "pytest_passes",
        "answer_contains",
        "pack_enabled",
        "skill_loaded",
    }
    for task in tasks:
        for check in task.verify:
            assert check["type"] in known


def test_the_fixture_is_copied_fresh_for_every_task(tasks, tmp_path: Path) -> None:
    task = next(item for item in tasks if item.id == "single_block_search_replace")

    first = bench.prepare_fixture(task, tmp_path / "a")
    second = bench.prepare_fixture(task, tmp_path / "b")

    assert first != second
    assert (first / "calc.py").exists()
    assert (second / "calc.py").exists()

    # A change in the first copy never leaks into the second one.
    (first / "calc.py").write_text("mutated", encoding="utf-8")
    assert "mutated" not in (second / "calc.py").read_text(encoding="utf-8")


def test_preparing_a_fixture_twice_resets_it(tasks, tmp_path: Path) -> None:
    task = next(item for item in tasks if item.id == "single_block_search_replace")
    workdir = tmp_path / "work"

    bench.prepare_fixture(task, workdir)
    (workdir / "calc.py").write_text("mutated", encoding="utf-8")
    bench.prepare_fixture(task, workdir)

    assert "mutated" not in (workdir / "calc.py").read_text(encoding="utf-8")


def test_the_padding_of_the_long_context_task_hides_the_needle(
    tasks, tmp_path: Path
) -> None:
    task = next(item for item in tasks if item.id == "long_context_needle")
    workdir = bench.prepare_fixture(task, tmp_path / "needle")

    content = (workdir / "padding.txt").read_text(encoding="utf-8")
    assert "NEEDLE 7f3a91c4e2b8 ORCHID-VECTOR-4417" in content
    assert content.count("FILLER") >= 1000


def test_the_grading_is_deterministic(tasks, tmp_path: Path) -> None:
    task = next(item for item in tasks if item.id == "multi_file_symbol_lookup")
    workdir = bench.prepare_fixture(task, tmp_path / "grade")

    passed, checks = bench.grade_task(
        task,
        workdir,
        tool_names=["filesystem.search_content"],
        answer="calculate_total lives in pkg/cart.py",
        enabled_packs=["core"],
        loaded_skills=[],
    )
    assert passed is True
    assert all(check["ok"] for check in checks)

    failed, _ = bench.grade_task(
        task,
        workdir,
        tool_names=[],
        answer="",
        enabled_packs=[],
        loaded_skills=[],
    )
    assert failed is False


def test_the_mock_run_produces_a_json_and_a_markdown_report(
    tasks, tmp_path: Path
) -> None:
    output_dir = tmp_path / "bench"
    task = next(item for item in tasks if item.id == "single_block_search_replace")

    exit_code = bench.main(
        [
            "--mock",
            "--output-dir",
            str(output_dir),
            "--profiles",
            "qwen35_9b_q8_64k",
            "--task",
            task.id,
        ]
    )
    assert exit_code == 0

    json_path = output_dir / "report.json"
    md_path = output_dir / "report.md"
    assert json_path.exists()
    assert md_path.exists()

    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["mode"] == "mock"
    assert report["task_count"] == 1
    assert report["summary"][0]["profile_id"] == "qwen35_9b_q8_64k"
    assert report["summary"][0]["tasks_passed"] == 1
    assert report["results"][0]["passed"] is True
    assert report["results"][0]["invalid_tool_calls"] == 0
    assert report["results"][0]["estimated_prompt_tokens"] > 0

    markdown = md_path.read_text(encoding="utf-8")
    assert "# Model benchmark report" in markdown
    assert "qwen35_9b_q8_64k" in markdown
    assert task.id in markdown


def test_the_full_mock_suite_passes_every_task(tasks, tmp_path: Path) -> None:
    output_dir = tmp_path / "full"
    exit_code = bench.main(
        ["--mock", "--output-dir", str(output_dir), "--profiles", "qwen35_9b_q8_64k"]
    )
    assert exit_code == 0

    report = json.loads((output_dir / "report.json").read_text(encoding="utf-8"))
    assert report["task_count"] == 10
    summary = report["summary"][0]
    assert summary["tasks_total"] == 10
    assert summary["tasks_passed"] == 10, summary["failed_tasks"]
    assert summary["invalid_tool_calls"] == 0


def test_two_profiles_are_compared_side_by_side(tasks, tmp_path: Path) -> None:
    output_dir = tmp_path / "compare"
    exit_code = bench.main(
        [
            "--mock",
            "--output-dir",
            str(output_dir),
            "--profiles",
            "qwen35_9b_q8_64k,qwen35_9b_hybrid_86k",
            "--task",
            "multi_file_symbol_lookup",
        ]
    )
    assert exit_code == 0

    report = json.loads((output_dir / "report.json").read_text(encoding="utf-8"))
    assert [row["profile_id"] for row in report["summary"]] == [
        "qwen35_9b_q8_64k",
        "qwen35_9b_hybrid_86k",
    ]
    markdown = (output_dir / "report.md").read_text(encoding="utf-8")
    assert "qwen35_9b_hybrid_86k" in markdown


def test_the_cli_rejects_an_empty_task_selection(tmp_path: Path) -> None:
    exit_code = bench.main(
        ["--mock", "--output-dir", str(tmp_path / "empty"), "--task", "nope"]
    )
    assert exit_code == 2
