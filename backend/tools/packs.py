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

import threading
from dataclasses import dataclass, field, replace
from typing import Iterable

PACK_CORE = "core"
PACK_GIT = "git"
PACK_EXECUTION = "execution"
PACK_FILE_OPS = "file_ops"
PACK_META = "meta"
PACK_DESKTOP = "desktop"
PACK_AUTOMATION = "automation"
PACK_WEB = "web"
PACK_RESEARCH = "research"

#: The Phase 6 automation tools.
AUTOMATION_TOOL_NAMES: tuple[str, ...] = (
    "automation.list_jobs",
    "automation.get_job_status",
    "automation.get_execution_history",
    "automation.get_artifacts",
    "automation.create_job",
    "automation.pause_job",
    "automation.resume_job",
    "automation.cancel_job",
)

#: The Tier 0 (read) automation tools.
AUTOMATION_READ_TOOL_NAMES: tuple[str, ...] = (
    "automation.list_jobs",
    "automation.get_job_status",
    "automation.get_execution_history",
    "automation.get_artifacts",
)

#: The Tier 2 (mutate, approval-bound) automation tools.
AUTOMATION_MUTATE_TOOL_NAMES: tuple[str, ...] = (
    "automation.create_job",
    "automation.pause_job",
    "automation.resume_job",
    "automation.cancel_job",
)

#: The deterministic pre-classifier keywords of the automation pack.
AUTOMATION_PRECLASSIFIER_KEYWORDS: tuple[str, ...] = (
    "schedule",
    "cron",
    "nightly",
    "background job",
    "automate",
    "watch folder",
)

DESKTOP_TOOL_NAMES: tuple[str, ...] = (
    "desktop.list_windows",
    "desktop.get_active_window",
    "desktop.get_ui_elements",
    "desktop.capture_screen",
    "desktop.wait_for_state",
    "desktop.focus_window",
    "desktop.click_element",
    "desktop.type_text",
    "desktop.press_keys",
    "desktop.click_mouse",
    "desktop.move_mouse",
    "desktop.scroll_mouse",
    "desktop.drag_mouse",
)

DESKTOP_PRECLASSIFIER_KEYWORDS: tuple[str, ...] = (
    "desktop",
    "window",
    "screenshot",
    "screen",
    "ui element",
    "click",
    "mouse",
    "keyboard",
    "type text",
    "press key",
)

#: The prefix of every dynamically registered MCP capability pack.
PACK_MCP_PREFIX = "mcp."


@dataclass(frozen=True)
class CapabilityPack:
    """A named group of tools that can be enabled as a unit."""

    name: str
    description: str
    tools: tuple[str, ...] = ()
    always_loaded: bool = False
    keywords: tuple[str, ...] = field(default=())
    #: ``False`` for a dynamic pack whose server is currently disconnected.
    #: The pack stays registered so the session's ``tools`` array does not
    #: jitter, but it is not offered as a toggleable pack.
    available: bool = True

    def to_dict(self, *, enabled: bool = False) -> dict[str, object]:
        """The API representation of a pack."""
        return {
            "name": self.name,
            "description": self.description,
            "tools": list(self.tools),
            "always_loaded": self.always_loaded,
            "enabled": bool(enabled),
            "keywords": list(self.keywords),
            "available": bool(self.available),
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
            # Phase 7 — the durable project memory.
            "memory.list_facts",
            "memory.propose_fact",
            # Phase 8 — Tree-sitter symbol intelligence.
            "code.list_outline",
            "code.find_symbol",
            "code.find_references",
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
    PACK_RESEARCH: CapabilityPack(
        name=PACK_RESEARCH,
        description="EvidenceLens claim verification and source-backed research.",
        tools=("research.verify_claim", "research.deep_brief"),
        keywords=("verify claim", "primary source", "evidencelens", "deep research", "fact check"),
    ),
    PACK_WEB: CapabilityPack(
        name=PACK_WEB,
        description="Native web search and SSRF-guarded URL text extraction.",
        tools=(
            "web.search",
            "web.fetch",
        ),
        keywords=(
            "search the web",
            "look up online",
            "fetch url",
            "http://",
            "https://",
        ),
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
    # Phase 6 — the automation pack.  It is declared statically so the
    # tool-to-pack index is complete, but it stays *unavailable* until the
    # automation scheduler is wired into the backend (the dynamic registry
    # entry overrides this one).
    PACK_AUTOMATION: CapabilityPack(
        name=PACK_AUTOMATION,
        description=(
            "Background automation: create, inspect and control scheduled "
            "jobs that run unattended with least-privilege permissions."
        ),
        tools=AUTOMATION_TOOL_NAMES,
        keywords=AUTOMATION_PRECLASSIFIER_KEYWORDS,
        available=False,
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

#: Dynamically registered packs (the MCP capability packs).  They live in
#: their own registry so the static :data:`PACK_DEFINITIONS` stays exactly
#: as it was in Phase 3 — the KV-cache prefix must not change because a
#: server connected.  A dynamic pack is registered when its server connects
#: and is only *marked unavailable* when it disconnects, so a session that
#: already enabled it keeps a stable ``tools`` array.
_DYNAMIC_PACKS: dict[str, CapabilityPack] = {}

#: The reverse index of the dynamically registered packs.
_DYNAMIC_PACK_BY_TOOL: dict[str, str] = {}

#: Guards the dynamic registry against concurrent connect/disconnect calls.
_DYNAMIC_LOCK = threading.RLock()

#: The deterministic keyword hints that activate an ``mcp.<server_id>`` pack.
#: The hint only fires while the server is connected, because the pack only
#: exists while the server is connected.
MCP_PRECLASSIFIER_HINTS: dict[str, tuple[str, ...]] = {
    "playwright": ("playwright", "browse", "webpage"),
    "github": ("github", "pull request", "issue"),
    "context7": ("docs", "documentation"),
}


def mcp_pack_keywords(server_id: str) -> tuple[str, ...]:
    """The pre-classifier keywords of an MCP server pack."""
    return MCP_PRECLASSIFIER_HINTS.get(str(server_id), (str(server_id),))


def desktop_pack(*, available: bool = True) -> CapabilityPack:
    """Build the capability pack descriptor for the desktop control service."""
    return CapabilityPack(
        name=PACK_DESKTOP,
        description=(
            "Isolated Windows desktop inspection and UI automation "
            "(available while the desktop controller is running)."
        ),
        tools=DESKTOP_TOOL_NAMES,
        keywords=DESKTOP_PRECLASSIFIER_KEYWORDS,
        available=available,
    )


def automation_pack(*, available: bool = True) -> CapabilityPack:
    """Build the capability pack descriptor for the automation subsystem.

    The pack is a **dynamic** pack: it is published when the automation
    scheduler is wired into the backend, so a session never sees the
    automation tools while the subsystem is unavailable.
    """
    return CapabilityPack(
        name=PACK_AUTOMATION,
        description=(
            "Background automation: create, inspect and control scheduled "
            "jobs that run unattended with least-privilege permissions."
        ),
        tools=AUTOMATION_TOOL_NAMES,
        keywords=AUTOMATION_PRECLASSIFIER_KEYWORDS,
        available=available,
    )


def register_automation_pack(*, available: bool = True) -> CapabilityPack:
    """Publish or update the ``automation`` pack in the dynamic pack registry."""
    return register_dynamic_pack(automation_pack(available=available))


def register_desktop_pack(*, available: bool = True) -> CapabilityPack:
    """Publish or update the ``desktop`` pack in the dynamic pack registry."""
    return register_dynamic_pack(desktop_pack(available=available))


def register_dynamic_pack(pack: CapabilityPack) -> CapabilityPack:
    """Register (or replace) a dynamic capability pack.

    Used by the MCP manager to publish ``mcp.<server_id>`` packs so that
    ``tools.list_packs`` and ``tools.enable_pack`` work with them exactly
    like the static packs.
    """
    with _DYNAMIC_LOCK:
        previous = _DYNAMIC_PACKS.get(pack.name)
        if previous is not None:
            for tool_name in previous.tools:
                _DYNAMIC_PACK_BY_TOOL.pop(tool_name, None)
        _DYNAMIC_PACKS[pack.name] = pack
        for tool_name in pack.tools:
            _DYNAMIC_PACK_BY_TOOL[tool_name] = pack.name
    return pack


def update_dynamic_pack_tools(name: str, tools: Iterable[str]) -> CapabilityPack | None:
    """Replace the tools of a dynamic pack (keeping its metadata)."""
    with _DYNAMIC_LOCK:
        pack = _DYNAMIC_PACKS.get(str(name))
        if pack is None:
            return None
        return register_dynamic_pack(replace(pack, tools=tuple(sorted(set(tools)))))


def set_dynamic_pack_available(name: str, available: bool) -> CapabilityPack | None:
    """Mark a dynamic pack as available (or unavailable).

    A disconnected server keeps its pack entry so an already-enabled session
    does not see its ``tools`` array jitter.
    """
    with _DYNAMIC_LOCK:
        pack = _DYNAMIC_PACKS.get(str(name))
        if pack is None:
            return None
        updated = replace(pack, available=bool(available))
        _DYNAMIC_PACKS[pack.name] = updated
        return updated


def unregister_dynamic_pack(name: str) -> None:
    """Remove a dynamic pack entirely (used when a server is deleted)."""
    with _DYNAMIC_LOCK:
        pack = _DYNAMIC_PACKS.pop(str(name), None)
        if pack is None:
            return
        for tool_name in pack.tools:
            _DYNAMIC_PACK_BY_TOOL.pop(tool_name, None)


def dynamic_packs() -> dict[str, CapabilityPack]:
    """A copy of the dynamic pack registry."""
    with _DYNAMIC_LOCK:
        return dict(_DYNAMIC_PACKS)


def get_pack(name: str) -> CapabilityPack | None:
    """Return the pack with this name, or ``None`` when it is unknown.

    A dynamic pack wins over a static one with the same name — that is how
    the ``desktop`` and ``automation`` packs are published as *available*
    once their subsystem is wired into the backend.
    """
    key = str(name).strip()
    with _DYNAMIC_LOCK:
        dynamic = _DYNAMIC_PACKS.get(key)
    if dynamic is not None:
        return dynamic
    return PACK_DEFINITIONS.get(key)


def list_packs() -> list[CapabilityPack]:
    """Every known pack, in a deterministic (name-sorted) order."""
    with _DYNAMIC_LOCK:
        combined = {**PACK_DEFINITIONS, **_DYNAMIC_PACKS}
    return [combined[name] for name in sorted(combined)]


def pack_for_tool(tool_name: str) -> str:
    """The pack a tool belongs to (defaults to ``core``)."""
    name = str(tool_name)
    with _DYNAMIC_LOCK:
        dynamic = _DYNAMIC_PACK_BY_TOOL.get(name)
    if dynamic is not None:
        return dynamic
    return PACK_BY_TOOL.get(name, PACK_CORE)


def default_enabled_packs() -> list[str]:
    """The packs enabled in a brand new session."""
    return list(ALWAYS_LOADED_PACKS)


def normalize_enabled_packs(packs: Iterable[str] | None) -> list[str]:
    """Normalise a list of pack names: always-loaded first, then sorted.

    The result is deterministic so the ``tools`` array never jitters between
    steps (a jittering array would invalidate the KV-cache prefix).

    An ``mcp.<server_id>`` name is always kept, even when its server is not
    connected right now: the pack is registered for the whole lifetime of
    the server and is only *marked unavailable* on a disconnect.  Dropping
    the name here would permanently lose a session-sticky pack after a
    backend restart.
    """
    names = {str(pack).strip() for pack in (packs or []) if str(pack).strip()}
    names.update(ALWAYS_LOADED_PACKS)
    with _DYNAMIC_LOCK:
        known_names = set(PACK_DEFINITIONS) | set(_DYNAMIC_PACKS)
    known = [
        name
        for name in sorted(names)
        if name in known_names
        or name.startswith(PACK_MCP_PREFIX)
        or name in (PACK_DESKTOP, PACK_AUTOMATION)
    ]
    return known


def tools_for_packs(packs: Iterable[str]) -> list[str]:
    """The tool names belonging to the given packs (sorted, de-duplicated)."""
    wanted = {str(pack) for pack in packs}
    names: set[str] = set()
    for pack in list_packs():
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

    An ``mcp.<server_id>`` pack is only matched while its server is
    connected: the dynamic pack registry is empty otherwise, so the hint
    can never activate a pack whose tools are not registered.
    """
    text = (prompt or "").lower()
    matched: list[str] = []
    for pack in list_packs():
        if pack.always_loaded:
            continue
        if not pack.available:
            continue
        if any(keyword in text for keyword in pack.keywords):
            matched.append(pack.name)
    return matched


__all__ = [
    "ALWAYS_LOADED_PACKS",
    "AUTOMATION_MUTATE_TOOL_NAMES",
    "AUTOMATION_PRECLASSIFIER_KEYWORDS",
    "AUTOMATION_READ_TOOL_NAMES",
    "AUTOMATION_TOOL_NAMES",
    "DESKTOP_PRECLASSIFIER_KEYWORDS",
    "DESKTOP_TOOL_NAMES",
    "MCP_PRECLASSIFIER_HINTS",
    "PACK_AUTOMATION",
    "PACK_BY_TOOL",
    "PACK_CORE",
    "PACK_DEFINITIONS",
    "PACK_DESKTOP",
    "PACK_EXECUTION",
    "PACK_FILE_OPS",
    "PACK_GIT",
    "PACK_MCP_PREFIX",
    "PACK_META",
    "PACK_WEB",
    "PACK_RESEARCH",
    "CapabilityPack",
    "automation_pack",
    "classify_prompt",
    "default_enabled_packs",
    "desktop_pack",
    "dynamic_packs",
    "enabled_pack_payload",
    "get_pack",
    "list_packs",
    "mcp_pack_keywords",
    "normalize_enabled_packs",
    "pack_for_tool",
    "register_automation_pack",
    "register_desktop_pack",
    "register_dynamic_pack",
    "set_dynamic_pack_available",
    "tools_for_packs",
    "unregister_dynamic_pack",
    "update_dynamic_pack_tools",
]
