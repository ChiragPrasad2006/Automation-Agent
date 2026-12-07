"""Health and telemetry endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from backend.api.deps import get_llama_manager, get_settings, get_vram
from backend.config import Settings
from backend.providers.gateway import VramTelemetry
from backend.providers.llama_manager import LlamaServerManager

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
async def health(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    return {
        "status": "ok",
        "version": "0.1.0",
        "host": settings.host,
        "port": settings.port,
        "default_profile": settings.default_profile,
    }


@router.get("/telemetry/vram")
async def telemetry_vram(vram: VramTelemetry = Depends(get_vram)) -> dict[str, Any]:
    return vram.snapshot()


@router.get("/telemetry/llama")
async def telemetry_llama(
    manager: LlamaServerManager = Depends(get_llama_manager),
) -> dict[str, Any]:
    status = manager.status
    return {
        "running": status.running,
        "profile_id": status.profile_id,
        "pid": status.pid,
        "health": status.health,
        "base_url": status.base_url,
        "error": status.error,
        "log_path": status.log_path,
    }
