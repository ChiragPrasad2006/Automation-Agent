"""The formal four-tier permission manager for the Phase 2 coding agent.

Tier model
----------
===== ================== ==========================================================
Tier  Name               Behaviour
===== ================== ==========================================================
0     Read               Auto-executed: read / search / inspect tools.
1     Modify             Approval by default; a project may opt into auto-approve.
2     Execute            Approval by default; a project may opt into auto-approve.
3     Sensitive          Always requires explicit approval — never auto-approvable.
===== ================== ==========================================================

Project-level overrides live in the ``projects`` table (column
``permissions_json``) and are merged over the defaults by
:class:`PermissionManager`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Iterable, Mapping

# Phase 1 kept four tools with a coarse tier system.  Phase 2 formalises the
# tiers while staying compatible with the Phase 1 registry constants.
TIER_READ = 0
TIER_MODIFY = 1
TIER_EXECUTE = 2
TIER_SENSITIVE = 3

TIER_NAMES: dict[int, str] = {
    TIER_READ: "Read",
    TIER_MODIFY: "Modify",
    TIER_EXECUTE: "Execute",
    TIER_SENSITIVE: "Sensitive",
}

TIER_LABELS: dict[int, str] = {
    TIER_READ: "Tier 0 Read",
    TIER_MODIFY: "Tier 1 Modify",
    TIER_EXECUTE: "Tier 2 Execute",
    TIER_SENSITIVE: "Tier 3 Sensitive",
}


class ToolTier(IntEnum):
    """The four permission tiers."""

    READ = TIER_READ
    MODIFY = TIER_MODIFY
    EXECUTE = TIER_EXECUTE
    SENSITIVE = TIER_SENSITIVE


class PermissionTier(IntEnum):
    """Alias kept for readability at call sites."""

    READ = TIER_READ
    MODIFY = TIER_MODIFY
    EXECUTE = TIER_EXECUTE
    SENSITIVE = TIER_SENSITIVE


# Default tier per Phase 2 tool name.
DEFAULT_TOOL_TIERS: dict[str, int] = {
    # Tier 0 — read / inspect
    "project.get_info": TIER_READ,
    "filesystem.list_directory": TIER_READ,
    "filesystem.search_files": TIER_READ,
    "filesystem.search_content": TIER_READ,
    "filesystem.read_file": TIER_READ,
    "git.get_status": TIER_READ,
    "git.get_diff": TIER_READ,
    "git.create_checkpoint": TIER_READ,
    "python.detect_environment": TIER_READ,
    "python.inspect_packages": TIER_READ,
    "terminal.read_output_chunk": TIER_READ,
    # Tier 1 — modify
    "filesystem.edit_file": TIER_MODIFY,
    "filesystem.create_file": TIER_MODIFY,
    # Tier 2 — execute
    "terminal.execute": TIER_EXECUTE,
    "python.run_script": TIER_EXECUTE,
    "tests.run": TIER_EXECUTE,
    # Tier 3 — sensitive
    "filesystem.delete_file": TIER_SENSITIVE,
    "filesystem.move_file": TIER_SENSITIVE,
    # Phase 5 — Windows desktop control (Tier 0 inspect, Tier 2 mutating actions)
    "desktop.list_windows": TIER_READ,
    "desktop.get_active_window": TIER_READ,
    "desktop.get_ui_elements": TIER_READ,
    "desktop.capture_screen": TIER_READ,
    "desktop.wait_for_state": TIER_READ,
    "desktop.focus_window": TIER_EXECUTE,
    "desktop.click_element": TIER_EXECUTE,
    "desktop.type_text": TIER_EXECUTE,
    "desktop.press_keys": TIER_EXECUTE,
    "desktop.click_mouse": TIER_EXECUTE,
    "desktop.move_mouse": TIER_EXECUTE,
    "desktop.scroll_mouse": TIER_EXECUTE,
    "desktop.drag_mouse": TIER_EXECUTE,
    # Phase 6 — automation (Tier 0 inspect, Tier 2 mutate — always approval-bound)
    "automation.list_jobs": TIER_READ,
    "automation.get_job_status": TIER_READ,
    "automation.get_execution_history": TIER_READ,
    "automation.get_artifacts": TIER_READ,
    "automation.create_job": TIER_EXECUTE,
    "automation.pause_job": TIER_EXECUTE,
    "automation.resume_job": TIER_EXECUTE,
    "automation.cancel_job": TIER_EXECUTE,
    # Phase 7 — project memory (Tier 0 inspect, Tier 1 write — approval-bound)
    "memory.list_facts": TIER_READ,
    "memory.propose_fact": TIER_MODIFY,
    # Phase 8 — native web search/fetch & Tree-sitter code intelligence (Tier 0)
    "research.verify_claim": TIER_READ,
    "research.deep_brief": TIER_READ,
    "web.search": TIER_READ,
    "web.fetch": TIER_READ,
    "code.list_outline": TIER_READ,
    "code.find_symbol": TIER_READ,
    "code.find_references": TIER_READ,
}

# Phase 1 tools keep their original behaviour.
PHASE1_TOOL_TIERS: dict[str, int] = {
    "system.get_time": TIER_READ,
    "system.get_vram_status": TIER_READ,
    "models.list_profiles": TIER_READ,
    "system.echo_with_approval": TIER_EXECUTE,
}

# Tools whose tier can never be lowered below the given floor.
TIER_FLOORS: dict[str, int] = {
    "system.echo_with_approval": TIER_EXECUTE,
    # A durable memory fact is never written without the user seeing the
    # proposal — a project can raise the tier but never lower it to Tier 0.
    "memory.propose_fact": TIER_MODIFY,
}

# Tier 3 can never be auto-approved, whatever a project asks for.
NON_AUTO_APPROVABLE_TIERS: frozenset[int] = frozenset({TIER_SENSITIVE})

# Tools that can never be auto-approved, whatever a project asks for.
# A durable project fact is written into the agent's own context, so the
# user has to see every proposal — a project may raise the tier but never
# put the proposal on the auto-approve list.
NON_AUTO_APPROVABLE_TOOLS: frozenset[str] = frozenset({"memory.propose_fact"})

#: The prefix of every namespaced MCP tool name (``mcp.<server_id>.<tool>``).
MCP_TOOL_PREFIX = "mcp."

#: The prefix of every desktop control tool (``desktop.<tool>``).
DESKTOP_TOOL_PREFIX = "desktop."

#: The prefix of every automation tool (``automation.<tool>``).
AUTOMATION_TOOL_PREFIX = "automation."


class McpTierRegistry:
    """The live per-tool tiers contributed by the connected MCP servers.

    The registry is filled by the MCP manager when a server connects and
    emptied when it disconnects.  A :class:`PermissionManager` merges the
    registry into its base tiers, so an MCP tool is governed by exactly the
    same rules as a native tool: the project can raise its tier, put it on
    the auto-approve list or deny it outright.
    """

    def __init__(self) -> None:
        self._tiers: dict[str, int] = {}
        self._servers: dict[str, set[str]] = {}

    def set_server_tiers(self, server_id: str, tiers: Mapping[str, int]) -> None:
        """Replace the tiers of one server."""
        key = str(server_id)
        self.clear_server(key)
        owned = {str(name): int(tier) for name, tier in dict(tiers).items()}
        self._tiers.update(owned)
        self._servers[key] = set(owned)

    def clear_server(self, server_id: str) -> None:
        """Forget the tiers of one server."""
        key = str(server_id)
        for name in self._servers.pop(key, set()):
            self._tiers.pop(name, None)

    def tiers(self) -> dict[str, int]:
        """A copy of every known MCP tool tier."""
        return dict(self._tiers)

    def clear(self) -> None:
        """Forget every server."""
        self._tiers.clear()
        self._servers.clear()


#: The process-wide MCP tier registry used by the default manager.
_MCP_TIER_REGISTRY = McpTierRegistry()


def get_mcp_tier_registry() -> McpTierRegistry:
    """The shared MCP tier registry."""
    return _MCP_TIER_REGISTRY


@dataclass
class PermissionPolicy:
    """A resolved policy: the tier of every tool plus auto-approve flags."""

    tool_tiers: dict[str, int] = field(default_factory=dict)
    auto_approve: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)

    def tier_of(self, tool_name: str) -> int:
        name = str(tool_name)
        if name in self.tool_tiers:
            return self.tool_tiers[name]
        if name.startswith(MCP_TOOL_PREFIX):
            # An MCP tool that is not in the map is unknown to the policy;
            # it must not silently become a Tier 0 (auto-execute) tool.
            return TIER_EXECUTE
        if name.startswith(DESKTOP_TOOL_PREFIX):
            # Any unknown desktop tool defaults to Execute approval, never Tier 0.
            return TIER_EXECUTE
        if name.startswith(AUTOMATION_TOOL_PREFIX):
            # An unknown automation tool defaults to Execute approval too —
            # a background job must never auto-approve an unknown action.
            return TIER_EXECUTE
        return TIER_READ

    def tier_name(self, tool_name: str) -> str:
        return TIER_NAMES.get(self.tier_of(tool_name), "Read")

    def tier_label(self, tool_name: str) -> str:
        return TIER_LABELS.get(self.tier_of(tool_name), TIER_LABELS[TIER_READ])

    def requires_approval(self, tool_name: str) -> bool:
        """Tier 0 never needs approval; the rest do unless auto-approved."""
        name = str(tool_name)
        if name in self.denied:
            return True
        if name in NON_AUTO_APPROVABLE_TOOLS:
            return True
        tier = self.tier_of(name)
        if tier == TIER_READ:
            return False
        if tier in NON_AUTO_APPROVABLE_TIERS:
            return True
        return name not in self.auto_approve

    def is_denied(self, tool_name: str) -> bool:
        return tool_name in self.denied

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_tiers": dict(self.tool_tiers),
            "auto_approve": sorted(self.auto_approve),
            "denied": sorted(self.denied),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any] | None) -> "PermissionPolicy":
        payload = payload or {}
        raw_tiers = payload.get("tool_tiers") or {}
        tool_tiers: dict[str, int] = {}
        for name, tier in raw_tiers.items():
            try:
                tool_tiers[str(name)] = int(tier)
            except (TypeError, ValueError):
                continue
        auto_approve = {str(name) for name in (payload.get("auto_approve") or [])}
        denied = {str(name) for name in (payload.get("denied") or [])}
        return cls(tool_tiers=tool_tiers, auto_approve=auto_approve, denied=denied)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


class PermissionManager:
    """Builds a :class:`PermissionPolicy` from defaults plus project overrides.

    The manager is deliberately stateless: every call resolves a fresh policy
    from the persisted project settings, so a settings change takes effect on
    the next tool call without a restart.
    """

    def __init__(
        self,
        *,
        tool_tiers: Mapping[str, int] | None = None,
        project_overrides: Mapping[str, Any] | None = None,
        mcp_registry: McpTierRegistry | None = None,
    ) -> None:
        self.base_tiers: dict[str, int] = {
            **PHASE1_TOOL_TIERS,
            **DEFAULT_TOOL_TIERS,
            **dict(tool_tiers or {}),
        }
        self.project_overrides = dict(project_overrides or {})
        # Phase 4 — the live MCP tiers.  They are merged *below* the
        # project overrides, so a project can still raise, auto-approve or
        # deny an MCP tool exactly like a native one.
        self.mcp_registry = (
            mcp_registry if mcp_registry is not None else get_mcp_tier_registry()
        )

    # ------------------------------------------------------------------ resolve
    def resolve(self) -> PermissionPolicy:
        """Merge the base tiers with the persisted project overrides."""
        policy = PermissionPolicy(
            tool_tiers={**self.base_tiers, **self.mcp_registry.tiers()}
        )

        tiers_override = self.project_overrides.get("tool_tiers") or {}
        for name, tier in tiers_override.items():
            try:
                requested = int(tier)
            except (TypeError, ValueError):
                continue
            floor = TIER_FLOORS.get(str(name), TIER_READ)
            policy.tool_tiers[str(name)] = max(requested, floor)

        for name in self.project_overrides.get("auto_approve") or []:
            tool = str(name)
            if tool in NON_AUTO_APPROVABLE_TOOLS:
                continue
            if policy.tier_of(tool) in NON_AUTO_APPROVABLE_TIERS:
                continue
            policy.auto_approve.add(tool)

        for name in self.project_overrides.get("denied") or []:
            policy.denied.add(str(name))

        return policy

    # ------------------------------------------------------------------ helpers
    def tier_of(self, tool_name: str) -> int:
        return self.resolve().tier_of(tool_name)

    def requires_approval(self, tool_name: str) -> bool:
        return self.resolve().requires_approval(tool_name)

    def tier_label(self, tool_name: str) -> str:
        return self.resolve().tier_label(tool_name)

    @staticmethod
    def default_overrides() -> dict[str, Any]:
        """The empty override set (all defaults)."""
        return {"tool_tiers": {}, "auto_approve": [], "denied": []}

    @staticmethod
    def merge_overrides(
        base: Mapping[str, Any] | None,
        patch: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Merge a settings patch into the stored overrides."""
        merged: dict[str, Any] = {
            "tool_tiers": dict((base or {}).get("tool_tiers") or {}),
            "auto_approve": list((base or {}).get("auto_approve") or []),
            "denied": list((base or {}).get("denied") or []),
        }
        patch = patch or {}
        for name, tier in (patch.get("tool_tiers") or {}).items():
            merged["tool_tiers"][str(name)] = int(tier)
        if "auto_approve" in patch:
            merged["auto_approve"] = [str(n) for n in (patch.get("auto_approve") or [])]
        if "denied" in patch:
            merged["denied"] = [str(n) for n in (patch.get("denied") or [])]
        return merged


def known_tool_names(extra: Iterable[str] = ()) -> list[str]:
    """Every tool name the permission manager knows about."""
    return sorted(
        {
            *DEFAULT_TOOL_TIERS,
            *PHASE1_TOOL_TIERS,
            *get_mcp_tier_registry().tiers(),
            *extra,
        }
    )
