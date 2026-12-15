"""Shared dependency accessors for the API layer."""

from __future__ import annotations

from fastapi import HTTPException, Request

from backend.automation.scheduler import AutomationScheduler
from backend.config import Settings
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.desktop.manager import DesktopControllerManager
from backend.mcp.manager import McpManager
from backend.memory.manager import ProjectMemoryManager
from backend.providers.gateway import ModelGateway, ProviderRouter, VramTelemetry
from backend.providers.llama_manager import LlamaServerManager
from backend.security.secrets import WindowsSecretStore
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


def get_mcp_manager(request: Request) -> McpManager:
    """The MCP lifecycle manager of the running backend."""
    manager = getattr(request.app.state, "mcp_manager", None)
    if manager is None:
        raise HTTPException(
            status_code=503, detail="The MCP subsystem is not initialised"
        )
    return manager


def get_desktop_manager(request: Request) -> DesktopControllerManager:
    """The supervised desktop controller manager of the running backend."""
    manager = getattr(request.app.state, "desktop_manager", None)
    if manager is None:
        raise HTTPException(
            status_code=503, detail="The desktop controller subsystem is not initialised"
        )
    return manager


def get_automation_scheduler(request: Request) -> AutomationScheduler:
    """The automation scheduler of the running backend."""
    scheduler = getattr(request.app.state, "automation_scheduler", None)
    if scheduler is None:
        raise HTTPException(
            status_code=503, detail="The automation subsystem is not initialised"
        )
    return scheduler


def get_memory_manager(request: Request) -> ProjectMemoryManager:
    """The durable project memory of the running backend."""
    manager = getattr(request.app.state, "memory_manager", None)
    if manager is None:
        raise HTTPException(
            status_code=503, detail="The project memory is not initialised"
        )
    return manager


def get_secret_store(request: Request) -> WindowsSecretStore:
    """The DPAPI secret vault of the running backend."""
    store = getattr(request.app.state, "secret_store", None)
    if store is None:
        raise HTTPException(
            status_code=503, detail="The secret vault is not initialised"
        )
    return store
