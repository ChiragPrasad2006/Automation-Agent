"""Desktop automation drivers: real Windows UIA/Win32/PyAutoGUI and DryRun mock."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
import uuid
from abc import ABC, abstractmethod
from ctypes import wintypes
from pathlib import Path
from typing import Any

from desktop_controller.models import (
    MouseActionRequest,
    ScreenshotInfo,
    UiElement,
    WindowInfo,
)

logger = logging.getLogger(__name__)

MAX_UI_ELEMENTS = 120
DEFAULT_ARTIFACT_DIR = Path("data/artifacts")

_KEY_ALIASES: dict[str, str] = {
    "CONTROL": "ctrl",
    "CTRL": "ctrl",
    "LCTRL": "ctrlleft",
    "RCTRL": "ctrlright",
    "ALT": "alt",
    "LALT": "altleft",
    "RALT": "altright",
    "SHIFT": "shift",
    "WIN": "win",
    "WINDOWS": "win",
    "SUPER": "win",
    "RETURN": "enter",
    "ENTER": "enter",
    "ESCAPE": "esc",
    "ESC": "esc",
    "SPACEBAR": "space",
    "DEL": "delete",
    "PAGEUP": "pageup",
    "PAGEDOWN": "pagedown",
}


def is_dry_run_env() -> bool:
    """True when ``DESKTOP_DRY_RUN`` requests the in-memory mock driver."""
    return os.environ.get("DESKTOP_DRY_RUN", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _thumbnail_size(width: int, height: int, max_width: int = 320) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return (0, 0)
    if width <= max_width:
        return (width, height)
    scale = max_width / float(width)
    return (max_width, max(1, int(round(height * scale))))


def _normalize_key(key: str) -> str:
    cleaned = str(key or "").strip()
    upper = cleaned.upper()
    return _KEY_ALIASES.get(upper, cleaned.lower())


class DesktopDriver(ABC):
    """Abstract desktop control backend."""

    dry_run: bool = False

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]:
        """List visible top-level windows."""

    @abstractmethod
    def get_active_window(self) -> WindowInfo | None:
        """Return the currently focused top-level window, if any."""

    @abstractmethod
    def focus_window(self, title_contains: str) -> WindowInfo:
        """Bring a window matching ``title_contains`` to the foreground."""

    @abstractmethod
    def get_ui_elements(
        self,
        window_title: str | None = None,
        max_depth: int = 3,
        max_elements: int = 80,
    ) -> list[UiElement]:
        """Extract a pruned semantic UI element tree."""

    @abstractmethod
    def capture_screen(
        self,
        window_only: bool = False,
        artifact_dir: Path | str = DEFAULT_ARTIFACT_DIR,
    ) -> ScreenshotInfo:
        """Capture the screen or active window to a PNG artifact on disk."""

    @abstractmethod
    def click_element(
        self,
        *,
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        window_title: str | None = None,
    ) -> dict[str, Any]:
        """Invoke or click a semantic UI element."""

    @abstractmethod
    def type_text(self, text: str, press_enter: bool = False) -> dict[str, Any]:
        """Type text into the focused control."""

    @abstractmethod
    def press_keys(self, keys: list[str]) -> dict[str, Any]:
        """Press a single key or key chord."""

    @abstractmethod
    def mouse_action(self, request: MouseActionRequest) -> dict[str, Any]:
        """Perform a coordinate mouse operation (click, move, scroll, drag)."""

    def wait_for_state(
        self,
        *,
        window_title: str | None = None,
        element_name: str | None = None,
        timeout_sec: float = 5.0,
    ) -> dict[str, Any]:
        """Poll until the target window and/or element appears, or time out."""
        deadline = time.monotonic() + max(0.05, float(timeout_sec))
        target_win = (window_title or "").strip().lower()
        target_el = (element_name or "").strip().lower()
        start = time.monotonic()

        while True:
            active = self.get_active_window()
            windows = self.list_windows()
            win_matched = True
            matched_title = active.title if active else None

            if target_win:
                matched_win = next(
                    (w for w in windows if target_win in w.title.lower()),
                    None,
                )
                win_matched = matched_win is not None
                if matched_win is not None:
                    matched_title = matched_win.title

            el_matched = True
            if target_el:
                if target_win and not win_matched:
                    el_matched = False
                else:
                    elements = self.get_ui_elements(
                        window_title=matched_title if target_win else None,
                        max_depth=3,
                        max_elements=80,
                    )
                    el_matched = any(target_el in e.name.lower() for e in elements)

            if win_matched and el_matched:
                return {
                    "matched": True,
                    "elapsed_ms": int((time.monotonic() - start) * 1000),
                    "window_title": matched_title,
                }

            if time.monotonic() >= deadline:
                return {
                    "matched": False,
                    "elapsed_ms": int((time.monotonic() - start) * 1000),
                    "window_title": matched_title,
                }
            time.sleep(0.1)


class WindowsDesktopDriver(DesktopDriver):
    """Real Windows driver using Win32 ctypes, pywinauto UIA, PyAutoGUI and mss."""

    dry_run = False

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsDesktopDriver requires Windows")
        import pyautogui

        pyautogui.FAILSAFE = True

    @staticmethod
    def _user32() -> Any:
        return ctypes.windll.user32

    def _window_info(self, hwnd: int, foreground_hwnd: int) -> WindowInfo | None:
        user32 = self._user32()
        if not user32.IsWindowVisible(hwnd):
            return None
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return None
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return None

        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        rect = wintypes.RECT()
        bbox: list[int] | None = None
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            bbox = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

        return WindowInfo(
            hwnd=int(hwnd),
            title=title,
            class_name=cls_buf.value,
            process_id=int(pid.value),
            visible=True,
            enabled=bool(user32.IsWindowEnabled(hwnd)),
            active=int(hwnd) == int(foreground_hwnd),
            bbox=bbox,
        )

    def list_windows(self) -> list[WindowInfo]:
        user32 = self._user32()
        fg = int(user32.GetForegroundWindow() or 0)
        windows: list[WindowInfo] = []

        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd: int, _lparam: int) -> bool:
            info = self._window_info(int(hwnd), fg)
            if info is not None:
                windows.append(info)
            return True

        user32.EnumWindows(enum_proc(_callback), 0)
        return windows

    def get_active_window(self) -> WindowInfo | None:
        user32 = self._user32()
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return None
        return self._window_info(fg, fg)

    def focus_window(self, title_contains: str) -> WindowInfo:
        needle = title_contains.strip().lower()
        matches = [w for w in self.list_windows() if needle in w.title.lower()]
        if not matches:
            raise LookupError(f"No visible window matching {title_contains!r}")
        target = matches[0]
        user32 = self._user32()
        # SW_RESTORE (9) brings minimized windows back before SetForegroundWindow.
        if user32.IsIconic(target.hwnd):
            user32.ShowWindow(target.hwnd, 9)
        user32.SetForegroundWindow(target.hwnd)
        return self.get_active_window() or target.model_copy(update={"active": True})

    def _resolve_uia_window(self, window_title: str | None) -> Any:
        from pywinauto import Desktop

        desktop = Desktop(backend="uia")
        if window_title:
            needle = window_title.strip().lower()
            target = next(
                (w for w in self.list_windows() if needle in w.title.lower()),
                None,
            )
        else:
            target = self.get_active_window()
        if target is None:
            raise LookupError(
                f"No window found for UI tree ({window_title or 'active window'})"
            )
        return desktop.window(handle=target.hwnd)

    def get_ui_elements(
        self,
        window_title: str | None = None,
        max_depth: int = 3,
        max_elements: int = 80,
    ) -> list[UiElement]:
        limit = max(1, min(int(max_elements), MAX_UI_ELEMENTS))
        depth_cap = max(0, min(int(max_depth), 8))
        try:
            root = self._resolve_uia_window(window_title)
        except LookupError:
            return []

        results: list[UiElement] = []

        def _walk(ctrl: Any, depth: int) -> None:
            if len(results) >= limit or depth > depth_cap:
                return
            try:
                info = ctrl.element_info
                visible = bool(ctrl.is_visible())
                enabled = bool(ctrl.is_enabled())
                if not visible or not enabled:
                    return
                rect = ctrl.rectangle()
                bbox = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
                results.append(
                    UiElement(
                        name=str(getattr(info, "name", "") or ""),
                        control_type=str(getattr(info, "control_type", "") or ""),
                        automation_id=str(getattr(info, "automation_id", "") or ""),
                        bbox=bbox,
                        enabled=True,
                        depth=depth,
                    )
                )
            except Exception:  # noqa: BLE001 - transient COM/UIA wrapper errors
                return
            if depth == depth_cap or len(results) >= limit:
                return
            try:
                children = ctrl.children()
            except Exception:  # noqa: BLE001
                return
            for child in children:
                if len(results) >= limit:
                    break
                _walk(child, depth + 1)

        _walk(root.wrapper_object(), 0)
        return results

    def capture_screen(
        self,
        window_only: bool = False,
        artifact_dir: Path | str = DEFAULT_ARTIFACT_DIR,
    ) -> ScreenshotInfo:
        import mss
        from PIL import Image

        out_dir = Path(artifact_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        artifact_id = f"screen_{uuid.uuid4().hex[:12]}"
        out_path = out_dir / f"{artifact_id}.png"

        active = self.get_active_window()
        active_title = active.title if active else ""

        with mss.mss() as sct:
            region: dict[str, int] | None = None
            if window_only and active and active.bbox:
                left, top, right, bottom = active.bbox
                w = right - left
                h = bottom - top
                if w > 0 and h > 0:
                    region = {"left": left, "top": top, "width": w, "height": h}
            if region is None:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                region = dict(monitor)
            raw = sct.grab(region)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            img.save(out_path, format="PNG")
            width, height = img.size

        tw, th = _thumbnail_size(width, height)
        return ScreenshotInfo(
            artifact_id=artifact_id,
            path=str(out_path),
            width=width,
            height=height,
            active_window=active_title,
            thumbnail_width=tw,
            thumbnail_height=th,
        )

    def click_element(
        self,
        *,
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        window_title: str | None = None,
    ) -> dict[str, Any]:
        if not any([name, automation_id, control_type]):
            raise ValueError(
                "At least one of name, automation_id or control_type is required"
            )
        root = self._resolve_uia_window(window_title)
        criteria: dict[str, Any] = {}
        if name:
            criteria["title"] = name
        if automation_id:
            criteria["auto_id"] = automation_id
        if control_type:
            criteria["control_type"] = control_type

        from pywinauto.findwindows import ElementAmbiguousError, ElementNotFoundError

        try:
            target = root.child_window(**criteria).wrapper_object()
        except ElementNotFoundError as exc:
            raise LookupError(
                f"UI element not found (name={name!r}, automation_id={automation_id!r}, control_type={control_type!r})"
            ) from exc
        except ElementAmbiguousError as exc:
            raise ValueError(
                f"Multiple UI elements matched (name={name!r}, automation_id={automation_id!r}, control_type={control_type!r}); narrow the selector"
            ) from exc
        if not target.is_visible() or not target.is_enabled():
            raise RuntimeError("Target UI element is not visible and enabled")
        target.click_input()
        info = target.element_info
        return {
            "clicked": {
                "name": str(getattr(info, "name", "") or name or ""),
                "automation_id": str(
                    getattr(info, "automation_id", "") or automation_id or ""
                ),
                "control_type": str(
                    getattr(info, "control_type", "") or control_type or ""
                ),
            }
        }

    def type_text(self, text: str, press_enter: bool = False) -> dict[str, Any]:
        import pyautogui

        pyautogui.FAILSAFE = True
        pyautogui.write(text, interval=0.01)
        if press_enter:
            pyautogui.press("enter")
        return {"typed_length": len(text), "press_enter": press_enter}

    def press_keys(self, keys: list[str]) -> dict[str, Any]:
        import pyautogui

        pyautogui.FAILSAFE = True
        normalized = [_normalize_key(k) for k in keys if str(k).strip()]
        if not normalized:
            raise ValueError("keys must contain at least one key")
        if len(normalized) == 1:
            pyautogui.press(normalized[0])
        else:
            pyautogui.hotkey(*normalized)
        return {"keys": normalized}

    def mouse_action(self, request: MouseActionRequest) -> dict[str, Any]:
        import pyautogui

        pyautogui.FAILSAFE = True
        op = request.operation
        if op == "click":
            if request.x is None or request.y is None:
                raise ValueError("click requires x and y coordinates")
            pyautogui.click(
                x=request.x,
                y=request.y,
                clicks=request.clicks,
                button=request.button,
            )
            return {
                "operation": "click",
                "x": request.x,
                "y": request.y,
                "button": request.button,
                "clicks": request.clicks,
            }
        if op == "move":
            if request.x is None or request.y is None:
                raise ValueError("move requires x and y coordinates")
            pyautogui.moveTo(request.x, request.y)
            return {"operation": "move", "x": request.x, "y": request.y}
        if op == "scroll":
            delta = request.amount * 120
            if request.direction == "down":
                delta = -delta
            pyautogui.scroll(delta)
            return {
                "operation": "scroll",
                "direction": request.direction,
                "amount": request.amount,
            }
        if op == "drag":
            if (
                request.start_x is None
                or request.start_y is None
                or request.end_x is None
                or request.end_y is None
            ):
                raise ValueError("drag requires start_x, start_y, end_x and end_y")
            pyautogui.moveTo(request.start_x, request.start_y)
            pyautogui.dragTo(request.end_x, request.end_y, duration=0.2, button=request.button)
            return {
                "operation": "drag",
                "start": [request.start_x, request.start_y],
                "end": [request.end_x, request.end_y],
            }
        raise ValueError(f"Unsupported mouse operation: {op}")


class DryRunDesktopDriver(DesktopDriver):
    """Deterministic in-memory mock driver (never touches the real desktop)."""

    dry_run = True

    def __init__(self) -> None:
        self._windows: list[WindowInfo] = [
            WindowInfo(
                hwnd=1001,
                title="Notepad - Untitled",
                class_name="Notepad",
                process_id=4100,
                visible=True,
                enabled=True,
                active=True,
                bbox=[100, 100, 900, 700],
            ),
            WindowInfo(
                hwnd=1002,
                title="Calculator",
                class_name="ApplicationFrameWindow",
                process_id=4200,
                visible=True,
                enabled=True,
                active=False,
                bbox=[920, 100, 1280, 620],
            ),
        ]
        self._active_hwnd = 1001
        self._elements_by_hwnd: dict[int, list[UiElement]] = {
            1001: [
                UiElement(
                    name="Notepad - Untitled",
                    control_type="Window",
                    automation_id="MainWindow",
                    bbox=[100, 100, 900, 700],
                    enabled=True,
                    depth=0,
                ),
                UiElement(
                    name="File",
                    control_type="MenuItem",
                    automation_id="MenuFile",
                    bbox=[110, 130, 150, 155],
                    enabled=True,
                    depth=1,
                ),
                UiElement(
                    name="Save",
                    control_type="Button",
                    automation_id="BtnSave",
                    bbox=[160, 130, 210, 155],
                    enabled=True,
                    depth=1,
                ),
                UiElement(
                    name="Text Editor",
                    control_type="Edit",
                    automation_id="RichEditD2DPT",
                    bbox=[110, 165, 890, 685],
                    enabled=True,
                    depth=1,
                ),
            ],
            1002: [
                UiElement(
                    name="Calculator",
                    control_type="Window",
                    automation_id="NavView",
                    bbox=[920, 100, 1280, 620],
                    enabled=True,
                    depth=0,
                ),
                UiElement(
                    name="Equals",
                    control_type="Button",
                    automation_id="equalButton",
                    bbox=[1200, 540, 1265, 600],
                    enabled=True,
                    depth=1,
                ),
            ],
        }
        self.cursor: tuple[int, int] = (0, 0)
        self.typed_history: list[str] = []
        self.keys_history: list[list[str]] = []
        self.actions_log: list[dict[str, Any]] = []

    def list_windows(self) -> list[WindowInfo]:
        return [
            w.model_copy(update={"active": w.hwnd == self._active_hwnd})
            for w in self._windows
        ]

    def get_active_window(self) -> WindowInfo | None:
        return next((w for w in self.list_windows() if w.active), None)

    def focus_window(self, title_contains: str) -> WindowInfo:
        needle = title_contains.strip().lower()
        target = next((w for w in self._windows if needle in w.title.lower()), None)
        if target is None:
            raise LookupError(f"No window matching {title_contains!r}")
        self._active_hwnd = target.hwnd
        self.actions_log.append({"action": "focus_window", "hwnd": target.hwnd})
        return target.model_copy(update={"active": True})

    def get_ui_elements(
        self,
        window_title: str | None = None,
        max_depth: int = 3,
        max_elements: int = 80,
    ) -> list[UiElement]:
        limit = max(1, min(int(max_elements), MAX_UI_ELEMENTS))
        depth_cap = max(0, min(int(max_depth), 8))
        if window_title:
            needle = window_title.strip().lower()
            target = next((w for w in self._windows if needle in w.title.lower()), None)
            if target is None:
                return []
            hwnd = target.hwnd
        else:
            hwnd = self._active_hwnd
        elements = [
            e for e in self._elements_by_hwnd.get(hwnd, []) if e.depth <= depth_cap
        ]
        return elements[:limit]

    def capture_screen(
        self,
        window_only: bool = False,
        artifact_dir: Path | str = DEFAULT_ARTIFACT_DIR,
    ) -> ScreenshotInfo:
        from PIL import Image

        out_dir = Path(artifact_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        artifact_id = f"screen_{uuid.uuid4().hex[:12]}"
        out_path = out_dir / f"{artifact_id}.png"

        active = self.get_active_window()
        if window_only and active and active.bbox:
            width = max(1, active.bbox[2] - active.bbox[0])
            height = max(1, active.bbox[3] - active.bbox[1])
        else:
            width, height = 1280, 720

        Image.new("RGB", (width, height), color=(24, 28, 36)).save(out_path, format="PNG")
        tw, th = _thumbnail_size(width, height)
        return ScreenshotInfo(
            artifact_id=artifact_id,
            path=str(out_path),
            width=width,
            height=height,
            active_window=active.title if active else "",
            thumbnail_width=tw,
            thumbnail_height=th,
        )

    def click_element(
        self,
        *,
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        window_title: str | None = None,
    ) -> dict[str, Any]:
        if not any([name, automation_id, control_type]):
            raise ValueError(
                "At least one of name, automation_id or control_type is required"
            )
        elements = self.get_ui_elements(window_title=window_title, max_depth=8, max_elements=120)
        for el in elements:
            if name and name.lower() not in el.name.lower():
                continue
            if automation_id and automation_id != el.automation_id:
                continue
            if control_type and control_type.lower() != el.control_type.lower():
                continue
            record = {
                "clicked": {
                    "name": el.name,
                    "automation_id": el.automation_id,
                    "control_type": el.control_type,
                }
            }
            self.actions_log.append({"action": "click_element", **record})
            return record
        raise LookupError(
            f"UI element not found (name={name!r}, automation_id={automation_id!r}, control_type={control_type!r})"
        )

    def type_text(self, text: str, press_enter: bool = False) -> dict[str, Any]:
        self.typed_history.append(text)
        record = {"typed_length": len(text), "press_enter": press_enter, "text": text}
        self.actions_log.append({"action": "type_text", **record})
        return {"typed_length": len(text), "press_enter": press_enter}

    def press_keys(self, keys: list[str]) -> dict[str, Any]:
        normalized = [_normalize_key(k) for k in keys if str(k).strip()]
        if not normalized:
            raise ValueError("keys must contain at least one key")
        self.keys_history.append(normalized)
        self.actions_log.append({"action": "press_keys", "keys": normalized})
        return {"keys": normalized}

    def mouse_action(self, request: MouseActionRequest) -> dict[str, Any]:
        op = request.operation
        if op in {"click", "move"}:
            if request.x is None or request.y is None:
                raise ValueError(f"{op} requires x and y coordinates")
            self.cursor = (request.x, request.y)
            detail: dict[str, Any] = {"operation": op, "x": request.x, "y": request.y}
            if op == "click":
                detail["button"] = request.button
                detail["clicks"] = request.clicks
        elif op == "scroll":
            detail = {
                "operation": "scroll",
                "direction": request.direction,
                "amount": request.amount,
            }
        elif op == "drag":
            if (
                request.start_x is None
                or request.start_y is None
                or request.end_x is None
                or request.end_y is None
            ):
                raise ValueError("drag requires start_x, start_y, end_x and end_y")
            self.cursor = (request.end_x, request.end_y)
            detail = {
                "operation": "drag",
                "start": [request.start_x, request.start_y],
                "end": [request.end_x, request.end_y],
            }
        else:
            raise ValueError(f"Unsupported mouse operation: {op}")
        self.actions_log.append({"action": "mouse", **detail})
        return detail


def create_driver(*, dry_run: bool | None = None) -> DesktopDriver:
    """Instantiate the dry-run or live Windows driver."""
    use_dry = is_dry_run_env() if dry_run is None else bool(dry_run)
    if use_dry or sys.platform != "win32":
        return DryRunDesktopDriver()
    return WindowsDesktopDriver()
