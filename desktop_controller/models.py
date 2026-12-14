"""Pydantic schemas for the isolated Windows desktop controller."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class WindowInfo(BaseModel):
    """Metadata for a top-level desktop window."""

    hwnd: int
    title: str
    class_name: str = ""
    process_id: int = 0
    visible: bool = True
    enabled: bool = True
    active: bool = False
    bbox: list[int] | None = None


class UiElement(BaseModel):
    """A pruned UI Automation element in the semantic tree."""

    name: str = ""
    control_type: str = ""
    automation_id: str = ""
    bbox: list[int] | None = None
    enabled: bool = True
    depth: int = 0


class ScreenshotInfo(BaseModel):
    """Metadata for a captured screen or window PNG artifact (no raw base64)."""

    artifact_id: str
    path: str
    width: int
    height: int
    active_window: str = ""
    thumbnail_width: int | None = None
    thumbnail_height: int | None = None


class ControllerStatus(BaseModel):
    """Live health and kill-switch status of the desktop controller."""

    running: bool = True
    killed: bool = False
    dry_run: bool = False
    pid: int = 0
    port: int = 8082
    hotkey_active: bool = False
    kill_reason: str = ""


class FocusWindowRequest(BaseModel):
    title_contains: str = Field(min_length=1)
    settle_ms: int = Field(default=250, ge=0, le=5000)


class ClickElementRequest(BaseModel):
    name: str | None = None
    automation_id: str | None = None
    control_type: str | None = None
    window_title: str | None = None
    settle_ms: int = Field(default=250, ge=0, le=5000)


class TypeTextRequest(BaseModel):
    text: str = Field(min_length=1)
    press_enter: bool = False
    settle_ms: int = Field(default=250, ge=0, le=5000)


class PressKeysRequest(BaseModel):
    keys: list[str] = Field(min_length=1)
    settle_ms: int = Field(default=250, ge=0, le=5000)


class MouseActionRequest(BaseModel):
    operation: Literal["click", "move", "scroll", "drag"]
    x: int | None = None
    y: int | None = None
    button: Literal["left", "right", "middle"] = "left"
    clicks: int = Field(default=1, ge=1, le=5)
    direction: Literal["up", "down"] = "down"
    amount: int = Field(default=3, ge=1, le=50)
    start_x: int | None = None
    start_y: int | None = None
    end_x: int | None = None
    end_y: int | None = None
    settle_ms: int = Field(default=250, ge=0, le=5000)


class ScreenshotRequest(BaseModel):
    window_only: bool = False


class WaitForStateRequest(BaseModel):
    window_title: str | None = None
    element_name: str | None = None
    timeout_sec: float = Field(default=5.0, gt=0.0, le=60.0)


class ActionVerification(BaseModel):
    """Post-action verification snapshot returned after every mutating action."""

    ok: bool = True
    action: str
    active_window: WindowInfo | None = None
    ui_summary: list[UiElement] = Field(default_factory=list)
    screenshot_artifact: ScreenshotInfo | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
