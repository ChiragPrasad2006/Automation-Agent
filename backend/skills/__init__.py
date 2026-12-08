"""The skills system: discovery, ranking and loading of ``SKILL.md`` files."""

from backend.skills.manager import (
    DEFAULT_GLOBAL_SKILLS_ROOT,
    PROJECT_SKILLS_DIR,
    SKILL_FILE_NAME,
    SkillError,
    SkillManager,
    default_skill_manager,
    normalize_skill_name,
)
from backend.skills.models import SkillDocument, SkillMetadata, SkillScope

__all__ = [
    "DEFAULT_GLOBAL_SKILLS_ROOT",
    "PROJECT_SKILLS_DIR",
    "SKILL_FILE_NAME",
    "SkillDocument",
    "SkillError",
    "SkillManager",
    "SkillMetadata",
    "SkillScope",
    "default_skill_manager",
    "normalize_skill_name",
]
