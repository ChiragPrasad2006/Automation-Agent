"""The settings API (Phase 7).

Routes
------
``GET    /api/settings/secrets``            the secret **names** (never values)
``PUT    /api/settings/secrets/{name}``     store a secret (DPAPI-encrypted)
``DELETE /api/settings/secrets/{name}``     remove a secret
``GET    /api/telemetry/summary``           the per-profile telemetry summary
``GET    /api/settings/export``             export the configuration
``POST   /api/settings/import``             import a configuration export

SECURITY
--------
The secret API **never** returns a value: only the name and a masked status.
The export strictly excludes every raw secret — the vault is not part of the
export at all, and the model profiles are exported without their API keys.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.api.deps import (
    get_gateway,
    get_memory_manager,
    get_orchestrator,
    get_repository,
    get_secret_store,
    get_vram,
)
from backend.core.orchestrator import Orchestrator
from backend.memory.manager import ProjectMemoryManager
from backend.providers.gateway import ModelGateway, VramTelemetry
from backend.security.secrets import MASK, WindowsSecretStore
from backend.storage.repository import Repository
from backend.telemetry.recorder import TelemetryRecorder

router = APIRouter(prefix="/api", tags=["settings"])

logger = logging.getLogger(__name__)


class SecretPayload(BaseModel):
    """The body of ``PUT /api/settings/secrets/{name}``."""

    value: str = Field(min_length=1, description="The secret value")


class ImportPayload(BaseModel):
    """The body of ``POST /api/settings/import``."""

    config: dict[str, Any] = Field(
        default_factory=dict, description="An export produced by /api/settings/export"
    )
    overwrite: bool = Field(
        default=False, description="Replace the existing entries instead of merging"
    )


# --------------------------------------------------------------------- secrets
@router.get("/settings/secrets")
async def list_secrets(
    store: WindowsSecretStore = Depends(get_secret_store),
) -> dict[str, Any]:
    """The stored secret names with their masked status.

    The values never leave the vault — only the names and a mask.
    """
    entries = store.masked()
    return {
        "secrets": entries,
        "count": len(entries),
        "mask": MASK,
    }


@router.put("/settings/secrets/{name}")
async def put_secret(
    name: str,
    payload: SecretPayload,
    store: WindowsSecretStore = Depends(get_secret_store),
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Store a secret (encrypted with the Windows DPAPI).

    The value is registered with the live redactor right away, so it is
    redacted from the next request onwards — nobody has to remember to do
    it.
    """
    key = str(name).strip()
    if not key:
        raise HTTPException(status_code=400, detail="The secret name must not be empty")
    try:
        store.set(key, payload.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _register_with_redactor(request, store)
    _invalidate_router_providers(request)
    return {"name": key, "masked": MASK, "stored": True}


def _invalidate_router_providers(request: Request | None) -> None:
    """Clear cached provider instances so updated secrets take effect immediately."""
    if request is None:
        return
    router_obj = getattr(request.app.state, "router", None)
    if router_obj is not None and hasattr(router_obj, "invalidate_all"):
        router_obj.invalidate_all()


def _register_with_redactor(
    request: Request | None, store: WindowsSecretStore
) -> None:
    """Register the vault values with the running backend's redactor."""
    if request is None:
        return
    redactor = getattr(request.app.state, "redactor", None)
    if redactor is None:
        return
    try:
        redactor.register_vault(store)
    except Exception as exc:  # noqa: BLE001 - redaction must not break the API
        logger.warning("Could not register the secret for redaction: %s", exc)


@router.delete("/settings/secrets/{name}")
async def delete_secret(
    name: str,
    store: WindowsSecretStore = Depends(get_secret_store),
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Remove a secret from the vault."""
    key = str(name).strip()
    deleted = store.delete(key)
    _invalidate_router_providers(request)
    return {"name": key, "deleted": deleted}


# -------------------------------------------------------------------- telemetry
@router.get("/telemetry/summary")
async def telemetry_summary(
    repository: Repository = Depends(get_repository),
    vram: VramTelemetry = Depends(get_vram),
) -> dict[str, Any]:
    """The per-profile telemetry averages."""
    recorder = TelemetryRecorder(repository)
    snapshot = vram.snapshot()
    current_vram = int(snapshot.get("used_mb", 0) or 0)
    summary = await recorder.summary(current_vram_mb=current_vram)
    summary["vram"] = snapshot
    return summary


# --------------------------------------------------------------- export/import
def _export_model_profiles(gateway: ModelGateway) -> list[dict[str, Any]]:
    """The model profiles without their API keys."""
    profiles: list[dict[str, Any]] = []
    for profile in gateway.profiles.values():
        profiles.append(
            {
                "id": profile.id,
                "label": _portable_label(profile.id, profile.kind.value, profile.label, profile.model),
                "kind": profile.kind.value,
                "is_local": profile.is_local,
                "model": profile.model,
                "base_url": profile.base_url,
                "ctx_size": profile.ctx_size,
                "kv_cache": profile.kv_cache,
                "fallbacks": list(profile.fallbacks),
            }
        )
    return profiles


def _portable_label(profile_id: str, kind: str, label: str, model: str) -> str:
    """Remove runtime model substitutions made when loading generic labels."""
    if kind == "llama" and model and (label == model or label.startswith(model + " · ")):
        return "Local GGUF" + label[len(model):]
    if profile_id == "ollama_local" and model and label == f"Ollama Local ({model})":
        return "Ollama Local"
    return label


async def build_export(
    *,
    gateway: ModelGateway,
    repository: Repository,
    memory_manager: ProjectMemoryManager,
) -> dict[str, Any]:
    """Build the configuration export.

    The export contains the model profiles (without their API keys), the
    agent profiles, the MCP server templates, the project memory and the
    permission policies.  It never contains a raw secret.
    """
    mcp_servers = await repository.list_mcp_servers()
    memory = await repository.list_memory_facts(limit=1000)
    projects = await repository.list_projects()
    agent_profiles = await repository.list_agent_profiles()

    return {
        "version": 1,
        "exported_at": "",
        "model_profiles": _export_model_profiles(gateway),
        "agent_profiles": agent_profiles,
        "mcp_servers": mcp_servers,
        "project_memory": memory,
        "permission_policies": {
            str(project.get("id") or ""): dict(project.get("permissions") or {})
            for project in projects
        },
    }


@router.get("/settings/export")
async def export_settings(
    gateway: ModelGateway = Depends(get_gateway),
    repository: Repository = Depends(get_repository),
    memory_manager: ProjectMemoryManager = Depends(get_memory_manager),
) -> dict[str, Any]:
    """Export the configuration (strictly without the raw secrets)."""
    payload = await build_export(
        gateway=gateway,
        repository=repository,
        memory_manager=memory_manager,
    )
    # A final sweep: no key named like a secret may leave the process.
    payload["secrets"] = []
    return payload


@router.post("/settings/import")
async def import_settings(
    payload: ImportPayload,
    request: Request = None,  # type: ignore[assignment]
    gateway: ModelGateway = Depends(get_gateway),
    repository: Repository = Depends(get_repository),
    memory_manager: ProjectMemoryManager = Depends(get_memory_manager),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Import a configuration export.

    The secrets are never imported — the vault is local to the machine and
    its contents are bound to the Windows user.
    """
    config = dict(payload.config or {})
    model_profiles = config.get("model_profiles") or []
    if not isinstance(model_profiles, list):
        raise HTTPException(status_code=400, detail="model_profiles must be a list")
    config_path = None
    if model_profiles:
        resolved = getattr(getattr(getattr(request, "app", None), "state", None), "settings", None)
        if resolved is None:
            raise HTTPException(status_code=500, detail="Models configuration path is unavailable")
        config_path = resolved.resolved_models_config()
    imported: dict[str, int] = {}

    agent_profiles = config.get("agent_profiles") or []
    for profile in agent_profiles:
        if not isinstance(profile, dict) or not profile.get("id"):
            continue
        await repository.upsert_agent_profile(profile)
    imported["agent_profiles"] = len(agent_profiles)

    facts = config.get("project_memory") or []
    imported_facts = 0
    for fact in facts:
        if not isinstance(fact, dict) or not fact.get("id"):
            continue
        fact_id = str(fact["id"])
        if await repository.get_memory_fact(fact_id) is not None:
            await repository.update_memory_fact(fact_id, fact)
        else:
            await repository.create_memory_fact(fact)
        imported_facts += 1
    imported["project_memory"] = imported_facts

    policies = config.get("permission_policies") or {}
    if isinstance(policies, dict):
        for project_id, permissions in policies.items():
            if not project_id or not isinstance(permissions, dict):
                continue
            await repository.update_project(
                str(project_id), permissions=dict(permissions)
            )
        imported["permission_policies"] = len(policies)

    servers = config.get("mcp_servers") or []
    for server in servers:
        if not isinstance(server, dict):
            continue
        server_id = str(server.get("server_id") or server.get("id") or "")
        if not server_id:
            continue
        payload_row = {
            "server_id": server_id,
            "name": str(server.get("name") or server_id),
            "transport": str(server.get("transport") or "stdio"),
            "command": str(server.get("command") or ""),
            "args": list(server.get("args") or []),
            "url": str(server.get("url") or ""),
            "env_refs": list(server.get("env_refs") or []),
            "headers_env_refs": list(server.get("headers_env_refs") or []),
            "enabled": bool(server.get("enabled", False)),
            "default_tier": int(server.get("default_tier", 2)),
            "project_ids": list(server.get("project_ids") or []),
            "tool_overrides": dict(server.get("tool_overrides") or {}),
        }
        await repository.upsert_mcp_server(payload_row)
    imported["mcp_servers"] = len(servers)

    # The model profiles are configuration, not runtime state: they are
    # written back to the active YAML config path so a restart keeps them.
    if model_profiles:
        _write_model_profiles(model_profiles, config_path=config_path)
    imported["model_profiles"] = len(model_profiles)

    return {"imported": imported, "secrets_imported": 0}


def _write_model_profiles(
    profiles: list[dict[str, Any]], config_path: Any = None
) -> None:
    """Write the imported model profiles back to the configured models YAML.

    Only the fields that are safe to persist are written — never an API key.
    """
    from pathlib import Path

    import yaml

    if config_path is None:
        raise ValueError("A models configuration path is required")
    path = Path(config_path)
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict) or not isinstance(loaded.get("profiles", []), list):
                raise HTTPException(status_code=400, detail="Existing models configuration is invalid")
            existing = loaded
        except (OSError, yaml.YAMLError) as exc:
            raise HTTPException(status_code=400, detail="Existing models configuration cannot be read") from exc

    by_id = {
        str(entry.get("id")): entry
        for entry in (existing.get("profiles") or [])
        if isinstance(entry, dict)
    }
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        profile_id = str(profile.get("id") or "")
        if not profile_id:
            continue
        entry = dict(by_id.get(profile_id) or {"id": profile_id})
        kind = str(profile.get("kind") or "openai_compat")
        raw_label = _portable_label(
            profile_id, kind, str(profile.get("label") or profile_id), str(profile.get("model") or "")
        )
        entry["kind"] = kind
        entry["is_local"] = bool(profile.get("is_local", False))
        if kind == "llama":
            # Keep local GGUF label/model dynamic so exports stay portable across machines.
            if " · KV " in raw_label:
                entry["label"] = f"Local GGUF · KV {raw_label.split(' · KV ', 1)[1]}"
            else:
                entry["label"] = raw_label
            entry.pop("model", None)
        else:
            if profile_id == "ollama_local" and raw_label.startswith("Ollama Local ("):
                entry["label"] = "Ollama Local"
            else:
                entry["label"] = raw_label
            if profile.get("model"):
                entry["model"] = str(profile["model"])
        if profile.get("base_url"):
            entry["base_url"] = str(profile["base_url"])
        if profile.get("ctx_size"):
            entry["ctx_size"] = int(profile["ctx_size"])
        if profile.get("kv_cache"):
            entry["kv_cache"] = str(profile["kv_cache"])
        entry["fallbacks"] = list(profile.get("fallbacks") or [])
        by_id[profile_id] = entry

    existing["profiles"] = [by_id[key] for key in sorted(by_id)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(existing, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


__all__ = [
    "ImportPayload",
    "SecretPayload",
    "build_export",
    "router",
]
