"""Project intelligence: scanning, environment resolution and git checkpoints."""

from __future__ import annotations

from backend.projects.environment import (
    PythonEnvironment,
    resolve_interpreter,
)
from backend.projects.git_manager import GitManager
from backend.projects.scanner import ProjectScan, scan_project

__all__ = [
    "GitManager",
    "ProjectScan",
    "PythonEnvironment",
    "resolve_interpreter",
    "scan_project",
]
