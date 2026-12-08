"""Discovery, parsing and ranking of ``SKILL.md`` files.

Skills live in one of two places:

* **Global** — ``<repo>/skills/global/<skill-name>/SKILL.md``
* **Project** — ``<project_root>/.agent/skills/<skill-name>/SKILL.md``

Project skills are resolved through :class:`WorkspaceGuard`, so a skill can
never escape the workspace and a secret-looking file is never read.

A ``SKILL.md`` file is YAML frontmatter followed by a markdown body::

    ---
    name: debugging
    description: Systematic root-cause debugging workflow.
    tags: [debug, traceback]
    recommended_packs: [execution]
    ---

    # Debugging
    ...markdown instructions...
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import yaml

from backend.security.workspace import WorkspaceError, WorkspaceGuard
from backend.skills.models import SkillDocument, SkillMetadata, SkillScope

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The default directory holding the global skills.
DEFAULT_GLOBAL_SKILLS_ROOT = REPO_ROOT / "skills" / "global"

#: The directory (relative to a project root) that holds project skills.
PROJECT_SKILLS_DIR = ".agent/skills"

#: The file name of a skill document.
SKILL_FILE_NAME = "SKILL.md"

_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?P<meta>.*?)\r?\n---[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)

_INVALID_NAME_RE = re.compile(r"[^a-z0-9._-]+")


class SkillError(RuntimeError):
    """Raised when a skill cannot be found or parsed."""


class SkillSecurityError(SkillError):
    """Raised when a skill path violates the workspace guard."""


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a ``SKILL.md`` into its YAML frontmatter and its body."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_meta = match.group("meta")
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(raw_meta) or {}
    except yaml.YAMLError as exc:
        raise SkillError(f"Invalid YAML frontmatter: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SkillError("YAML frontmatter must be a mapping")
    return parsed, body


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def normalize_skill_name(name: str) -> str:
    """Normalise a skill name to its canonical lowercase form."""
    raw = str(name or "").strip().lower()
    if not raw:
        raise SkillError("A skill name is required")
    if raw in {".", ".."} or "/" in raw or "\\" in raw:
        raise SkillError(f"Invalid skill name: {name!r}")
    cleaned = _INVALID_NAME_RE.sub("-", raw).strip("-")
    if not cleaned:
        raise SkillError(f"Invalid skill name: {name!r}")
    return cleaned


class SkillManager:
    """Finds, parses, ranks and loads skills."""

    def __init__(
        self,
        global_root: Path | str | None = None,
        *,
        repository: Any = None,
    ) -> None:
        self.global_root = Path(global_root or DEFAULT_GLOBAL_SKILLS_ROOT)
        self.repository = repository

    # ------------------------------------------------------------------ parse
    def parse_skill_file(
        self,
        path: Path | str,
        *,
        scope: SkillScope = SkillScope.GLOBAL,
        fallback_name: str = "",
    ) -> SkillDocument:
        """Parse one ``SKILL.md`` into a :class:`SkillDocument`."""
        file_path = Path(path)
        text = file_path.read_text(encoding="utf-8", errors="replace")
        meta, body = _parse_frontmatter(text)
        name = str(meta.get("name") or fallback_name or file_path.parent.name)
        metadata = SkillMetadata(
            name=name,
            description=str(meta.get("description") or "").strip(),
            scope=scope,
            tags=_as_list(meta.get("tags")),
            recommended_packs=_as_list(meta.get("recommended_packs")),
            path=str(file_path),
        )
        return SkillDocument(metadata=metadata, instructions=body.strip())

    # --------------------------------------------------------------- discover
    def _global_skill_files(self) -> list[Path]:
        if not self.global_root.is_dir():
            return []
        files: list[Path] = []
        for entry in sorted(self.global_root.iterdir()):
            candidate = entry / SKILL_FILE_NAME
            if entry.is_dir() and candidate.is_file():
                files.append(candidate)
        return files

    def _project_skill_files(self, project_root: Path | str | None) -> list[Path]:
        if not project_root:
            return []
        root = Path(project_root)
        if not root.is_dir():
            return []
        try:
            guard = WorkspaceGuard(root=root)
            base = guard.resolve(PROJECT_SKILLS_DIR)
        except WorkspaceError:
            return []
        if not base.is_dir():
            return []
        files: list[Path] = []
        for entry in sorted(base.iterdir()):
            candidate = entry / SKILL_FILE_NAME
            if not entry.is_dir() or not candidate.is_file():
                continue
            try:
                # Re-validate through the guard: the skill must live inside
                # the workspace and must not be a secret-looking file.
                resolved = guard.resolve(candidate)
                guard.ensure_not_secret(resolved, action="read")
            except WorkspaceError:
                continue
            files.append(resolved)
        return files

    def discover(
        self,
        project_root: Path | str | None = None,
    ) -> list[SkillMetadata]:
        """Every discoverable skill, global first then project."""
        found: list[SkillMetadata] = []
        for file_path in self._global_skill_files():
            try:
                document = self.parse_skill_file(
                    file_path,
                    scope=SkillScope.GLOBAL,
                    fallback_name=file_path.parent.name,
                )
            except (OSError, SkillError):
                continue
            found.append(document.metadata)
        for file_path in self._project_skill_files(project_root):
            try:
                document = self.parse_skill_file(
                    file_path,
                    scope=SkillScope.PROJECT,
                    fallback_name=file_path.parent.name,
                )
            except (OSError, SkillError):
                continue
            found.append(document.metadata)
        return found

    # ----------------------------------------------------------------- search
    @staticmethod
    def _score(metadata: SkillMetadata, terms: list[str]) -> int:
        """A deterministic keyword/tag score (higher is better)."""
        if not terms:
            return 1
        name = metadata.name.lower()
        description = metadata.description.lower()
        tags = [tag.lower() for tag in metadata.tags]
        score = 0
        for term in terms:
            if term == name:
                score += 10
            elif name.startswith(term) or term in name:
                score += 5
            if term in description:
                score += 3
            if any(term == tag or term in tag for tag in tags):
                score += 4
        return score

    def search(
        self,
        query: str,
        project_root: Path | str | None = None,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Keyword/metadata search over the global and project skills.

        The ranking is fully deterministic: results are sorted by descending
        score and then by skill name.
        """
        terms = [term for term in re.split(r"[^a-z0-9]+", (query or "").lower()) if term]
        scored: list[tuple[int, SkillMetadata]] = []
        for metadata in self.discover(project_root):
            score = self._score(metadata, terms)
            if terms and score <= 0:
                continue
            scored.append((score, metadata))
        scored.sort(key=lambda item: (-item[0], item[1].name))
        results: list[dict[str, Any]] = []
        for score, metadata in scored[: max(1, limit)]:
            payload = metadata.to_dict()
            payload["score"] = score
            results.append(payload)
        return results

    # ------------------------------------------------------------------- load
    def load(
        self,
        name: str,
        project_root: Path | str | None = None,
    ) -> SkillDocument:
        """Load one skill by name.

        Project skills shadow global skills with the same name.
        """
        skill_name = normalize_skill_name(name)
        candidates: list[tuple[Path, SkillScope]] = [
            (path, SkillScope.GLOBAL) for path in self._global_skill_files()
        ]
        candidates.extend(
            (path, SkillScope.PROJECT) for path in self._project_skill_files(project_root)
        )
        # Project scope wins: iterate the candidates in reverse scope order.
        for file_path, scope in reversed(candidates):
            if file_path.parent.name.lower() != skill_name:
                continue
            try:
                return self.parse_skill_file(
                    file_path,
                    scope=scope,
                    fallback_name=skill_name,
                )
            except (OSError, SkillError):
                continue
        # Fallback: match by frontmatter name when the directory name differs.
        for file_path, scope in reversed(candidates):
            try:
                document = self.parse_skill_file(
                    file_path,
                    scope=scope,
                    fallback_name=file_path.parent.name,
                )
                if normalize_skill_name(document.metadata.name) == skill_name:
                    return document
            except (OSError, SkillError):
                continue
        raise SkillError(f"Unknown skill: {name}")

    # ------------------------------------------------------------- activation
    async def record_activation(
        self,
        *,
        session_id: str,
        run_id: str,
        skill_name: str,
        scope: str,
        reason: str = "",
    ) -> None:
        """Record a skill activation in the ``skill_activations`` table."""
        if self.repository is None:
            return
        recorder = getattr(self.repository, "record_skill_activation", None)
        if recorder is None:
            return
        await recorder(
            session_id=session_id,
            run_id=run_id,
            skill_name=skill_name,
            scope=scope,
            reason=reason,
        )


def default_skill_manager(repository: Any = None) -> SkillManager:
    """A manager bound to the repository of the running application."""
    return SkillManager(repository=repository)


@lru_cache(maxsize=8)
def _cached_skill_manager(global_root: str) -> SkillManager:
    return SkillManager(global_root=Path(global_root))


def get_skill_manager(global_root: Path | str | None = None) -> SkillManager:
    """The process-wide skill manager (one instance per global root).

    The manager is stateless with respect to the database, so sharing it
    between the API routes, the orchestrator and the discovery tools is
    safe.
    """
    root = Path(global_root or DEFAULT_GLOBAL_SKILLS_ROOT)
    return _cached_skill_manager(str(root))


def skill_names(metadata: Iterable[SkillMetadata]) -> list[str]:
    """The sorted names of the given skill metadata."""
    return sorted({metadata.name for metadata in metadata})


__all__ = [
    "DEFAULT_GLOBAL_SKILLS_ROOT",
    "PROJECT_SKILLS_DIR",
    "SKILL_FILE_NAME",
    "SkillError",
    "SkillManager",
    "SkillSecurityError",
    "default_skill_manager",
    "normalize_skill_name",
    "skill_names",
]
