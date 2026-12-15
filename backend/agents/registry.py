"""The specialist profile registry (Phase 7).

The profiles come from ``config/agents.yaml`` — the shipped defaults — and
can be overridden at runtime through ``PATCH /api/agents/profiles``, which
writes to the ``agent_profiles`` table.

The registry is deliberately small: it loads the YAML once, keeps the
persisted overrides in memory and exposes the merged view.  A missing or
broken YAML file yields an empty registry rather than an exception — the
backend must boot even when the specialist config is absent.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from backend.agents.models import AgentProfile

logger = logging.getLogger(__name__)

#: The default location of the specialist configuration.
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "agents.yaml"


def load_profiles_from_file(path: Path | str = DEFAULT_CONFIG_PATH) -> list[AgentProfile]:
    """Read the shipped specialist profiles from ``config/agents.yaml``."""
    config_path = Path(path)
    if not config_path.exists():
        return []
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("Could not read the agent profiles %s: %s", config_path, exc)
        return []
    if not isinstance(raw, dict):
        return []
    profiles: list[AgentProfile] = []
    for entry in raw.get("specialists") or []:
        if not isinstance(entry, dict):
            continue
        profile = AgentProfile.from_dict(entry)
        if profile.id:
            profiles.append(profile)
    return profiles


class AgentProfileRegistry:
    """The merged view of the YAML defaults and the persisted overrides."""

    def __init__(self, path: Path | str = DEFAULT_CONFIG_PATH) -> None:
        self.path = Path(path)
        self._defaults: dict[str, AgentProfile] = {}
        self._overrides: dict[str, AgentProfile] = {}
        self.reload()

    def reload(self) -> None:
        """Re-read the YAML defaults (the overrides are kept)."""
        self._defaults = {
            profile.id: profile for profile in load_profiles_from_file(self.path)
        }

    # ------------------------------------------------------------------ read
    def list_profiles(self) -> list[AgentProfile]:
        """Every profile, sorted by id (the overrides win over the defaults)."""
        merged = {**self._defaults, **self._overrides}
        return [merged[key] for key in sorted(merged)]

    def get(self, profile_id: str) -> AgentProfile | None:
        """One profile by id."""
        key = str(profile_id)
        return self._overrides.get(key) or self._defaults.get(key)

    def enabled_profiles(self) -> list[AgentProfile]:
        """The profiles the workflow may use."""
        return [profile for profile in self.list_profiles() if profile.enabled]

    # ----------------------------------------------------------------- write
    def apply_override(self, payload: dict[str, Any]) -> AgentProfile:
        """Merge a persisted row into the overrides and return the profile."""
        profile = AgentProfile.from_dict(payload)
        if not profile.id:
            raise ValueError("An agent profile needs an id")
        existing = self._overrides.get(profile.id) or self._defaults.get(profile.id)
        if existing is not None:
            # A partial row only overrides the fields it carries.
            merged = existing.model_dump(mode="json")
            merged.update(
                {
                    key: value
                    for key, value in payload.items()
                    if value is not None and key in merged
                }
            )
            merged["id"] = profile.id
            profile = AgentProfile.from_dict(merged)
        self._overrides[profile.id] = profile
        return profile

    def set_overrides(self, rows: list[dict[str, Any]]) -> None:
        """Replace the overrides with the given persisted rows."""
        self._overrides = {}
        for row in rows:
            try:
                self.apply_override(dict(row))
            except ValueError as exc:
                logger.warning("Skipping invalid persisted agent profile: %s", exc)


#: The process-wide registry used by the backend.
_registry: AgentProfileRegistry | None = None


def get_registry(path: Path | str | None = None) -> AgentProfileRegistry:
    """The process-wide specialist profile registry."""
    global _registry
    if _registry is None or (path is not None and Path(path) != _registry.path):
        _registry = AgentProfileRegistry(path or DEFAULT_CONFIG_PATH)
    return _registry


def set_registry(registry: AgentProfileRegistry | None) -> None:
    """Replace the process-wide registry (used by the tests)."""
    global _registry
    _registry = registry


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "AgentProfileRegistry",
    "get_registry",
    "load_profiles_from_file",
    "set_registry",
]
