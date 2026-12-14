"""Standalone FastAPI server for isolated Windows desktop control.

Bound strictly to 127.0.0.1 and guarded by a per-boot bearer token
(``DESKTOP_IPC_TOKEN``) on every route except ``/health``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query

from desktop_controller.driver import (
    DEFAULT_ARTIFACT_DIR,
    DesktopDriver,
    create_driver,
    is_dry_run_env,
)
from desktop_controller.kill_switch import EmergencyStoppedError, KillSwitch
from desktop_controller.models import (
    ActionVerification,
    ClickElementRequest,
    ControllerStatus,
    FocusWindowRequest,
    MouseActionRequest,
    PressKeysRequest,
    ScreenshotInfo,
    ScreenshotRequest,
    TypeTextRequest,
    WaitForStateRequest,
)

logger = logging.getLogger(__name__)


def create_controller_app(
    *,
    driver: DesktopDriver | None = None,
    kill_switch: KillSwitch | None = None,
    ipc_token: str | None = None,
    artifact_dir: Path | str | None = None,
    dry_run: bool | None = None,
    port: int | None = None,
    enable_hotkey: bool | None = None,
) -> FastAPI:
    """Create the isolated desktop controller FastAPI application."""
    resolved_dry_run = is_dry_run_env() if dry_run is None else bool(dry_run)
    resolved_driver = driver or create_driver(dry_run=resolved_dry_run)
    resolved_kill_switch = kill_switch or KillSwitch()
    resolved_port = (
        port
        if port is not None
        else int(os.environ.get("DESKTOP_CONTROLLER_PORT", "8082"))
    )
    resolved_artifacts = Path(
        artifact_dir
        or os.environ.get("DESKTOP_ARTIFACT_DIR")
        or DEFAULT_ARTIFACT_DIR
    )
    # Fail closed if no IPC token was configured.
    expected_token = (
        ipc_token
        if ipc_token is not None
        else os.environ.get("DESKTOP_IPC_TOKEN", "")
    ).strip()
    hotkey_flag = (not resolved_dry_run) if enable_hotkey is None else bool(enable_hotkey)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved_kill_switch.start_hotkey_listener(enabled=hotkey_flag)
        try:
            yield
        finally:
            resolved_kill_switch.stop_hotkey_listener()

    app = FastAPI(
        title="Automation-Agent Desktop Controller",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.driver = resolved_driver
    app.state.kill_switch = resolved_kill_switch
    app.state.artifact_dir = resolved_artifacts
    app.state.port = resolved_port

    def require_auth(authorization: str | None = Header(default=None)) -> None:
        if not expected_token:
            raise HTTPException(
                status_code=401,
                detail="Desktop controller IPC token is not configured",
            )
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid Bearer authorization header",
            )
        presented = authorization[7:].strip()
        if not secrets.compare_digest(presented, expected_token):
            raise HTTPException(status_code=403, detail="Invalid IPC bearer token")

    def require_not_killed() -> None:
        try:
            resolved_kill_switch.check()
        except EmergencyStoppedError as exc:
            raise HTTPException(
                status_code=423,
                detail=f"EmergencyStopped: {exc}",
            ) from exc

    async def verify_after_action(
        action: str,
        settle_ms: int,
        detail: dict[str, Any] | None = None,
    ) -> ActionVerification:
        if settle_ms > 0:
            await asyncio.sleep(settle_ms / 1000.0)
        active = await asyncio.to_thread(resolved_driver.get_active_window)
        summary = await asyncio.to_thread(
            resolved_driver.get_ui_elements, None, 2, 15
        )
        return ActionVerification(
            ok=True,
            action=action,
            active_window=active,
            ui_summary=summary,
            screenshot_artifact=None,
            detail=detail or {},
        )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "dry_run": resolved_driver.dry_run,
            "killed": resolved_kill_switch.killed,
            "pid": os.getpid(),
            "port": resolved_port,
        }

    @app.get("/status", dependencies=[Depends(require_auth)])
    async def status() -> ControllerStatus:
        return ControllerStatus(
            running=True,
            killed=resolved_kill_switch.killed,
            dry_run=resolved_driver.dry_run,
            pid=os.getpid(),
            port=resolved_port,
            hotkey_active=resolved_kill_switch.hotkey_active,
            kill_reason=resolved_kill_switch.reason,
        )

    @app.post("/emergency-stop", dependencies=[Depends(require_auth)])
    async def emergency_stop() -> ControllerStatus:
        resolved_kill_switch.trip("Emergency stop requested via IPC")
        return await status()

    @app.post("/reset-kill-switch", dependencies=[Depends(require_auth)])
    async def reset_kill_switch() -> ControllerStatus:
        resolved_kill_switch.reset()
        return await status()

    @app.get("/windows", dependencies=[Depends(require_auth)])
    async def list_windows() -> dict[str, Any]:
        windows = await asyncio.to_thread(resolved_driver.list_windows)
        return {"windows": [w.model_dump() for w in windows], "count": len(windows)}

    @app.get("/windows/active", dependencies=[Depends(require_auth)])
    async def get_active_window() -> dict[str, Any]:
        window = await asyncio.to_thread(resolved_driver.get_active_window)
        return {"window": window.model_dump() if window else None}

    @app.post("/windows/focus", dependencies=[Depends(require_auth)])
    async def focus_window(req: FocusWindowRequest) -> ActionVerification:
        require_not_killed()
        try:
            focused = await asyncio.to_thread(
                resolved_driver.focus_window, req.title_contains
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return await verify_after_action(
            "focus_window",
            req.settle_ms,
            {"focused": focused.model_dump()},
        )

    @app.get("/ui-tree", dependencies=[Depends(require_auth)])
    async def ui_tree(
        window_title: str | None = Query(default=None),
        max_depth: int = Query(default=3, ge=0, le=8),
        max_elements: int = Query(default=80, ge=1, le=120),
    ) -> dict[str, Any]:
        elements = await asyncio.to_thread(
            resolved_driver.get_ui_elements,
            window_title,
            max_depth,
            max_elements,
        )
        return {
            "window_title": window_title,
            "elements": [e.model_dump() for e in elements],
            "count": len(elements),
        }

    @app.post("/screenshot", dependencies=[Depends(require_auth)])
    async def screenshot(req: ScreenshotRequest | None = None) -> ScreenshotInfo:
        window_only = req.window_only if req is not None else False
        return await asyncio.to_thread(
            resolved_driver.capture_screen,
            window_only,
            resolved_artifacts,
        )

    @app.post("/action/click-element", dependencies=[Depends(require_auth)])
    async def click_element(req: ClickElementRequest) -> ActionVerification:
        require_not_killed()
        try:
            detail = await asyncio.to_thread(
                resolved_driver.click_element,
                name=req.name,
                automation_id=req.automation_id,
                control_type=req.control_type,
                window_title=req.window_title,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await verify_after_action("click_element", req.settle_ms, detail)

    @app.post("/action/type-text", dependencies=[Depends(require_auth)])
    async def type_text(req: TypeTextRequest) -> ActionVerification:
        require_not_killed()
        detail = await asyncio.to_thread(
            resolved_driver.type_text, req.text, req.press_enter
        )
        return await verify_after_action("type_text", req.settle_ms, detail)

    @app.post("/action/press-keys", dependencies=[Depends(require_auth)])
    async def press_keys(req: PressKeysRequest) -> ActionVerification:
        require_not_killed()
        try:
            detail = await asyncio.to_thread(resolved_driver.press_keys, req.keys)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return await verify_after_action("press_keys", req.settle_ms, detail)

    @app.post("/action/mouse", dependencies=[Depends(require_auth)])
    async def mouse_action(req: MouseActionRequest) -> ActionVerification:
        require_not_killed()
        try:
            detail = await asyncio.to_thread(resolved_driver.mouse_action, req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return await verify_after_action(f"mouse.{req.operation}", req.settle_ms, detail)

    @app.post("/wait-for-state", dependencies=[Depends(require_auth)])
    async def wait_for_state(req: WaitForStateRequest) -> dict[str, Any]:
        result = await asyncio.to_thread(
            resolved_driver.wait_for_state,
            window_title=req.window_title,
            element_name=req.element_name,
            timeout_sec=req.timeout_sec,
        )
        active = await asyncio.to_thread(resolved_driver.get_active_window)
        summary = await asyncio.to_thread(
            resolved_driver.get_ui_elements, None, 2, 15
        )
        return {
            "ok": bool(result.get("matched")),
            **result,
            "active_window": active.model_dump() if active else None,
            "ui_summary": [e.model_dump() for e in summary],
        }

    return app


def main() -> None:
    import uvicorn

    port = int(os.environ.get("DESKTOP_CONTROLLER_PORT", "8082"))
    app = create_controller_app(port=port)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
