"""Capability packs — the unit of session-sticky tool discovery.

A *pack* is a named group of related tools.  Only the packs that are enabled
for a session contribute their schemas to the request, so the model is not
handed every tool definition on every turn.

The activation is **sticky**: once a pack is enabled (by the deterministic
pre-classifier, by the model calling ``tools.enable_pack`` or by the user
through the API) it stays enabled for the rest of the session.  A constant
``tools`` array is what keeps the llama.cpp KV-cache prefix reusable across
turns — the context builder never injects per-step counters into the static
prefix.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

PACK_CORE = "core"
PACK_GIT = "git"
PACK_EXECUTION = "execution"
PACK_FILE_OPS = "file_ops"
PACK_META = "meta"


@dataclass(frozen=True)
class CapabilityPack:
    """A named group of tools that can be enabled as a unit."""

    name: str
    description: str
    tools: tuple[str, ...] = ()
    always_loaded: bool = False
    keywords: tuple[str, ...] = field(default=())

    def to_dict(self, *, enabled: bool = False) -> dict[str, object]:
        """The API representation of a pack."""
        return {
            "name": self.name,
            "description": self.description,
            "tools": list(self.tools),
            "always_loaded": self.always_loaded,
            "enabled": bool(enabled),
            "keywords": list(self.keywords),
        }


#: The canonical pack layout.  Every tool registered in the registry belongs
#: to exactly one pack; tools that are not listed here default to ``core``.
PACK_DEFINITIONS: dict[str, CapabilityPack] = {
    PACK_CORE: CapabilityPack(
        name=PACK_CORE,
        description=(
            "Always-available workspace access: system facts, project info, "
            "file listing, search, read and edit."
        ),
        tools=(
            "system.get_time",
            "system.get_vram_status",
            "project.get_info",
            "filesystem.list_directory",
            "filesystem.search_files",
            "filesystem.search_content",
            "filesystem.read_file",
            "filesystem.edit_file",
            "filesystem.create_file",
        ),
        always_loaded=True,
    ),
    PACK_GIT: CapabilityPack(
        name=PACK_GIT,
        description="Git inspection: working-tree status, diffs and shadow checkpoints.",
        tools=(
            "git.get_status",
            "git.get_diff",
            "git.create_checkpoint",
        ),
        keywords=("git", "diff", "commit", "branch"),
    ),
    PACK_EXECUTION: CapabilityPack(
        name=PACK_EXECUTION,
        description=(
            "Python environment detection, package inspection, command "
            "execution, script runs and the test runner."
        ),
        tools=(
            "python.detect_environment",
            "python.inspect_packages",
            "terminal.execute",
            "python.run_script",
            "tests.run",
            "terminal.read_output_chunk",
        ),
        keywords=("pytest", "test", "tests", "run", "venv", "traceback"),
    ),
    PACK_FILE_OPS: CapabilityPack(
        name=PACK_FILE_OPS,
        description="Destructive file operations: delete and move (always approved).",
        tools=(
            "filesystem.delete_file",
            "filesystem.move_file",
        ),
        keywords=("delete", "remove", "move", "rename"),
    ),
    PACK_META: CapabilityPack(
        name=PACK_META,
        description=(
            "Meta tools: list model profiles, inspect and enable capability "
            "packs, search and load skills."
        ),
        tools=(
            "models.list_profiles",
            "tools.list_packs",
            "tools.enable_pack",
            "skills.search",
            "skills.load",
        ),
        always_loaded=True,
    ),
}

#: Packs that are active in every session, whatever the user asked for.
ALWAYS_LOADED_PACKS: tuple[str, ...] = (
    PACK_CORE,
    PACK_META,
)

#: Reverse index: tool name -> pack name.
PACK_BY_TOOL: dict[str, str] = {
    tool_name: pack.name
    for pack in PACK_DEFINITIONS.values()
    for tool_name in pack.tools
}


def get_pack(name: str) -> CapabilityPack | None:
    """Return the pack with this name, or ``None`` when it is unknown."""
    return PACK_DEFINITIONS.get(str(name).strip())


def list_packs() -> list[CapabilityPack]:
    """Every known pack, in a deterministic (name-sorted) order."""
    return [PACK_DEFINITIONS[name] for name in sorted(PACK_DEFINITIONS)]


def pack_for_tool(tool_name: str) -> str:
    """The pack a tool belongs to (defaults to ``core``)."""
    return PACK_BY_TOOL.get(str(tool_name), PACK_CORE)


def default_enabled_packs() -> list[str]:
    """The packs enabled in a brand new session."""
    return list(ALWAYS_LOADED_PACKS)


def normalize_enabled_packs(packs: Iterable[str] | None) -> list[str]:
    """Normalise a list of pack names: always-loaded first, then sorted.

    The result is deterministic so the ``tools`` array never jitters between
    steps (a jittering array would invalidate the KV-cache prefix).
    """
    names = {str(pack).strip() for pack in (packs or []) if str(pack).strip()}
    names.update(ALWAYS_LOADED_PACKS)
    known = [name for name in sorted(names) if name in PACK_DEFINITIONS]
    return known


def tools_for_packs(packs: Iterable[str]) -> list[str]:
    """The tool names belonging to the given packs (sorted, de-duplicated)."""
    wanted = {str(pack) for pack in packs}
    names: set[str] = set()
    for pack in PACK_DEFINITIONS.values():
        if pack.name in wanted:
            names.update(pack.tools)
    return sorted(names)


def enabled_pack_payload(
    packs: Iterable[str],
    *,
    dynamic_discovery_enabled: bool = True,
) -> list[dict[str, object]]:
    """The API payload describing every pack and whether it is enabled."""
    active = normalize_enabled_packs(packs)
    return [
        pack.to_dict(enabled=True if not dynamic_discovery_enabled else (pack.name in active))
        for pack in list_packs()
    ]


def classify_prompt(prompt: str) -> list[str]:
    """Deterministic keyword pre-classifier.

    Returns the packs whose keywords appear in the prompt.  This is a pure
    string rule — no LLM call, no network, fully reproducible.
    """
    text = (prompt or "").lower()
    matched: list[str] = []
    for pack in list_packs():
        if pack.always_loaded:
            continue
        if any(keyword in text for keyword in pack.keywords):
            matched.append(pack.name)
    return matched


__all__ = [
    "ALWAYS_LOADED_PACKS",
    "PACK_BY_TOOL",
    "PACK_CORE",
    "PACK_DEFINITIONS",
    "PACK_EXECUTION",
    "PACK_FILE_OPS",
    "PACK_GIT",
    "PACK_META",
    "CapabilityPack",
    "classify_prompt",
    "default_enabled_packs",
    "enabled_pack_payload",
    "get_pack",
    "list_packs",
    "normalize_enabled_packs",
    "pack_for_tool",
    "tools_for_packs",
]
