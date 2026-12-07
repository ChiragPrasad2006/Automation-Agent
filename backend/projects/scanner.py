"""Static analysis of a project folder.

The scanner produces a deterministic, JSON-serialisable summary that is
pinned into the system prompt for a project-bound session.  Because it is
pinned, it must never contain volatile data (timestamps, counters) — only
facts about the project itself.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from backend.security.workspace import SKIP_DIRECTORIES, WorkspaceGuard, build_guard

# Extension -> language name.
LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "Python",
    ".pyi": "Python",
    ".ipynb": "Jupyter",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".rs": "Rust",
    ".go": "Go",
    ".java": "Java",
    ".kt": "Kotlin",
    ".swift": "Swift",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".hpp": "C++",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".sh": "Shell",
    ".ps1": "PowerShell",
    ".sql": "SQL",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".md": "Markdown",
}

DEPENDENCY_FILES: dict[str, str] = {
    "pyproject.toml": "python",
    "requirements.txt": "python",
    "requirements-dev.txt": "python",
    "setup.py": "python",
    "setup.cfg": "python",
    "Pipfile": "python",
    "uv.lock": "python",
    "poetry.lock": "python",
    "environment.yml": "python",
    "package.json": "node",
    "package-lock.json": "node",
    "pnpm-lock.yaml": "node",
    "yarn.lock": "node",
    "Cargo.toml": "rust",
    "go.mod": "go",
    "pom.xml": "java",
    "build.gradle": "java",
    "Gemfile": "ruby",
    "composer.json": "php",
}

PYTHON_FRAMEWORKS: dict[str, str] = {
    "fastapi": "FastAPI",
    "flask": "Flask",
    "django": "Django",
    "starlette": "Starlette",
    "uvicorn": "Uvicorn",
    "torch": "PyTorch",
    "pytorch": "PyTorch",
    "tensorflow": "TensorFlow",
    "transformers": "Transformers",
    "numpy": "NumPy",
    "pandas": "pandas",
    "sqlalchemy": "SQLAlchemy",
    "pydantic": "Pydantic",
    "httpx": "HTTPX",
    "requests": "Requests",
    "pytest": "pytest",
    "streamlit": "Streamlit",
    "gradio": "Gradio",
    "langchain": "LangChain",
    "llama-cpp-python": "llama-cpp-python",
    "openai": "OpenAI SDK",
}

NODE_FRAMEWORKS: dict[str, str] = {
    "react": "React",
    "react-dom": "React",
    "next": "Next.js",
    "vue": "Vue",
    "svelte": "Svelte",
    "angular": "Angular",
    "vite": "Vite",
    "express": "Express",
    "nestjs": "NestJS",
    "@nestjs/core": "NestJS",
    "electron": "Electron",
    "typescript": "TypeScript",
    "vitest": "Vitest",
    "jest": "Jest",
    "playwright": "Playwright",
}

ENTRY_POINT_CANDIDATES: tuple[str, ...] = (
    "main.py",
    "app.py",
    "__main__.py",
    "cli.py",
    "manage.py",
    "run.py",
    "server.py",
    "wsgi.py",
    "asgi.py",
    "src/main.py",
    "src/main.ts",
    "src/index.ts",
    "index.js",
    "index.ts",
    "src/main.rs",
    "src/main.go",
)

AGENT_INSTRUCTION_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
    "CONVENTIONS.md",
)


@dataclass
class ProjectScan:
    """A deterministic snapshot of a project folder."""

    name: str
    root: str
    languages: list[str] = field(default_factory=list)
    language_counts: dict[str, int] = field(default_factory=dict)
    frameworks: list[str] = field(default_factory=list)
    dependency_files: list[str] = field(default_factory=list)
    dependency_managers: list[str] = field(default_factory=list)
    test_framework: str = ""
    entry_points: list[str] = field(default_factory=list)
    file_count: int = 0
    total_bytes: int = 0
    is_git_repo: bool = False
    git_branch: str = ""
    git_dirty: bool = False
    git_status_summary: str = ""
    instructions_file: str = ""
    instructions_excerpt: str = ""
    has_virtualenv: bool = False
    virtualenv_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ProjectScan":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in (payload or {}).items() if k in known})

    def summary_for_prompt(self, *, max_excerpt: int = 1200) -> dict[str, Any]:
        """The static block pinned into the system prompt for a session."""
        summary: dict[str, Any] = {
            "name": self.name,
            "root": self.root,
            "languages": self.languages,
            "frameworks": self.frameworks,
            "test_framework": self.test_framework,
            "entry_points": self.entry_points,
            "is_git_repo": self.is_git_repo,
            "git_branch": self.git_branch,
            "instructions_file": self.instructions_file,
        }
        if self.instructions_excerpt:
            summary["instructions_excerpt"] = self.instructions_excerpt[:max_excerpt]
        return summary


def _read_text(path: Path, limit: int = 200_000) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except OSError:
        return ""


def _parse_requirements(text: str) -> set[str]:
    names: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        name = line.split("#", 1)[0].strip()
        for separator in ("==", ">=", "<=", "~=", "!=", ">", "<", "[", ";"):
            name = name.split(separator, 1)[0]
        name = name.strip().lower()
        if name:
            names.add(name)
    return names


def _parse_pyproject(text: str) -> set[str]:
    names: set[str] = set()
    try:
        import tomllib

        data = tomllib.loads(text)
    except Exception:  # noqa: BLE001 - malformed pyproject must not break the scan
        return names

    project = data.get("project") or {}
    for requirement in project.get("dependencies") or []:
        if isinstance(requirement, str):
            name = requirement.split("#", 1)[0].strip()
            for separator in ("==", ">=", "<=", "~=", "!=", ">", "<", "[", ";"):
                name = name.split(separator, 1)[0]
            name = name.strip().lower()
            if name:
                names.add(name)
    for extra in (project.get("optional-dependencies") or {}).values():
        for requirement in extra or []:
            if isinstance(requirement, str):
                name = requirement.split("#", 1)[0].strip()
                for separator in ("==", ">=", "<=", "~=", "!=", ">", "<", "[", ";"):
                    name = name.split(separator, 1)[0]
                name = name.strip().lower()
                if name:
                    names.add(name)
    poetry = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
    for name in poetry:
        names.add(str(name).strip().lower())
    return names


def _parse_package_json(text: str) -> tuple[set[str], set[str]]:
    dependencies: set[str] = set()
    dev_dependencies: set[str] = set()
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return dependencies, dev_dependencies
    for key, target in (("dependencies", dependencies), ("devDependencies", dev_dependencies)):
        for name in (data.get(key) or {}):
            target.add(str(name).strip().lower())
    return dependencies, dev_dependencies


def _detect_git(root: Path) -> tuple[bool, str, bool, str]:
    """Read the git branch and dirty state without shelling out."""
    git_dir = root / ".git"
    if not git_dir.exists():
        return False, "", False, ""
    branch = ""
    head_file = git_dir / "HEAD"
    if head_file.exists():
        head = _read_text(head_file, 200).strip()
        if head.startswith("ref:"):
            branch = head.split("refs/heads/", 1)[-1].strip()
        else:
            branch = head[:12]
    dirty = False
    summary = ""
    index_file = git_dir / "index"
    if index_file.exists():
        dirty = True  # refined below by comparing the work tree
    try:
        import subprocess

        completed = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if completed.returncode == 0:
            lines = [line for line in completed.stdout.splitlines() if line.strip()]
            dirty = bool(lines)
            summary = f"{len(lines)} changed file(s)"
            if not branch:
                branch_out = subprocess.run(  # noqa: S603
                    ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                    check=False,
                )
                if branch_out.returncode == 0:
                    branch = branch_out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return True, branch, dirty, summary


def _detect_test_framework(
    root: Path,
    python_packages: set[str],
    node_packages: set[str],
) -> str:
    if (root / "pytest.ini").exists() or (root / "conftest.py").exists():
        return "pytest"
    if (root / "pyproject.toml").exists():
        text = _read_text(root / "pyproject.toml")
        if "[tool.pytest" in text:
            return "pytest"
        if "unittest" in text:
            return "unittest"
    if "pytest" in python_packages:
        return "pytest"
    if (root / "tests").is_dir() or (root / "test").is_dir():
        return "unittest"
    if "vitest" in node_packages:
        return "vitest"
    if "jest" in node_packages:
        return "jest"
    return ""


def scan_project(
    root: Path | str,
    *,
    guard: WorkspaceGuard | None = None,
    max_files: int = 20_000,
) -> ProjectScan:
    """Scan a project folder and return its deterministic summary."""
    root_path = Path(root).expanduser().resolve()
    workspace = guard or build_guard(root_path)
    root_path = workspace.root

    language_counts: dict[str, int] = {}
    dependency_files: list[str] = []
    dependency_managers: list[str] = []
    frameworks: set[str] = set()
    python_packages: set[str] = set()
    node_packages: set[str] = set()
    dev_node_packages: set[str] = set()
    entry_points: list[str] = []
    file_count = 0
    total_bytes = 0

    for path in workspace.iter_files(max_depth=8):
        file_count += 1
        if file_count > max_files:
            break
        try:
            total_bytes += path.stat().st_size
        except OSError:
            pass

        suffix = path.suffix.lower()
        language = LANGUAGE_BY_SUFFIX.get(suffix)
        if language:
            language_counts[language] = language_counts.get(language, 0) + 1

        name = path.name
        if name in DEPENDENCY_FILES and path.parent == root_path:
            dependency_files.append(name)
            manager = DEPENDENCY_FILES[name]
            if manager not in dependency_managers:
                dependency_managers.append(manager)

        relative = workspace.relative(path)
        if relative in ENTRY_POINT_CANDIDATES:
            entry_points.append(relative)

    for name in dependency_files:
        path = root_path / name
        text = _read_text(path)
        if name == "requirements.txt" or name.startswith("requirements"):
            python_packages |= _parse_requirements(text)
        elif name == "pyproject.toml":
            python_packages |= _parse_pyproject(text)
        elif name == "package.json":
            deps, dev_deps = _parse_package_json(text)
            node_packages |= deps
            dev_node_packages |= dev_deps

    all_node_packages = node_packages | dev_node_packages
    for package in python_packages:
        framework = PYTHON_FRAMEWORKS.get(package)
        if framework:
            frameworks.add(framework)
    for package in all_node_packages:
        framework = NODE_FRAMEWORKS.get(package)
        if framework:
            frameworks.add(framework)

    test_framework = _detect_test_framework(root_path, python_packages, all_node_packages)

    is_git, branch, dirty, summary = _detect_git(root_path)

    instructions_file = ""
    instructions_excerpt = ""
    for candidate in AGENT_INSTRUCTION_FILES:
        candidate_path = root_path / candidate
        if candidate_path.exists() and candidate_path.is_file():
            instructions_file = candidate
            instructions_excerpt = _read_text(candidate_path, 4000).strip()
            break

    virtualenv_path = ""
    has_virtualenv = False
    for candidate in (".venv", "venv"):
        candidate_path = root_path / candidate
        if (candidate_path / "Scripts" / "python.exe").exists():
            virtualenv_path = str(candidate_path)
            has_virtualenv = True
            break

    languages = [
        language
        for language, _count in sorted(
            language_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]

    return ProjectScan(
        name=root_path.name,
        root=str(root_path),
        languages=languages,
        language_counts=dict(sorted(language_counts.items())),
        frameworks=sorted(frameworks),
        dependency_files=sorted(dependency_files),
        dependency_managers=sorted(dependency_managers),
        test_framework=test_framework,
        entry_points=sorted(entry_points),
        file_count=file_count,
        total_bytes=total_bytes,
        is_git_repo=is_git,
        git_branch=branch,
        git_dirty=dirty,
        git_status_summary=summary,
        instructions_file=instructions_file,
        instructions_excerpt=instructions_excerpt,
        has_virtualenv=has_virtualenv,
        virtualenv_path=virtualenv_path,
    )


def scan_to_dict(root: Path | str) -> dict[str, Any]:
    """Convenience wrapper returning the JSON-ready scan payload."""
    return scan_project(root).to_dict()


__all__ = [
    "DEPENDENCY_FILES",
    "ENTRY_POINT_CANDIDATES",
    "LANGUAGE_BY_SUFFIX",
    "ProjectScan",
    "SKIP_DIRECTORIES",
    "scan_project",
    "scan_to_dict",
]

# Keep the import used by os-based checks honest for linters.
_ = os
