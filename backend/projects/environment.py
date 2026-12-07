"""Deterministic Python interpreter resolution.

The resolver never relies on a shell ``activate``; it always produces an
absolute ``python.exe`` path.  Priority:

1. the user-configured project interpreter (SQLite project settings);
2. a project-local ``.venv\\Scripts\\python.exe`` or ``venv\\Scripts\\python.exe``;
3. a Poetry / uv / Conda environment referenced by the project;
4. the Windows Python launcher (``py -0p``) and finally ``PATH``.

The resolved interpreter is validated by running ``--version``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

WINDOWS_PYTHON = "python.exe"
VENV_DIR_NAMES: tuple[str, ...] = (".venv", "venv")
LAUNCHER_TIMEOUT = 15


@dataclass
class PythonEnvironment:
    """The resolved interpreter for a project."""

    interpreter: str = ""
    version: str = ""
    source: str = "none"
    valid: bool = False
    error: str = ""
    candidates: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def summary_for_prompt(self) -> dict[str, Any]:
        """The static block pinned into the system prompt."""
        return {
            "interpreter": self.interpreter,
            "version": self.version,
            "source": self.source,
        }


def _run_version(interpreter: str | Path) -> tuple[str, str]:
    """Run ``<python> --version`` and return ``(version, error)``."""
    try:
        completed = subprocess.run(  # noqa: S603
            [str(interpreter), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LAUNCHER_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return "", str(exc)
    output = (completed.stdout or completed.stderr or "").strip()
    if completed.returncode != 0:
        return "", output or f"exit code {completed.returncode}"
    return output, ""


def _candidate_paths(project_root: Path) -> list[tuple[str, Path]]:
    """Ordered ``(source, path)`` candidates below the project root."""
    candidates: list[tuple[str, Path]] = []

    for name in VENV_DIR_NAMES:
        candidates.append((f"project-{name}", project_root / name / "Scripts" / WINDOWS_PYTHON))

    poetry_env = project_root / ".venv" / "poetry-env" / "pyvenv.cfg"
    if poetry_env.exists():
        candidates.append(("poetry", project_root / ".venv" / "Scripts" / WINDOWS_PYTHON))

    uv_env = project_root / ".venv" / "uv" / "env"
    if uv_env.exists():
        candidates.append(("uv", project_root / ".venv" / "Scripts" / WINDOWS_PYTHON))

    conda_env = project_root / ".conda" / "envs"
    if conda_env.is_dir():
        for env_dir in sorted(conda_env.iterdir()):
            candidates.append(("conda", env_dir / "Scripts" / WINDOWS_PYTHON))

    return candidates


def _launcher_candidates() -> list[tuple[str, Path]]:
    """Interpreters reported by the Windows Python launcher (``py -0p``)."""
    candidates: list[tuple[str, Path]] = []
    launcher = shutil.which("py") or shutil.which("py.exe")
    if not launcher:
        return candidates
    try:
        completed = subprocess.run(  # noqa: S603
            [launcher, "-0p"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LAUNCHER_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return candidates
    if completed.returncode != 0:
        return candidates
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        # Format: "-V:3.12  C:\\...\\python.exe"
        parts = line.split(None, 1)
        if len(parts) == 2:
            path = parts[1].strip()
            if path and Path(path).exists():
                candidates.append(("py-launcher", Path(path)))
    return candidates


def _path_candidates() -> list[tuple[str, Path]]:
    """Interpreters found on ``PATH``."""
    candidates: list[tuple[str, Path]] = []
    for name in ("python", "python3"):
        found = shutil.which(name)
        if found:
            candidates.append(("path", Path(found)))
    return candidates


def resolve_interpreter(
    project_root: Path | str,
    *,
    configured: str = "",
    validate: bool = True,
) -> PythonEnvironment:
    """Resolve the absolute Python interpreter for a project."""
    root = Path(project_root).expanduser().resolve()
    candidates: list[tuple[str, Path]] = []

    if configured:
        configured_path = Path(configured).expanduser()
        candidates.append(("configured", configured_path))

    candidates.extend(_candidate_paths(root))
    candidates.extend(_launcher_candidates())
    candidates.extend(_path_candidates())

    # The interpreter running this process is the last resort.
    candidates.append(("current", Path(sys.executable)))

    seen: set[str] = set()
    attempted: list[str] = []
    for source, path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        attempted.append(f"{source}:{path}")
        if not path.exists() or not path.is_file():
            continue
        version = ""
        error = ""
        if validate:
            version, error = _run_version(path)
            if error:
                continue
        else:
            version = "unknown"
        return PythonEnvironment(
            interpreter=str(path.resolve()),
            version=version,
            source=source,
            valid=True,
            candidates=attempted,
        )

    return PythonEnvironment(
        interpreter="",
        version="",
        source="none",
        valid=False,
        error="No usable Python interpreter found for this project",
        candidates=attempted,
    )


def inspect_packages(
    interpreter: str | Path,
    *,
    timeout: float = 60.0,
) -> list[dict[str, str]]:
    """Return the installed packages of an interpreter (``pip list --format=json``)."""
    if not interpreter:
        return []
    try:
        completed = subprocess.run(  # noqa: S603
            [str(interpreter), "-m", "pip", "list", "--format=json", "--disable-pip-version-check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    try:
        payload = json.loads(completed.stdout or "[]")
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, list):
        return []
    packages: list[dict[str, str]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        packages.append(
            {
                "name": str(entry.get("name", "")),
                "version": str(entry.get("version", "")),
            }
        )
    packages.sort(key=lambda item: item["name"].lower())
    return packages


def package_names(packages: Sequence[dict[str, str]]) -> set[str]:
    """Lowercase package names from :func:`inspect_packages` output."""
    return {str(item.get("name", "")).strip().lower() for item in packages}


def environment_summary(
    project_root: Path | str,
    *,
    configured: str = "",
) -> dict[str, Any]:
    """A compact, deterministic summary for the pinned system prompt."""
    env = resolve_interpreter(project_root, configured=configured)
    return env.summary_for_prompt()


__all__ = [
    "PythonEnvironment",
    "environment_summary",
    "inspect_packages",
    "package_names",
    "resolve_interpreter",
]

_ = os
