"""Cookbook task lifecycle endpoints."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, ValidationError

from backend.automation.harness import Options, Text
from backend.providers.resource_scheduler import Priority, ResourceDeferred

router = APIRouter(prefix="/api/harness", tags=["harness"])


class InitGoal(Options):
    goal: Text
    project: str = Field(min_length=1)


async def _call(operation, *args, **kwargs):
    try:
        return await operation(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(422, "Invalid harness plan or stored task format") from exc
    except (ResourceDeferred, RuntimeError, OSError) as exc:
        raise HTTPException(
            503, "Harness unavailable. Check model configuration and resources."
        ) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/init")
async def init_goal(payload: InitGoal, request: Request):
    return await _call(request.app.state.harness.init_goal, **payload.model_dump())


@router.post("/{task_id}/step")
async def step(task_id: str, request: Request):
    return await _call(
        request.app.state.harness.run_next_task,
        task_id,
        priority=Priority.P1_INTERACTIVE,
    )


@router.post("/{task_id}/run-all")
async def run_all(task_id: str, request: Request):
    return await _call(
        request.app.state.harness.run_all,
        task_id,
        priority=Priority.P1_INTERACTIVE,
    )


@router.get("/{task_id}/status")
async def status(task_id: str, request: Request):
    return await _call(request.app.state.harness.status, task_id)
