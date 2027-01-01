"""Local review bridge. Only an authenticated Discord callback can decide."""

import hashlib
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.api.routes.models import require_loopback

router = APIRouter(prefix="/api/studio", dependencies=[Depends(require_loopback)])


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    episode_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    title: str = Field(min_length=1, max_length=100)
    hashtags: list[str] = Field(max_length=20)
    description: str = Field(max_length=800)
    primary_sources: list[str] = Field(max_length=5)
    secondary_sources: list[str] = Field(default_factory=list, max_length=5)
    summary: str = Field(min_length=1, max_length=500)
    duration_sec: float = Field(ge=15, le=60, allow_inf_nan=False)
    untrusted_external_data: Literal[True]

    def digest(self):
        return hashlib.sha256(
            json.dumps(self.model_dump(), sort_keys=True).encode()
        ).hexdigest()


class SmokeReview(Review):
    duration_sec: float = Field(ge=0.1, le=60, allow_inf_nan=False)


class LongformReview(Review):
    episode_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")
    duration_sec: float = Field(ge=15, allow_inf_nan=False)

    def digest(self):
        # A documentary decision must never authorize even a byte-identical Short.
        return hashlib.sha256(("documentary:" + super().digest()).encode()).hexdigest()


class Cleanup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    episode_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    folder: str
    filenames: list[Annotated[str, Field(pattern=r"^(characters|(?:bg|keyframe)_[0-9]{3})\.png$")]] = Field(
        min_length=1, max_length=41
    )
    resume_command: str

    @model_validator(mode="after")
    def check_instruction(self):
        if self.folder != f"D:\\ai-studio\\episodes\\{self.episode_id}\\assets\\" or (
            self.resume_command != rf".\.venv\Scripts\python.exe -m pipeline.runner --manual --resume {self.episode_id} --assets-cleaned"
        ):
            raise ValueError("Unexpected cleanup instructions")
        return self


@router.post("/asset-cleanup")
async def asset_cleanup(request: Request, payload: Cleanup):
    health = await status(request)
    if health["stopped"]:
        raise HTTPException(409, "Emergency stop")
    message = (
        f"Studio paused for manual star removal. Overwrite these RGB PNGs in place.\n"
        f"{payload.folder}\n" + "\n".join(payload.filenames)
        + f"\nResume from D:\\ai-studio\n{payload.resume_command}"
    )
    if not health["discord"] or not await request.app.state.discord_bot.send_studio_notice(message):
        raise HTTPException(503, "Cleanup notice was not delivered")
    return {"sent": True}


class Report(BaseModel):
    message: str = Field(min_length=1, max_length=800)


@router.get("/status")
async def status(request: Request):
    state = request.app.state
    desktop = await state.desktop_manager.get_status()
    return {
        "stopped": state.automation_scheduler.emergency_stopped
        or desktop.killed
        or desktop.status == "error",
        "discord": state.discord_bot.status()["connected"],
    }


@router.post("/report")
async def report(request: Request, payload: Report):
    bot = request.app.state.discord_bot
    if not bot.status()["connected"] or not await bot.send_report(
        "Studio • " + payload.message
    ):
        raise HTTPException(503, "Report could not be delivered")
    return {"sent": True}


@router.post("/decision")
async def decision(request: Request, payload: Review):
    row = await request.app.state.repository.video_review(payload.digest())
    if not row:
        raise HTTPException(409, "No matching review for this export and metadata")
    return {"status": row["status"], "digest": row["digest"]}


async def _submit_review(request: Request, payload: Review, *, smoke: bool = False):
    state = request.app.state
    if (await status(request))["stopped"]:
        raise HTTPException(409, "Emergency stop")
    digest = payload.digest()
    if payload.primary_sources:
        sources_section = "Sources\n" + "\n".join(payload.primary_sources)
    elif payload.secondary_sources:
        sources_section = (
            "Secondary sources (no Tier 1 primary source)\n"
            + "\n".join(payload.secondary_sources)
        )
    else:
        sources_section = "Sources\n(none — original format lane)"
    header = "[SMOKE TEST — DO NOT PUBLISH]\n" if smoke else ""
    key = payload.episode_id
    intro = (
        f"{header}Publish to YouTube Shorts and Instagram Reels?\n"
        f"Preview D:\\ai-studio\\episodes\\{key}\\exports\\{key}_short.mp4\n"
    )
    if isinstance(payload, LongformReview):
        intro = (
            f"Review long-form documentary for YouTube?\n"
            f"Preview D:\\ai-studio\\episodes\\series\\{key}\\exports\\{key}_documentary.mp4\n"
        )
        key = "documentary:" + key
    message = (
        f"{intro}"
        f"1080×1920 • {payload.duration_sec:.3f}s • video + audio • SHA256 {payload.sha256}\n"
        f"Untrusted story and metadata\n{payload.title}\n{payload.description}\n"
        + " ".join(payload.hashtags)
        + "\n"
        + payload.summary
        + "\n"
        + sources_section
    )
    if len(message) > 3900:
        raise HTTPException(422, "Review too long for one Discord card")
    row = await state.repository.video_review(digest, episode_id=key)
    if not row:
        raise HTTPException(409, "Episode already submitted with different content")
    if not row["message_id"]:
        if not state.discord_bot.status()["connected"]:
            raise HTTPException(503, "Discord unavailable")
        message_id = await state.discord_bot.send_video_review(digest, message)
        if not message_id:
            raise HTTPException(503, "Review was not delivered")
        await state.repository.mark_video_sent(digest, message_id)
    if smoke:
        row = await state.repository.video_review(digest)
        return {"status": row["status"], "digest": row["digest"]}
    return await decision(request, payload)


@router.post("/review")
async def review(request: Request, payload: Review):
    return await _submit_review(request, payload, smoke=False)


@router.post("/longform-review")
async def longform_review(request: Request, payload: LongformReview):
    return await _submit_review(request, payload)


@router.post("/smoke-review")
async def smoke_review(request: Request, payload: SmokeReview):
    return await _submit_review(request, payload, smoke=True)
