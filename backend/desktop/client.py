"""Async httpx IPC client for the isolated desktop_controller process."""

from __future__ import annotations

from typing import Any

import httpx


class DesktopClientError(RuntimeError):
    """Raised when the desktop controller rejects or fails an IPC call."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        killed: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.killed = killed


class DesktopClient:
    """Thin async HTTP client using a per-boot bearer token and strict timeouts."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        auth: bool = True,
    ) -> dict[str, Any]:
        headers = self._headers() if auth else {}
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=timeout or self._timeout,
            ) as client:
                response = await client.request(
                    method,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise DesktopClientError(f"Desktop controller IPC error: {exc}") from exc

        if response.status_code >= 400:
            detail = f"{response.status_code} {response.reason_phrase}"
            try:
                body = response.json()
                if isinstance(body, dict) and body.get("detail"):
                    detail = str(body["detail"])
            except Exception:  # noqa: BLE001
                pass
            raise DesktopClientError(
                detail,
                status_code=response.status_code,
                killed=(response.status_code == 423),
            )
        return response.json()

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/health", auth=False, timeout=3.0)

    async def status(self) -> dict[str, Any]:
        return await self._request("GET", "/status")

    async def emergency_stop(self) -> dict[str, Any]:
        return await self._request("POST", "/emergency-stop")

    async def reset_kill_switch(self) -> dict[str, Any]:
        return await self._request("POST", "/reset-kill-switch")

    async def list_windows(self) -> dict[str, Any]:
        return await self._request("GET", "/windows")

    async def get_active_window(self) -> dict[str, Any]:
        return await self._request("GET", "/windows/active")

    async def focus_window(self, title_contains: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/windows/focus",
            json={"title_contains": title_contains},
        )

    async def get_ui_elements(
        self,
        *,
        window_title: str | None = None,
        max_depth: int = 3,
        max_elements: int = 80,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "max_depth": max_depth,
            "max_elements": max_elements,
        }
        if window_title:
            params["window_title"] = window_title
        return await self._request("GET", "/ui-tree", params=params)

    async def capture_screen(self, *, window_only: bool = False) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/screenshot",
            json={"window_only": window_only},
            timeout=15.0,
        )

    async def click_element(
        self,
        *,
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        window_title: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/action/click-element",
            json={
                "name": name,
                "automation_id": automation_id,
                "control_type": control_type,
                "window_title": window_title,
            },
        )

    async def type_text(self, *, text: str, press_enter: bool = False) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/action/type-text",
            json={"text": text, "press_enter": press_enter},
        )

    async def press_keys(self, *, keys: list[str]) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/action/press-keys",
            json={"keys": keys},
        )

    async def mouse_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/action/mouse", json=payload)

    async def wait_for_state(
        self,
        *,
        window_title: str | None = None,
        element_name: str | None = None,
        timeout_sec: float = 5.0,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/wait-for-state",
            json={
                "window_title": window_title,
                "element_name": element_name,
                "timeout_sec": timeout_sec,
            },
            timeout=max(10.0, float(timeout_sec) + 5.0),
        )
