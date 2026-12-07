"""Structured WebSocket event stream for a session."""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.core.events import EventBus
from backend.core.state import utc_now

logger = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/ws/sessions/{session_id}")
async def session_events(websocket: WebSocket, session_id: str) -> None:
    """Stream structured agent events for one session."""
    await websocket.accept()
    bus: EventBus = websocket.app.state.event_bus
    queue = bus.subscribe(session_id)
    try:
        await websocket.send_json(
            {
                "type": "ws.connected",
                "run_id": "",
                "timestamp": "",
                "payload": {"session_id": session_id},
            }
        )
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=20.0)
            except asyncio.TimeoutError:
                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "ws.ping",
                            "run_id": "",
                            "timestamp": utc_now(),
                            "payload": {},
                        }
                    )
                )
                continue
            await websocket.send_text(json.dumps(event.to_wire()))
    except WebSocketDisconnect:
        logger.info("WebSocket disconnected for session %s", session_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("WebSocket error for session %s: %s", session_id, exc)
    finally:
        bus.unsubscribe(session_id, queue)
        try:
            await websocket.close()
        except RuntimeError:
            pass
