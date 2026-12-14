"""Unified Windows desktop control tools (Phase 5).

Registers 13 ``desktop.*`` tools under capability pack ``PACK_DESKTOP``:

* Tier 0 (Read / Auto): ``desktop.list_windows``, ``desktop.get_active_window``,
  ``desktop.get_ui_elements``, ``desktop.capture_screen``, ``desktop.wait_for_state``
* Tier 2 (Execute / Approval): ``desktop.focus_window``,
  ``desktop.click_element``, ``desktop.type_text``, ``desktop.press_keys``,
  ``desktop.click_mouse``, ``desktop.move_mouse``, ``desktop.scroll_mouse``,
  ``desktop.drag_mouse``
"""

from __future__ import annotations

from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from backend.desktop.client import DesktopClient, DesktopClientError
from backend.desktop.manager import DesktopControllerManager
from backend.security.policy import TIER_EXECUTE, TIER_READ
from backend.tools.context import ExecutionContext
from backend.tools.packs import PACK_DESKTOP, register_desktop_pack
from backend.tools.registry import TIER_APPROVAL, TIER_AUTO, ToolRegistry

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


class EmptyDesktopArgs(BaseModel):
    """No arguments."""


class GetUiElementsArgs(BaseModel):
    window_title: str | None = Field(
        default=None, description="Substring of target window title (defaults to active window)"
    )
    max_depth: int = Field(default=3, ge=0, le=8)
    max_elements: int = Field(default=80, ge=1, le=120)


class CaptureScreenArgs(BaseModel):
    window_only: bool = Field(
        default=False, description="Capture only the active window bounds instead of full screen"
    )


class WaitForStateArgs(BaseModel):
    window_title: str | None = Field(default=None)
    element_name: str | None = Field(default=None)
    timeout_sec: float = Field(default=5.0, gt=0.0, le=60.0)


class FocusWindowArgs(BaseModel):
    title_contains: str = Field(min_length=1, description="Substring of window title to focus")


class ClickElementArgs(BaseModel):
    name: str | None = Field(default=None)
    automation_id: str | None = Field(default=None)
    control_type: str | None = Field(default=None)
    window_title: str | None = Field(default=None)


class TypeTextArgs(BaseModel):
    text: str = Field(min_length=1)
    press_enter: bool = Field(default=False)


class PressKeysArgs(BaseModel):
    keys: list[str] = Field(min_length=1, description="Key names or chord, e.g. ['CTRL', 'S']")


class ClickMouseArgs(BaseModel):
    x: int
    y: int
    button: Literal["left", "right", "middle"] = "left"
    clicks: int = Field(default=1, ge=1, le=5)


class MoveMouseArgs(BaseModel):
    x: int
    y: int


class ScrollMouseArgs(BaseModel):
    direction: Literal["up", "down"]
    amount: int = Field(default=3, ge=1, le=50)


class DragMouseArgs(BaseModel):
    start_x: int
    start_y: int
    end_x: int
    end_y: int


def _track_run(manager: DesktopControllerManager | None, context: ExecutionContext | None) -> None:
    if manager is not None and context is not None and context.run_id:
        manager.track_run(context.run_id)


def _gate_error(status: Any) -> dict[str, Any]:
    state_name = getattr(status, "status", "stopped")
    if getattr(status, "killed", False) or state_name == "killed":
        return {
            "error": (
                "Desktop emergency kill-switch is active; reset the kill-switch "
                "before invoking desktop actions."
            ),
            "desktop_status": status.to_dict() if hasattr(status, "to_dict") else {},
        }
    return {
        "error": (
            f"Desktop controller is {state_name}. Start the desktop controller "
            "from the Header bar or /api/desktop/start before calling desktop tools."
        ),
        "desktop_status": status.to_dict() if hasattr(status, "to_dict") else {},
    }


async def _require_ready_client(
    manager: DesktopControllerManager | None,
    context: ExecutionContext | None,
) -> tuple[DesktopClient | None, dict[str, Any] | None]:
    _track_run(manager, context)
    if manager is None:
        return None, {"error": "DesktopControllerManager is not configured"}
    status = await manager.get_status()
    if status.killed or status.status == "killed":
        return None, _gate_error(status)
    client = manager.client
    if not status.running or client is None:
        return None, _gate_error(status)
    return client, None


async def _call_ipc(fn: Callable[[], Any]) -> dict[str, Any]:
    try:
        return await fn()
    except DesktopClientError as exc:
        return {
            "error": str(exc),
            "killed": exc.killed,
            "status_code": exc.status_code,
        }


def register_desktop_tools(
    registry: ToolRegistry,
    *,
    manager: DesktopControllerManager | None = None,
    publish_pack: bool = False,
) -> ToolRegistry:
    """Register all 13 Phase 5 desktop tools under ``PACK_DESKTOP``."""
    if publish_pack:
        register_desktop_pack(available=True)

    # ------------------------------------------------------- Tier 0: Read/Inspect
    async def list_windows(context: ExecutionContext | None = None) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(client.list_windows)

    async def get_active_window(context: ExecutionContext | None = None) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(client.get_active_window)

    async def get_ui_elements(
        window_title: str | None = None,
        max_depth: int = 3,
        max_elements: int = 80,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.get_ui_elements(
                window_title=window_title,
                max_depth=max_depth,
                max_elements=max_elements,
            )
        )

    async def capture_screen(
        window_only: bool = False,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(lambda: client.capture_screen(window_only=window_only))

    async def wait_for_state(
        window_title: str | None = None,
        element_name: str | None = None,
        timeout_sec: float = 5.0,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.wait_for_state(
                window_title=window_title,
                element_name=element_name,
                timeout_sec=timeout_sec,
            )
        )

    # ----------------------------------------------------- Tier 2: Actions + Previews
    async def focus_window(
        title_contains: str,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(lambda: client.focus_window(title_contains))

    def preview_focus_window(
        title_contains: str,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "focus_window",
            "target_window": title_contains,
        }

    async def click_element(
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        window_title: str | None = None,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.click_element(
                name=name,
                automation_id=automation_id,
                control_type=control_type,
                window_title=window_title,
            )
        )

    def preview_click_element(
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        window_title: str | None = None,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        selector = {
            k: v
            for k, v in (
                ("name", name),
                ("automation_id", automation_id),
                ("control_type", control_type),
            )
            if v
        }
        return {
            "kind": "desktop",
            "action": "click_element",
            "target_window": window_title or "(active window)",
            "selector": selector,
        }

    async def type_text(
        text: str,
        press_enter: bool = False,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.type_text(text=text, press_enter=press_enter)
        )

    def preview_type_text(
        text: str,
        press_enter: bool = False,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "type_text",
            "target_window": "(active window)",
            "text": text,
            "press_enter": press_enter,
        }

    async def press_keys(
        keys: list[str],
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(lambda: client.press_keys(keys=keys))

    def preview_press_keys(
        keys: list[str],
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "press_keys",
            "target_window": "(active window)",
            "keys": list(keys),
        }

    async def click_mouse(
        x: int,
        y: int,
        button: Literal["left", "right", "middle"] = "left",
        clicks: int = 1,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.mouse_action(
                {
                    "operation": "click",
                    "x": x,
                    "y": y,
                    "button": button,
                    "clicks": clicks,
                }
            )
        )

    def preview_click_mouse(
        x: int,
        y: int,
        button: Literal["left", "right", "middle"] = "left",
        clicks: int = 1,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "click_mouse",
            "target_window": "(active window)",
            "coordinates": {"x": x, "y": y},
            "button": button,
            "clicks": clicks,
        }

    async def move_mouse(
        x: int,
        y: int,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.mouse_action({"operation": "move", "x": x, "y": y})
        )

    def preview_move_mouse(
        x: int,
        y: int,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "move_mouse",
            "target_window": "(active window)",
            "coordinates": {"x": x, "y": y},
        }

    async def scroll_mouse(
        direction: Literal["up", "down"],
        amount: int = 3,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.mouse_action(
                {"operation": "scroll", "direction": direction, "amount": amount}
            )
        )

    def preview_scroll_mouse(
        direction: Literal["up", "down"],
        amount: int = 3,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "scroll_mouse",
            "target_window": "(active window)",
            "direction": direction,
            "amount": amount,
        }

    async def drag_mouse(
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        client, err = await _require_ready_client(manager, context)
        if err:
            return err
        assert client is not None
        return await _call_ipc(
            lambda: client.mouse_action(
                {
                    "operation": "drag",
                    "start_x": start_x,
                    "start_y": start_y,
                    "end_x": end_x,
                    "end_y": end_y,
                }
            )
        )

    def preview_drag_mouse(
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        context: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        _track_run(manager, context)
        return {
            "kind": "desktop",
            "action": "drag_mouse",
            "target_window": "(active window)",
            "coordinates": {
                "start_x": start_x,
                "start_y": start_y,
                "end_x": end_x,
                "end_y": end_y,
            },
        }

    # Registrations -------------------------------------------------------
    read_specs = [
        (
            "desktop.list_windows",
            "List visible top-level desktop windows with hwnd, title, bounds and active status.",
            EmptyDesktopArgs,
            list_windows,
        ),
        (
            "desktop.get_active_window",
            "Return metadata for the currently focused desktop window.",
            EmptyDesktopArgs,
            get_active_window,
        ),
        (
            "desktop.get_ui_elements",
            "Inspect the pruned semantic UI Automation element tree of a window.",
            GetUiElementsArgs,
            get_ui_elements,
        ),
        (
            "desktop.capture_screen",
            "Capture a PNG screenshot artifact of the screen or active window.",
            CaptureScreenArgs,
            capture_screen,
        ),
        (
            "desktop.wait_for_state",
            "Wait until a target window or UI element appears, or return after timeout.",
            WaitForStateArgs,
            wait_for_state,
        ),
    ]
    for name, desc, model, handler in read_specs:
        registry.register(
            name=name,
            description=desc,
            args_model=model,
            handler=handler,
            tier=TIER_AUTO,
            permission_tier=TIER_READ,
            tags=["desktop", "read"],
            pack=PACK_DESKTOP,
        )

    action_specs = [
        (
            "desktop.focus_window",
            "Focus a visible window whose title contains the given substring.",
            FocusWindowArgs,
            focus_window,
            preview_focus_window,
        ),
        (
            "desktop.click_element",
            "Click a UI element semantically by name, automation_id or control_type.",
            ClickElementArgs,
            click_element,
            preview_click_element,
        ),
        (
            "desktop.type_text",
            "Type text into the active desktop control, optionally pressing Enter.",
            TypeTextArgs,
            type_text,
            preview_type_text,
        ),
        (
            "desktop.press_keys",
            "Press a key or key chord such as ['CTRL', 'S'] on the active window.",
            PressKeysArgs,
            press_keys,
            preview_press_keys,
        ),
        (
            "desktop.click_mouse",
            "Click the mouse at screen coordinates (x, y).",
            ClickMouseArgs,
            click_mouse,
            preview_click_mouse,
        ),
        (
            "desktop.move_mouse",
            "Move the mouse cursor to screen coordinates (x, y).",
            MoveMouseArgs,
            move_mouse,
            preview_move_mouse,
        ),
        (
            "desktop.scroll_mouse",
            "Scroll the mouse wheel up or down.",
            ScrollMouseArgs,
            scroll_mouse,
            preview_scroll_mouse,
        ),
        (
            "desktop.drag_mouse",
            "Drag the mouse from (start_x, start_y) to (end_x, end_y).",
            DragMouseArgs,
            drag_mouse,
            preview_drag_mouse,
        ),
    ]
    for name, desc, model, handler, preview in action_specs:
        registry.register(
            name=name,
            description=desc,
            args_model=model,
            handler=handler,
            tier=TIER_APPROVAL,
            permission_tier=TIER_EXECUTE,
            preview=preview,
            tags=["desktop", "action"],
            pack=PACK_DESKTOP,
        )

    return registry
