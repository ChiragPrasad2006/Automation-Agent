"""API routes for the isolated Windows desktop control service (Phase 5)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from backend.api.deps import get_desktop_manager
from backend.desktop.client import DesktopClientError
from backend.desktop.manager import DesktopControllerManager

router = APIRouter(prefix="/api/desktop", tags=["desktop"])


@router.get("/status")
async def desktop_status(
    manager: DesktopControllerManager = Depends(get_desktop_manager),
) -> dict[str, Any]:
    """Return live status of the supervised desktop controller."""
    status = await manager.get_status()
    return status.to_dict()


@router.post("/start")
async def desktop_start(
    manager: DesktopControllerManager = Depends(get_desktop_manager),
) -> dict[str, Any]:
    """Start the isolated desktop controller child process."""
    try:
        status = await manager.start()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if status.status == "error":
        raise HTTPException(
            status_code=500,
            detail=status.error or "Failed to start desktop controller",
        )
    return status.to_dict()


@router.post("/stop")
async def desktop_stop(
    manager: DesktopControllerManager = Depends(get_desktop_manager),
) -> dict[str, Any]:
    """Stop the isolated desktop controller child process cleanly."""
    status = await manager.stop()
    return status.to_dict()


@router.post("/emergency-stop")
async def desktop_emergency_stop(
    manager: DesktopControllerManager = Depends(get_desktop_manager),
) -> dict[str, Any]:
    """Immediately trip the kill switch and cancel active desktop runs."""
    status = await manager.emergency_stop()
    return status.to_dict()


@router.post("/reset-kill-switch")
async def desktop_reset_kill_switch(
    manager: DesktopControllerManager = Depends(get_desktop_manager),
) -> dict[str, Any]:
    """Clear the emergency kill switch so desktop actions can resume."""
    try:
        status = await manager.reset_kill_switch()
    except DesktopClientError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return status.to_dict()
