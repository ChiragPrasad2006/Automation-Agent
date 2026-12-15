"""The four safe Phase 1 tools.

They exist to prove the whole tool-calling and approval pipeline end to end
before Phase 2 introduces real file/terminal tools.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from backend.tools.packs import PACK_CORE, PACK_META
from backend.tools.registry import TIER_APPROVAL, TIER_AUTO, ToolRegistry


class EmptyArgs(BaseModel):
    pass


class EchoArgs(BaseModel):
    message: str = Field(min_length=1, description="Text to echo back after approval")


def register_builtin_tools(
    registry: ToolRegistry,
    profiles: dict[str, Any] | None = None,
    vram_provider: Any = None,
    llama_status: Any = None,
) -> ToolRegistry:
    """Register the Phase 1 tool set on the given registry."""

    def _get_time() -> dict[str, Any]:
        now = datetime.now().astimezone()
        return {
            "iso": now.isoformat(),
            "timezone": now.tzname(),
            "utc_offset": now.strftime("%z"),
        }

    def _get_vram_status() -> dict[str, Any]:
        snapshot: dict[str, Any] = {}
        if vram_provider is not None:
            snapshot = vram_provider.snapshot()
        raw_status = llama_status() if llama_status is not None else None
        if isinstance(raw_status, dict):
            llama_info = {
                "status": raw_status.get("health") or raw_status.get("status") or "stopped",
                "profile_id": raw_status.get("profile_id") or "",
                "running": bool(raw_status.get("running", False)),
            }
        elif isinstance(raw_status, str) and raw_status:
            llama_info = {
                "status": raw_status,
                "profile_id": "",
                "running": raw_status == "running",
            }
        else:
            llama_info = {"status": "stopped", "profile_id": "", "running": False}
        return {
            "gpu": snapshot.get("gpus", []),
            "used_mb": snapshot.get("used_mb", 0),
            "free_mb": snapshot.get("free_mb", 0),
            "total_mb": snapshot.get("total_mb", 0),
            "utilization_percent": snapshot.get("utilization_percent", 0),
            "telemetry_available": snapshot.get("available", False),
            "llama_server": llama_info,
        }

    def _list_profiles() -> dict[str, Any]:
        items = []
        for profile in (profiles or {}).values():
            configured = (
                bool(profile.model_path and profile.server_path)
                if profile.kind.value == "llama"
                else bool(
                    (profile.api_key or profile.is_local)
                    and (profile.base_url if profile.kind.value == "openai_compat" else True)
                )
            )
            items.append(
                {
                    "id": profile.id,
                    "label": profile.label,
                    "kind": profile.kind.value,
                    "is_local": profile.is_local,
                    "ctx_size": profile.ctx_size,
                    "kv_cache": profile.kv_cache,
                    "model": profile.model,
                    "configured": configured,
                }
            )
        return {"profiles": items, "count": len(items)}

    async def _echo_with_approval(message: str) -> dict[str, Any]:
        return {"approved_echo": message}

    registry.register(
        name="system.get_time",
        description="Return the current local time as an ISO-8601 timestamp with timezone.",
        args_model=EmptyArgs,
        handler=_get_time,
        tier=TIER_AUTO,
        tags=["system"],
        pack=PACK_CORE,
    )
    registry.register(
        name="system.get_vram_status",
        description=(
            "Return GPU name, used/free/total VRAM in MB, utilization, and the active "
            "llama-server profile/status."
        ),
        args_model=EmptyArgs,
        handler=_get_vram_status,
        tier=TIER_AUTO,
        tags=["system"],
        pack=PACK_CORE,
    )
    registry.register(
        name="models.list_profiles",
        description="List the available local and cloud model profiles from config/models.yaml.",
        args_model=EmptyArgs,
        handler=_list_profiles,
        tier=TIER_AUTO,
        tags=["models"],
        pack=PACK_META,
    )
    registry.register(
        name="system.echo_with_approval",
        description=(
            "Echo a message back to the user. Requires explicit user approval before "
            "it executes."
        ),
        args_model=EchoArgs,
        handler=_echo_with_approval,
        tier=TIER_APPROVAL,
        tags=["system", "approval"],
        pack=PACK_CORE,
    )
    return registry
