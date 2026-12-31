"""Model profile listing and switching."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend.api.deps import get_gateway, get_llama_manager, get_router, get_settings
from backend.config import Settings
from backend.providers.gateway import ModelGateway, ProviderRouter
from backend.providers.llama_manager import LlamaServerManager
from backend.providers.resource_scheduler import Priority, ResourceDeferred

router = APIRouter(prefix="/api/models", tags=["models"])


class SwitchRequest(BaseModel):
    profile_id: str


def require_loopback(request: Request) -> None:
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "Loopback only")
    if request.headers.get("origin") or request.url.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(403, "Local service clients only")


@router.post("/unload", dependencies=[Depends(require_loopback)])
async def unload_model(request: Request, manager: LlamaServerManager = Depends(get_llama_manager)):
    await manager.stop()
    snapshot = request.app.state.vram.snapshot()
    gpu = next((g for g in snapshot["gpus"] if g["index"] == 0), None)
    if not gpu or manager.status.running:
        raise HTTPException(503, "Cannot confirm model shutdown and GPU 0 telemetry")
    return {"running": False, "free_vram_mb": gpu["free_mb"]}


def _describe(profile: Any, gateway: ModelGateway, manager: LlamaServerManager) -> dict[str, Any]:
    status = manager.status
    breaker = gateway.breaker_for(profile.id)
    resolved_key = gateway.router.resolve_api_key(profile)
    return {
        "id": profile.id,
        "label": profile.label,
        "kind": profile.kind.value,
        "is_local": profile.is_local,
        "model": profile.model,
        "ctx_size": profile.ctx_size,
        "kv_cache": profile.kv_cache,
        "configured": profile.is_configured(resolved_key),
        "model_path": profile.model_path,
        "server_path": profile.server_path,
        "base_url": profile.base_url,
        "active": status.profile_id == profile.id and status.running,
        "circuit_breaker": breaker.snapshot(),
    }


@router.get("")
async def list_models(
    gateway: ModelGateway = Depends(get_gateway),
    manager: LlamaServerManager = Depends(get_llama_manager),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    profiles = gateway.profiles
    return {
        "default_profile": settings.default_profile,
        "profiles": [_describe(profile, gateway, manager) for profile in profiles.values()],
    }


@router.post("/switch")
async def switch_model(
    payload: SwitchRequest,
    gateway: ModelGateway = Depends(get_gateway),
    router_: ProviderRouter = Depends(get_router),
    manager: LlamaServerManager = Depends(get_llama_manager),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    profile = gateway.profiles.get(payload.profile_id)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Unknown profile '{payload.profile_id}'")

    if profile.kind.value == "llama":
        scheduler = gateway.resource_scheduler
        slot = None
        try:
            if scheduler:
                slot = await scheduler.acquire(Priority.P1_INTERACTIVE, profile.id, True)
            gateway.check_capacity(profile)
            status = manager.status
            if not status.running or status.profile_id != profile.id:
                status = await manager.swap(profile)
        except ResourceDeferred as exc:
            raise HTTPException(status_code=503, detail=exc.reason) from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if slot is not None:
                await scheduler.release(slot)
        if not status.running:
            raise HTTPException(
                status_code=503,
                detail=status.error or "llama-server failed to start",
            )
    else:
        router_.invalidate(profile.id)
        status = manager.status

    return {
        "switched": True,
        "profile_id": profile.id,
        "label": profile.label,
        "llama_status": {
            "running": status.running,
            "profile_id": status.profile_id,
            "pid": status.pid,
            "health": status.health,
            "base_url": status.base_url,
            "error": status.error,
            "log_path": status.log_path,
        },
    }
