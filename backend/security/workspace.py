"""Strict workspace path handling for the Phase 2 coding agent.

Every filesystem operation is funnelled through :class:`WorkspaceGuard`:

* paths are canonicalised with ``Path.resolve()`` and verified with
  ``os.path.commonpath()`` so they can never escape the registered root;
* ``..`` traversal and UNC escapes are rejected outright;
* symlinks that point outside the workspace are rejected;
* secret-looking files (``.env``, ``*.pem``, ``id_rsa*`` …) are blocked from
  reading, editing and searching unless explicitly allowlisted;
* ``.gitignore`` and the optional ``.aiignore`` are honoured.
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Sequence

# Directories that are never traversed or listed.
SKIP_DIRECTORIES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".tox",
        ".nox",
        ".idea",
        ".vscode",
    }
)

# File-name patterns treated as secrets and blocked by default.
SECRET_FILE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "credentials.json",
    "*secret*",
    "*.p12",
    "*.pfx",
    ".npmrc",
    ".netrc",
)

# Always ignored regardless of the ignore files.
BASE_IGNORE_NAMES: frozenset[str] = frozenset({".git", ".DS_Store", "Thumbs.db"})

_GITIGNORE_LINE = re.compile(r"^\s*(?P<negated>!)?\s*(?P<pattern>.+?)\s*$")


class WorkspaceError(PermissionError):
    """Raised when a path escapes the workspace or is otherwise forbidden."""


class SecretFileError(WorkspaceError):
    """Raised when a secret-looking file is accessed."""


@dataclass
class IgnoreRules:
    """A compiled set of gitignore-style rules."""

    patterns: list[tuple[bool, str]] = field(default_factory=list)
    anchored: list[tuple[bool, bool]] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "IgnoreRules":
        rules = cls()
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            match = _GITIGNORE_LINE.match(raw_line)
            if not match:
                continue
            negated = match.group("negated") == "!"
            pattern = match.group("pattern")
            if pattern.endswith("/"):
                pattern = pattern[:-1]
            if not pattern:
                continue
            # A leading "/" anchors the rule to the ignore file's directory;
            # any other embedded "/" anchors it too.
            anchored = pattern.startswith("/") or "/" in pattern
            if pattern.startswith("/"):
                pattern = pattern.lstrip("/")
                if not pattern:
                    continue
            rules.patterns.append((negated, pattern))
            rules.anchored.append((negated, anchored))
        return rules

    def matches(self, relative_path: str, *, is_dir: bool = False) -> bool:
        """Return ``True`` when the path is ignored by these rules."""
        if not self.patterns:
            return False
        path = relative_path.replace("\\", "/").lstrip("./")
        ignored = False
        for (negated, pattern), (_, anchored) in zip(self.patterns, self.anchored):
            if _pattern_matches(pattern, path, anchored=anchored, is_dir=is_dir):
                ignored = not negated
        return ignored

    def __bool__(self) -> bool:
        return bool(self.patterns)


def _pattern_matches(pattern: str, path: str, *, anchored: bool, is_dir: bool) -> bool:
    """Approximate gitignore matching for a single path."""
    pattern = pattern.replace("\\", "/")
    candidates = [path] if anchored else [path, path.rsplit("/", 1)[-1]]
    for candidate in candidates:
        if fnmatch.fnmatch(candidate, pattern):
            return True
        # A directory pattern also ignores everything below it.
        if fnmatch.fnmatch(candidate, pattern.rstrip("/") + "/*"):
            return True
        if candidate.endswith("/") and fnmatch.fnmatch(candidate[:-1], pattern):
            return True
        if not anchored and "/" in pattern:
            if fnmatch.fnmatch(candidate, f"*/{pattern}"):
                return True
            if fnmatch.fnmatch(candidate, f"*/{pattern.rstrip('/')}/*"):
                return True
    if is_dir and fnmatch.fnmatch(path, pattern + "/*"):
        return True
    return False


@dataclass
class WorkspaceGuard:
    """Guards every path access inside one registered project root."""

    root: Path
    secret_allowlist: tuple[str, ...] = ()
    extra_ignore_files: tuple[str, ...] = (".aiignore",)
    _ignore_cache: dict[str, IgnoreRules] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()

    # ------------------------------------------------------------------ helpers
    @property
    def root_str(self) -> str:
        return str(self.root)

    def _is_within(self, candidate: Path) -> bool:
        try:
            common = os.path.commonpath([str(self.root), str(candidate)])
        except ValueError:
            # Different drives (e.g. C: vs D:) — never inside the workspace.
            return False
        return os.path.normcase(common) == os.path.normcase(str(self.root))

    def relative(self, path: Path | str) -> str:
        """Return the workspace-relative POSIX path of an already-resolved path."""
        candidate = Path(path)
        try:
            rel = candidate.relative_to(self.root)
        except ValueError:
            return candidate.as_posix()
        return rel.as_posix() or "."

    # ---------------------------------------------------------------- resolution
    def resolve(
        self,
        relative_path: str | Path,
        *,
        must_exist: bool = False,
        allow_missing: bool = True,
    ) -> Path:
        """Canonicalise ``relative_path`` and guarantee it stays in the workspace.

        Raises :class:`WorkspaceError` for traversal, UNC escapes, absolute
        outside-root paths and symlinks pointing out of the workspace.
        """
        raw = str(relative_path).strip()
        if not raw:
            raw = "."

        if raw.startswith("\\\\") or raw.startswith("//"):
            raise WorkspaceError(f"UNC paths are not allowed: {raw!r}")
        # Percent-encoded traversal is not decoded anywhere in this stack, but
        # rejecting it keeps a future URL-decoding layer from turning a literal
        # name into an escape.
        lowered = raw.lower()
        if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered:
            raise WorkspaceError(f"Encoded path separators are not allowed: {raw!r}")
        if re.match(r"^[A-Za-z]:", raw):
            # Absolute Windows path: only allowed when inside the root.
            candidate = Path(raw)
            if not self._is_within(candidate.resolve(strict=False)):
                raise WorkspaceError(f"Path is outside the workspace: {raw!r}")
            resolved = candidate.resolve(strict=False)
            if not self._is_within(resolved):
                raise WorkspaceError(f"Path escapes the workspace: {raw!r}")
            if not self._is_within(self._resolve_parents(candidate)):
                raise WorkspaceError(f"Symlink escapes the workspace: {raw!r}")
            if must_exist and not resolved.exists():
                raise WorkspaceError(f"Path does not exist: {raw!r}")
            return resolved

        # Normalise separators and reject traversal components explicitly.
        normalized = raw.replace("\\", "/")
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise WorkspaceError(f"Path traversal is not allowed: {raw!r}")

        candidate = (self.root / Path(*parts)) if parts else self.root
        resolved = candidate.resolve(strict=False)

        if not self._is_within(resolved):
            raise WorkspaceError(f"Path escapes the workspace: {raw!r}")

        # A symlink inside the workspace may point outside — resolve() catches it,
        # but check the parents explicitly so partially-existing paths are safe too.
        if not self._is_within(self._resolve_parents(candidate)):
            raise WorkspaceError(f"Symlink escapes the workspace: {raw!r}")

        if must_exist and not resolved.exists():
            raise WorkspaceError(f"Path does not exist: {raw!r}")
        if not allow_missing and not resolved.exists():
            raise WorkspaceError(f"Path does not exist: {raw!r}")
        return resolved

    def _resolve_parents(self, candidate: Path) -> Path:
        """Resolve the deepest existing ancestor to catch symlinked parents."""
        current = candidate
        while True:
            if current.exists():
                return current.resolve(strict=False)
            if current.parent == current:
                return candidate.resolve(strict=False)
            current = current.parent

    # ------------------------------------------------------------------- secrets
    def is_secret(self, path: Path | str) -> bool:
        """Return ``True`` when the file looks like a secret."""
        candidate = Path(path)
        name = candidate.name.lower()
        # An NTFS alternate data stream ("server.pem:backup") is a stream *of*
        # the base file, so the secret rules must be matched against the base
        # name as well — otherwise the stream would bypass the blocklist.
        base_name = name.split(":", 1)[0] if ":" in name else name
        for allowed in self.secret_allowlist:
            if fnmatch.fnmatch(name, allowed.lower()):
                return False
            if base_name != name and fnmatch.fnmatch(base_name, allowed.lower()):
                return False
            if fnmatch.fnmatch(self.relative(candidate).lower(), allowed.lower()):
                return False
        patterns = [pattern.lower() for pattern in SECRET_FILE_PATTERNS]
        return any(
            fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(base_name, pattern)
            for pattern in patterns
        )

    def ensure_not_secret(self, path: Path | str, *, action: str = "access") -> None:
        if self.is_secret(path):
            raise SecretFileError(
                f"Refusing to {action} a secret file: {Path(path).name}. "
                "Add it to the project's secret allowlist to permit this."
            )

    # ------------------------------------------------------------------- ignores
    def ignore_rules(self, filename: str = ".gitignore") -> IgnoreRules:
        """Load (and cache) an ignore file from the workspace root."""
        if filename in self._ignore_cache:
            return self._ignore_cache[filename]
        path = self.root / filename
        rules = IgnoreRules()
        if path.exists() and path.is_file():
            try:
                rules = IgnoreRules.parse(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                rules = IgnoreRules()
        self._ignore_cache[filename] = rules
        return rules

    def is_ignored(self, path: Path | str, *, is_dir: bool = False) -> bool:
        """Return ``True`` when the path is excluded by the ignore rules."""
        candidate = Path(path)
        name = candidate.name
        if name in BASE_IGNORE_NAMES:
            return True
        if is_dir and name in SKIP_DIRECTORIES:
            return True

        relative = self.relative(candidate)
        if relative in (".", ""):
            return False
        parent_parts = relative.replace("\\", "/").split("/")[:-1]
        if any(part in SKIP_DIRECTORIES or part in BASE_IGNORE_NAMES for part in parent_parts):
            return True

        rules = self.ignore_rules(".gitignore")
        if rules.matches(relative, is_dir=is_dir):
            return True
        for extra in self.extra_ignore_files:
            extra_rules = self.ignore_rules(extra)
            if extra_rules.matches(relative, is_dir=is_dir):
                return True
        return False

    def is_visible(self, path: Path | str, *, is_dir: bool = False) -> bool:
        """A path is visible when it is neither ignored nor a secret."""
        if self.is_ignored(path, is_dir=is_dir):
            return False
        if Path(path).is_file() and self.is_secret(path):
            return False
        return True

    # ------------------------------------------------------------------ walking
    def walk(
        self,
        *,
        start: Path | None = None,
        max_depth: int = 3,
        include_hidden: bool = False,
    ) -> Iterator[tuple[Path, int]]:
        """Yield visible files and directories under the workspace root.

        "Visible" means: not ignored by the ignore rules **and** not a
        secret-looking file.  Secret files must never be listed, searched or
        walked — a pattern like ``*.pem`` or ``credentials.json`` is not a
        hidden file, so the ignore rules alone do not exclude it.
        """
        base = start or self.root
        base_depth = len(base.relative_to(self.root).parts) if base != self.root else 0

        def _walk(current: Path, depth: int) -> Iterator[tuple[Path, int]]:
            if depth > max_depth:
                return
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
            except (OSError, PermissionError):
                return
            for entry in entries:
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                if not include_hidden and entry.name.startswith("."):
                    # Hidden entries stay visible when explicitly ignored by rules.
                    if not self.is_ignored(entry, is_dir=is_dir):
                        continue
                if is_dir and entry.name in SKIP_DIRECTORIES:
                    continue
                if self.is_ignored(entry, is_dir=is_dir):
                    continue
                if not is_dir and self.is_secret(entry):
                    # Never expose the existence or contents of a secret file.
                    continue
                yield entry, depth
                if is_dir:
                    yield from _walk(entry, depth + 1)

        yield from _walk(base, base_depth)

    def iter_files(
        self,
        *,
        start: Path | None = None,
        max_depth: int = 6,
        include_hidden: bool = False,
    ) -> Iterator[Path]:
        """Yield visible files only."""
        for path, _depth in self.walk(
            start=start, max_depth=max_depth, include_hidden=include_hidden
        ):
            if path.is_file():
                yield path

    # --------------------------------------------------------------- assertions
    def assert_inside(self, path: Path | str) -> Path:
        """Public helper: resolve and assert containment (used by the tools)."""
        return self.resolve(path)


def build_guard(
    root: Path | str,
    *,
    secret_allowlist: Iterable[str] = (),
    extra_ignore_files: Sequence[str] = (".aiignore",),
) -> WorkspaceGuard:
    """Create a :class:`WorkspaceGuard` for ``root``."""
    return WorkspaceGuard(
        root=Path(root),
        secret_allowlist=tuple(secret_allowlist),
        extra_ignore_files=tuple(extra_ignore_files),
    )
