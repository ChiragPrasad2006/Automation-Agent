"""Shared dependency accessors for the API layer."""

from __future__ import annotations

from fastapi import Request

from backend.config import Settings
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.providers.gateway import ModelGateway, ProviderRouter, VramTelemetry
from backend.providers.llama_manager import LlamaServerManager
from backend.skills.manager import SkillManager
from backend.skills.manager import get_skill_manager as get_default_skill_manager
from backend.storage.repository import Repository
from backend.tools.registry import ToolRegistry


def get_repository(request: Request) -> Repository:
    return request.app.state.repository


def get_orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


def get_gateway(request: Request) -> ModelGateway:
    return request.app.state.gateway


def get_router(request: Request) -> ProviderRouter:
    return request.app.state.router


def get_registry(request: Request) -> ToolRegistry:
    return request.app.state.registry


def get_event_bus(request: Request) -> EventBus:
    return request.app.state.event_bus


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_llama_manager(request: Request) -> LlamaServerManager:
    return request.app.state.llama_manager


def get_vram(request: Request) -> VramTelemetry:
    return request.app.state.vram


def get_skill_manager(request: Request) -> SkillManager:
    manager = getattr(request.app.state, "skill_manager", None)
    if manager is None:
        manager = get_default_skill_manager()
        request.app.state.skill_manager = manager
    return manager
