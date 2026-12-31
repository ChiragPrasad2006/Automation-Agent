"""Operator endpoints shared with the terminal client."""

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api", tags=["operator"])


@router.get("/operator/status")
async def status(request: Request):
    return await request.app.state.operator.status()


@router.get("/operator/approvals")
async def approvals(request: Request):
    return await request.app.state.operator.approvals()


@router.post("/operator/kill")
async def kill(request: Request):
    return await request.app.state.operator.kill()


@router.get("/integrations/discord/status")
async def discord_status(request: Request):
    return request.app.state.discord_bot.status()
