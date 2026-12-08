"""Pydantic models describing a discoverable skill."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class SkillScope(str, Enum):
    """Where a skill was found."""

    GLOBAL = "global"
    PROJECT = "project"
    SESSION = "session"


class SkillMetadata(BaseModel):
    """The header of a ``SKILL.md`` file."""

    name: str
    description: str = ""
    scope: SkillScope = SkillScope.GLOBAL
    tags: list[str] = Field(default_factory=list)
    recommended_packs: list[str] = Field(default_factory=list)
    path: str = ""

    def to_dict(self) -> dict[str, object]:
        """The API representation of the metadata."""
        return {
            "name": self.name,
            "description": self.description,
            "scope": self.scope.value,
            "tags": list(self.tags),
            "recommended_packs": list(self.recommended_packs),
            "path": self.path,
        }


class SkillDocument(BaseModel):
    """A skill's metadata plus its markdown instructions."""

    metadata: SkillMetadata
    instructions: str = ""

    @property
    def name(self) -> str:
        return self.metadata.name

    def summary(self, limit: int = 400) -> str:
        """A short, deterministic summary of the instructions."""
        text = " ".join(self.instructions.split())
        if len(text) <= limit:
            return text
        return text[:limit].rstrip() + "…"

    def to_dict(self, *, include_instructions: bool = True) -> dict[str, object]:
        """The API representation of a skill document."""
        payload: dict[str, object] = self.metadata.to_dict()
        payload["summary"] = self.summary()
        if include_instructions:
            payload["instructions"] = self.instructions
        return payload


__all__ = ["SkillDocument", "SkillMetadata", "SkillScope"]
