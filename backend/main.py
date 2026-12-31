"""FastAPI entrypoint for the local-first AI agent platform.

Bound strictly to 127.0.0.1 — never 0.0.0.0.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, AsyncIterator

# Allow direct invocation (`python backend/main.py`) from the repo root.
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api.routes import harness, health, models, operator_controls, projects, runs, sessions
from backend.api.routes import agents as agents_routes
from backend.api.routes import context as context_routes
from backend.api.routes import desktop as desktop_routes
from backend.api.routes import automations as automations_routes
from backend.api.routes import mcp as mcp_routes
from backend.api.routes import memory as memory_routes
from backend.api.routes import research as research_routes
from backend.api.routes import settings as settings_routes
from backend.api.routes import studio
from backend.api.routes import skills as skills_routes
from backend.api.ws import router as ws_router
from backend.automation.harness import CookbookHarness
from backend.automation.scheduler import AutomationScheduler
from backend.automation.worker import AutomationWorker
from backend.config import Settings, get_profiles, get_settings, load_profiles
from backend.core.events import EventBus
from backend.core.orchestrator import Orchestrator
from backend.desktop.manager import DesktopControllerManager
from backend.mcp.manager import McpManager
from backend.integrations.discord_bot import DiscordBot
from backend.memory.manager import ProjectMemoryManager
from backend.operator_service import OperatorService
from backend.providers.gateway import ModelGateway, ProviderRouter, VramTelemetry
from backend.providers.llama_manager import LlamaServerManager
from backend.providers.privacy import SecretRedactor
from backend.providers.resource_scheduler import ResourceScheduler, build_free_vram_probe
from backend.security.policy import PermissionManager
from backend.security.secrets import WindowsSecretStore
from backend.skills.manager import get_skill_manager
from backend.storage.db import init_db
from backend.storage.repository import Repository
from backend.telemetry.recorder import TelemetryRecorder
from backend.tools.automation_tools import register_automation_tools
from backend.tools.builtin_phase1 import register_builtin_tools
from backend.tools.code_intel import register_code_intel_tools
from backend.tools.desktop_tools import register_desktop_tools
from backend.tools.discovery import register_discovery_tools
from backend.tools.memory_tools import register_memory_tools
from backend.tools.packs import register_automation_pack
from backend.tools.phase2 import register_phase2_tools
from backend.tools.research_tools import ResearchTools, register_research_tools
from backend.tools.registry import ToolRegistry
from backend.tools.web_tools import register_web_tools

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI application with all Phase 1 wiring."""
    resolved = settings or get_settings()
    profiles = load_profiles(resolved) if settings is not None else get_profiles()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db_path = resolved.resolved_db_path()
        await init_db(db_path)
        logger.info("SQLite ready at %s", db_path)

        repository = Repository(str(db_path))
        event_bus = EventBus()
        vram = VramTelemetry()
        redactor = SecretRedactor()
        redactor.register_secrets([
            resolved.discord_bot_token, resolved.openrouter_api_key, resolved.exa_api_key, resolved.tavily_api_key,
        ])
        # Phase 7 — the DPAPI secret vault.  It is bound to the current
        # Windows user, so the file is useless to any other account.
        secret_store = WindowsSecretStore(db_path.parent / "secrets.dpapi.json")
        # Phase 6 — the priority resource scheduler.  Local inference takes
        # a GPU slot, background jobs wait behind interactive requests and
        # the VRAM guard defers them when the card is short on memory.
        resource_scheduler = ResourceScheduler(
            vram_threshold_mb=resolved.background_vram_threshold_mb,
            free_vram_probe=build_free_vram_probe(vram),
        )
        llama_manager = LlamaServerManager(log_dir=db_path.parent / "logs", resources=resource_scheduler)
        router = ProviderRouter(
            profiles, llama_manager, redactor, secret_store=secret_store
        )
        gateway = ModelGateway(
            profiles,
            router,
            breaker_threshold=resolved.circuit_breaker_threshold,
            breaker_cooldown=resolved.circuit_breaker_cooldown,
            resource_scheduler=resource_scheduler,
        )

        registry = ToolRegistry()
        register_builtin_tools(
            registry,
            profiles=profiles,
            vram_provider=vram,
            llama_status=lambda: asdict(llama_manager.status),
        )
        register_phase2_tools(registry)
        register_discovery_tools(registry)
        # Phase 7 — the durable project memory.
        memory_manager = ProjectMemoryManager(repository)
        register_memory_tools(registry, manager=memory_manager)
        # Phase 8 — native web search/fetch (PACK_WEB) & Tree-sitter code intel (PACK_CORE).
        register_web_tools(registry, cache_db_path=db_path.parent / "web_cache.db")
        register_code_intel_tools(registry)
        research_tools = ResearchTools(
            resolved, secret_store, redactor, db_path.parent / "artifacts"
        )
        register_research_tools(registry, research_tools)
        # Phase 7 — the per-run telemetry.
        telemetry_recorder = TelemetryRecorder(repository)

        desktop_manager = DesktopControllerManager(
            event_bus=event_bus,
            port=resolved.desktop_port,
            dry_run=True if resolved.desktop_dry_run else None,
            log_dir=db_path.parent / "logs",
            artifact_dir=db_path.parent / "artifacts",
        )
        register_desktop_tools(registry, manager=desktop_manager)

        skill_manager = get_skill_manager()
        skill_manager.repository = repository

        # Phase 4 — the MCP lifecycle manager.  Every discovered MCP tool is
        # registered in the same registry the native tools use, so the
        # orchestrator's core loop does not change at all.
        mcp_manager = McpManager(
            registry,
            repository=repository,
            event_bus=event_bus,
            config_path=resolved.resolved_mcp_config_path(),
            secret_store=secret_store,
        )

        orchestrator = Orchestrator(
            gateway=gateway,
            registry=registry,
            repository=repository,
            event_bus=event_bus,
            max_steps=resolved.max_steps,
            default_profile_id=resolved.default_profile,
            permission_manager=PermissionManager(),
            skill_manager=skill_manager,
            redactor=redactor,
            resource_scheduler=resource_scheduler,
            memory_manager=memory_manager,
            telemetry_recorder=telemetry_recorder,
            vram_provider=vram.snapshot,
        )
        desktop_manager.attach_orchestrator(orchestrator)

        # Phase 6 — the persistent automation subsystem.  The scheduler is
        # hydrated from SQLite on boot, so a restart never loses a job.
        automation_worker = AutomationWorker(
            orchestrator=orchestrator,
            repository=repository,
            artifact_dir=db_path.parent / "artifacts",
        )
        automation_scheduler = AutomationScheduler(
            repository=repository,
            worker=automation_worker,
            event_bus=event_bus,
        )
        orchestrator.automation_scheduler = automation_scheduler
        # Phase 7 — the post-resume hook: the worker syncs the parent
        # ``automation_runs`` row when a paused background run resumes.
        orchestrator.automation_worker = automation_worker
        register_automation_pack(available=True)
        register_automation_tools(registry)

        app.state.settings = resolved
        app.state.profiles = profiles
        app.state.repository = repository
        app.state.event_bus = event_bus
        app.state.llama_manager = llama_manager
        app.state.vram = vram
        app.state.router = router
        app.state.gateway = gateway
        app.state.registry = registry
        app.state.orchestrator = orchestrator
        app.state.skill_manager = skill_manager
        app.state.redactor = redactor
        app.state.mcp_manager = mcp_manager
        app.state.desktop_manager = desktop_manager
        app.state.resource_scheduler = resource_scheduler
        app.state.automation_scheduler = automation_scheduler
        app.state.automation_worker = automation_worker
        # Phase 7 — the project memory, the secret vault and the telemetry.
        app.state.memory_manager = memory_manager
        app.state.secret_store = secret_store
        app.state.telemetry_recorder = telemetry_recorder
        app.state.research_tools = research_tools
        app.state.harness = CookbookHarness(
            orchestrator=orchestrator, repository=repository, scheduler=automation_scheduler,
            artifact_dir=db_path.parent / "artifacts",
        )
        automation_worker.harness = app.state.harness
        app.state.operator = OperatorService(app.state)
        app.state.discord_bot = DiscordBot(app.state)
        if resolved.discord_enabled:
            await app.state.discord_bot.start()

        telemetry_task = asyncio.create_task(_vram_loop(app, event_bus))
        app.state.telemetry_task = telemetry_task
        logger.info("Phase 1 backend ready on http://%s:%s", resolved.host, resolved.port)

        # Phase 6 — start the persistent scheduler (it hydrates the jobs
        # from SQLite, so a restart never loses an automation).
        try:
            await automation_scheduler.start()
        except Exception as exc:  # noqa: BLE001 - automation must never block startup
            logger.warning("Could not start the automation scheduler: %s", exc)

        # Phase 4 — connect the enabled MCP servers.  A server that cannot
        # be reached only ends up in the 'error' state; it never prevents
        # the backend from starting.
        try:
            connected = await mcp_manager.start_enabled_servers()
            if connected:
                logger.info("MCP servers connected: %s", ", ".join(connected))
        except Exception as exc:  # noqa: BLE001 - MCP must never block startup
            logger.warning("Could not start the enabled MCP servers: %s", exc)

        if resolved.desktop_enabled:
            try:
                await desktop_manager.start()
            except Exception as exc:  # noqa: BLE001 - desktop failure must not block startup
                logger.warning("Could not start desktop controller: %s", exc)

        try:
            yield
        finally:
            telemetry_task.cancel()
            try:
                await telemetry_task
            except asyncio.CancelledError:
                pass
            await app.state.discord_bot.stop()
            await app.state.harness.cancel_active()
            await automation_scheduler.shutdown()
            for run_id in list(orchestrator._tasks):
                await orchestrator.cancel(run_id)
            await desktop_manager.stop()
            await mcp_manager.shutdown_all()
            await llama_manager.stop()
            await gateway.close()
            logger.info("Backend shutdown complete; llama-server stopped")

    app = FastAPI(
        title="Local Agent Platform — Phase 1",
        version="0.1.0",
        lifespan=lifespan,
    )

    # Local-only dev client (Vite dev server) + Tauri WebView origins.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:4173",
            "http://localhost:4173",
            "http://tauri.localhost",
            "https://tauri.localhost",
            "tauri://localhost",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(harness.router)
    app.include_router(operator_controls.router)
    app.include_router(models.router)
    app.include_router(studio.router)
    app.include_router(sessions.router)
    app.include_router(runs.router)
    app.include_router(projects.router)
    app.include_router(skills_routes.router)
    app.include_router(context_routes.router)
    app.include_router(mcp_routes.router)
    app.include_router(desktop_routes.router)
    app.include_router(automations_routes.router)
    # Phase 7 — the multi-agent profiles, the project memory, the secret
    # vault, the telemetry and the configuration import/export.
    app.include_router(agents_routes.router)
    app.include_router(memory_routes.router)
    app.include_router(research_routes.router)
    app.include_router(settings_routes.router)
    app.include_router(ws_router)
    return app


async def _vram_loop(app: FastAPI, event_bus: EventBus, interval: float = 5.0) -> None:
    """Push VRAM telemetry to every connected session."""
    from backend.core.events import EventType, make_event

    while True:
        try:
            snapshot: dict[str, Any] = app.state.vram.snapshot()
            event = make_event(EventType.VRAM_UPDATE, "", vram=snapshot)
            for session_id in event_bus.session_ids():
                await event_bus.publish(session_id, event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("VRAM telemetry tick failed: %s", exc)
        await asyncio.sleep(interval)


app = create_app()


def main() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "backend.main:app",
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
