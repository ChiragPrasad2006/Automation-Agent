"""Atomic emergency kill-switch and optional Win32 Ctrl+Alt+F12 hotkey listener."""

from __future__ import annotations

import logging
import sys
import threading
from typing import Callable

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# Win32 RegisterHotKey constants
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_NOREPEAT = 0x4000
_VK_F12 = 0x7B
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_HOTKEY_ID = 0xD512


class EmergencyStoppedError(RuntimeError):
    """Raised before any mutating action while the kill switch is active."""


class KillSwitch:
    """Thread-safe emergency stop flag with optional Ctrl+Alt+F12 global hotkey."""

    def __init__(self, *, on_trip: Callable[[str], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._killed = False
        self._reason = ""
        self._on_trip = on_trip
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._hotkey_active = False
        self._ready_event = threading.Event()

    @property
    def killed(self) -> bool:
        with self._lock:
            return self._killed

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    @property
    def hotkey_active(self) -> bool:
        with self._lock:
            return self._hotkey_active

    def trip(self, reason: str = "Emergency stop activated") -> None:
        """Engage the kill switch immediately."""
        with self._lock:
            self._killed = True
            self._reason = str(reason or "Emergency stop activated")
            callback = self._on_trip
        logger.warning("Desktop kill switch tripped: %s", self._reason)
        if callback is not None:
            try:
                callback(self._reason)
            except Exception:  # noqa: BLE001 - trip must never fail
                logger.exception("Kill-switch callback failed")

    def reset(self) -> None:
        """Clear the kill switch so desktop actions may resume."""
        with self._lock:
            self._killed = False
            self._reason = ""
        logger.info("Desktop kill switch reset")

    def check(self) -> None:
        """Raise :class:`EmergencyStoppedError` if the kill switch is active."""
        with self._lock:
            if self._killed:
                raise EmergencyStoppedError(
                    self._reason or "Desktop controller is emergency-stopped"
                )

    def start_hotkey_listener(self, *, enabled: bool = True) -> bool:
        """Start the background Ctrl+Alt+F12 hotkey listener on Windows.

        Fails gracefully (returns ``False``) on non-Windows hosts or headless
        sessions where ``RegisterHotKey`` is unavailable.
        """
        if not enabled or not IS_WINDOWS:
            return False
        if self._thread is not None and self._thread.is_alive():
            return self.hotkey_active

        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._run_hotkey_loop,
            name="desktop-kill-hotkey",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=1.5)
        return self.hotkey_active

    def stop_hotkey_listener(self) -> None:
        """Stop the background hotkey thread cleanly."""
        thread = self._thread
        tid = self._thread_id
        if thread is None:
            return
        if IS_WINDOWS and tid:
            try:
                import ctypes

                ctypes.windll.user32.PostThreadMessageW(tid, _WM_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = 0
        with self._lock:
            self._hotkey_active = False

    def _run_hotkey_loop(self) -> None:  # pragma: no cover - Win32 message pump
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())

        registered = bool(
            user32.RegisterHotKey(
                None,
                _HOTKEY_ID,
                _MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT,
                _VK_F12,
            )
        )
        if not registered:
            # Retry without MOD_NOREPEAT for older Windows/RDP hooks.
            registered = bool(
                user32.RegisterHotKey(
                    None,
                    _HOTKEY_ID,
                    _MOD_CONTROL | _MOD_ALT,
                    _VK_F12,
                )
            )
        with self._lock:
            self._hotkey_active = registered
        self._ready_event.set()
        if not registered:
            logger.debug("Could not register Ctrl+Alt+F12 global hotkey; continuing without it")
            return

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == _WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                    self.trip("Global emergency hotkey Ctrl+Alt+F12 pressed")
        finally:
            try:
                user32.UnregisterHotKey(None, _HOTKEY_ID)
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._hotkey_active = False
