"""Application settings and model-profile loading."""

from __future__ import annotations

import os
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[1]


class ProfileKind(str, Enum):
    LLAMA = "llama"
    OPENAI_COMPAT = "openai_compat"
    GEMINI = "gemini"


class ModelProfile(BaseModel):
    """A single selectable model profile (local llama.cpp or cloud)."""

    id: str
    label: str
    kind: ProfileKind
    is_local: bool = False
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    #: The name of the environment variable the API key comes from
    #: (``DSH_API_KEY``, ``GEMINI_API_KEY``, ...).  Phase 7 uses it to look
    #: the key up in the DPAPI vault first.
    api_key_env: str = ""
    model_path: str = ""
    server_path: str = ""
    host: str = "127.0.0.1"
    port: int = 8081
    args: list[str] = Field(default_factory=list)
    ctx_size: int | None = None
    kv_cache: str | None = None
    no_mmap: bool = False
    enable_thinking: bool | None = None
    max_output_tokens: int | None = Field(default=None, ge=1)
    thinking_budget_tokens: int | None = Field(default=None, ge=0)
    min_free_ram_mb: int = Field(default=0, ge=0)
    resident_min_free_ram_mb: int = Field(default=1024, ge=0)
    min_free_vram_mb: int = Field(default=0, ge=0)
    max_post_load_swap_growth_mb: int = Field(default=0, ge=0)
    fallback_profile_id: str = ""
    fallbacks: list[str] = Field(default_factory=list)

    @property
    def openai_base_url(self) -> str:
        base = self.base_url.rstrip("/")
        if not base:
            return ""
        if base.endswith("/v1"):
            return base
        return f"{base}/v1"

    @property
    def health_url(self) -> str:
        return f"http://{self.host}:{self.port}/health"

    def is_configured(self, resolved_api_key: str | None = None) -> bool:
        """Return True when the runnable prerequisites for this profile exist."""
        if self.kind is ProfileKind.LLAMA:
            return bool(
                self.model_path
                and self.server_path
                and Path(self.model_path).exists()
                and Path(self.server_path).exists()
            )
        key = self.api_key if resolved_api_key is None else resolved_api_key
        return bool(
            (key or self.is_local)
            and (self.base_url if self.kind is ProfileKind.OPENAI_COMPAT else True)
        )


class Settings(BaseSettings):
    """Runtime settings. Env vars use explicit aliases (see .env.example)."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = Field(default="127.0.0.1", validation_alias="AGENT_HOST")
    port: int = Field(default=8000, validation_alias="AGENT_PORT")
    db_path: Path = Field(default=Path("data/local_agent.db"), validation_alias="AGENT_DB_PATH")
    models_config: Path = Field(
        default=Path("config/models.yaml"), validation_alias="AGENT_MODELS_CONFIG"
    )
    mcp_config: Path = Field(
        default=Path("config/mcp_servers.yaml"), validation_alias="AGENT_MCP_CONFIG"
    )
    default_profile: str = Field(
        default="qwen35_9b_q8_64k", validation_alias="AGENT_DEFAULT_PROFILE"
    )
    max_steps: int = Field(default=10, validation_alias="AGENT_MAX_STEPS")

    llama_server_path: str = Field(default="", validation_alias="LLAMA_SERVER_PATH")
    local_gguf_path: str = Field(default="", validation_alias="LOCAL_GGUF_PATH")
    llama_host: str = Field(default="127.0.0.1", validation_alias="LLAMA_HOST")
    llama_port: int = Field(default=8081, validation_alias="LLAMA_PORT")

    dsh_api_base_url: str = Field(default="", validation_alias="DSH_API_BASE_URL")
    dsh_api_key: str = Field(default="", validation_alias="DSH_API_KEY")
    dsh_model: str = Field(default="deepseek-v4.1-flash", validation_alias="DSH_MODEL")

    ollama_api_url: str = Field(
        default="http://127.0.0.1:11434/v1", validation_alias="OLLAMA_API_URL"
    )
    ollama_api_key: str = Field(default="ollama", validation_alias="OLLAMA_API_KEY")
    ollama_model: str = Field(default="qwen3.5:9b", validation_alias="OLLAMA_MODEL")

    ofm_api_url: str = Field(
        default="http://127.0.0.1:18900/v1", validation_alias="OFM_API_URL"
    )
    ofm_api_key: str = Field(default="", validation_alias="OFM_API_KEY")
    ofm_deepseek_model: str = Field(
        default="deepseek-v4.1-flash-free", validation_alias="OFM_DEEPSEEK_MODEL"
    )
    ofm_hy4_model: str = Field(
        default="hy4-flash-free", validation_alias="OFM_HY4_MODEL"
    )
    ofm_big_pickle_model: str = Field(
        default="big-pickle", validation_alias="OFM_BIG_PICKLE_MODEL"
    )

    nvidia_nim_api_url: str = Field(
        default="https://integrate.api.nvidia.com/v1", validation_alias="NVIDIA_NIM_API_URL"
    )
    nvidia_nim_api_key: str = Field(default="", validation_alias="NVIDIA_NIM_API_KEY")
    nvidia_nim_model: str = Field(
        default="nvidia/nemotron-3-ultra-550b-a55b", validation_alias="NVIDIA_NIM_MODEL"
    )

    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.5-flash", validation_alias="GEMINI_MODEL")

    circuit_breaker_threshold: int = Field(default=3, validation_alias="AGENT_CB_THRESHOLD")
    circuit_breaker_cooldown: int = Field(default=60, validation_alias="AGENT_CB_COOLDOWN")

    desktop_enabled: bool = Field(default=False, validation_alias="AGENT_DESKTOP_ENABLED")
    desktop_port: int = Field(default=8082, validation_alias="AGENT_DESKTOP_PORT")
    desktop_dry_run: bool = Field(default=False, validation_alias="DESKTOP_DRY_RUN")

    # Phase 6 — the free VRAM (in MB) a background run needs before the
    # VRAM guard lets it take the local GPU slot.
    background_vram_threshold_mb: int = Field(
        default=2048, validation_alias="AGENT_BACKGROUND_VRAM_THRESHOLD_MB"
    )

    discord_enabled: bool = Field(default=False, validation_alias="AGENT_DISCORD_ENABLED")
    research_agent_path: str = Field(default="", validation_alias="RESEARCH_AGENT_PATH", repr=False)
    research_agent_python: str = Field(default="", validation_alias="RESEARCH_AGENT_PYTHON", repr=False)
    discord_bot_token: str = Field(default="", validation_alias="DISCORD_BOT_TOKEN", repr=False)
    allowed_discord_user_id: str = Field(default="", validation_alias="ALLOWED_DISCORD_USER_ID", repr=False)
    allowed_discord_guild_id: str = Field(default="", validation_alias="ALLOWED_DISCORD_GUILD_ID", repr=False)
    discord_reports_channel_id: str = Field(default="", validation_alias="DISCORD_REPORTS_CHANNEL_ID", repr=False)
    discord_approvals_channel_id: str = Field(default="", validation_alias="DISCORD_APPROVALS_CHANNEL_ID", repr=False)
    local_moe_gguf_path: str = Field(default="", validation_alias="LOCAL_MOE_GGUF_PATH", repr=False)
    local_glm_gguf_path: str = Field(default="", validation_alias="LOCAL_GLM_GGUF_PATH", repr=False)
    openrouter_api_key: str = Field(default="", validation_alias="OPENROUTER_API_KEY", repr=False)
    exa_api_key: str = Field(default="", validation_alias="EXA_API_KEY", repr=False)
    tavily_api_key: str = Field(default="", validation_alias="TAVILY_API_KEY", repr=False)

    def resolved_db_path(self) -> Path:
        path = self.db_path
        if not path.is_absolute():
            path = REPO_ROOT / path
        return path

    def resolved_models_config(self) -> Path:
        path = self.models_config
        if not path.is_absolute():
            path = REPO_ROOT / path
        return path

    def resolved_mcp_config(self) -> Path:
        """The path of the MCP server template file."""
        path = self.mcp_config
        if not path.is_absolute():
            path = REPO_ROOT / path
        return path

    def resolved_mcp_config_path(self) -> Path:
        """The path of the MCP server template file (alias)."""
        return self.resolved_mcp_config()


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _resolve(path_value: str) -> str:
    if not path_value:
        return ""
    return str(Path(path_value).expanduser())


_ENV_SETTING_MAP: dict[str, str] = {
    "LOCAL_GGUF_PATH": "local_gguf_path",
    "LOCAL_MOE_GGUF_PATH": "local_moe_gguf_path",
    "LOCAL_GLM_GGUF_PATH": "local_glm_gguf_path",
    "DSH_API_BASE_URL": "dsh_api_base_url",
    "DSH_API_KEY": "dsh_api_key",
    "DSH_MODEL": "dsh_model",
    "OLLAMA_API_URL": "ollama_api_url",
    "OLLAMA_API_KEY": "ollama_api_key",
    "OLLAMA_MODEL": "ollama_model",
    "OFM_API_URL": "ofm_api_url",
    "OFM_API_KEY": "ofm_api_key",
    "OFM_DEEPSEEK_MODEL": "ofm_deepseek_model",
    "OFM_HY4_MODEL": "ofm_hy4_model",
    "OFM_BIG_PICKLE_MODEL": "ofm_big_pickle_model",
    "NVIDIA_NIM_API_URL": "nvidia_nim_api_url",
    "NVIDIA_NIM_API_KEY": "nvidia_nim_api_key",
    "NVIDIA_NIM_MODEL": "nvidia_nim_model",
    "OPENROUTER_API_KEY": "openrouter_api_key",
    "GEMINI_API_KEY": "gemini_api_key",
    "GEMINI_MODEL": "gemini_model",
}


def _setting_for_env(settings: Settings, env_name: str) -> str:
    attr = _ENV_SETTING_MAP.get(env_name)
    if not attr:
        return ""
    return str(getattr(settings, attr, "") or "").strip()


def load_profiles(settings: Settings) -> dict[str, ModelProfile]:
    """Load config/models.yaml and resolve environment-backed fields."""
    config_path = settings.resolved_models_config()
    raw: dict[str, Any] = {}
    if config_path.exists():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            raw = loaded

    profiles: dict[str, ModelProfile] = {}
    for entry in raw.get("profiles") or []:
        profile_id = str(entry.get("id") or "").strip()
        if not profile_id:
            continue

        kind = ProfileKind(str(entry.get("kind") or ProfileKind.OPENAI_COMPAT))
        is_local = bool(entry.get("is_local", kind is ProfileKind.LLAMA))

        model_path = ""
        server_path = ""
        base_url = ""
        api_key = ""
        api_key_env = ""
        model = str(entry.get("model") or "")

        if kind is ProfileKind.LLAMA:
            path_env = str(entry.get("model_path_env") or "LOCAL_GGUF_PATH")
            model_path = _resolve(_env(path_env) or _setting_for_env(settings, path_env))
            if model_path.startswith("[") and model_path.endswith("]"):
                model_path = ""
            server_path = _resolve(
                _env(str(entry.get("server_path_env") or "LLAMA_SERVER_PATH"))
                or settings.llama_server_path
            )
            if model_path and not model:
                model = Path(model_path).stem
        elif kind is ProfileKind.OPENAI_COMPAT:
            base_url_env = str(entry.get("base_url_env") or "")
            api_key_env = str(entry.get("api_key_env") or "DSH_API_KEY")
            model_env = str(entry.get("model_env") or "")
            base_url = (
                _env(base_url_env)
                or _setting_for_env(settings, base_url_env)
                or str(entry.get("base_url") or "")
                or (settings.dsh_api_base_url if not base_url_env else "")
            )
            api_key = (
                _env(api_key_env)
                or _setting_for_env(settings, api_key_env)
                or str(entry.get("api_key") or "")
            )
            model = (
                _env(model_env)
                or _setting_for_env(settings, model_env)
                or model
                or (settings.dsh_model if not model_env else "")
            )
        else:
            api_key_env = str(entry.get("api_key_env") or "GEMINI_API_KEY")
            model_env = str(entry.get("model_env") or "")
            api_key = _env(api_key_env) or _setting_for_env(settings, api_key_env) or settings.gemini_api_key
            model = _env(model_env) or _setting_for_env(settings, model_env) or model or settings.gemini_model

        host = _env(str(entry.get("host_env") or "")) or settings.llama_host
        port = settings.llama_port
        port_env = _env(str(entry.get("port_env") or ""))
        if port_env:
            try:
                port = int(port_env)
            except ValueError:
                pass

        raw_label = str(entry.get("label") or profile_id)
        if kind is ProfileKind.LLAMA and model and raw_label.startswith("Local GGUF"):
            label = raw_label.replace("Local GGUF", model, 1)
        elif profile_id == "ollama_local" and model and raw_label == "Ollama Local":
            label = f"Ollama Local ({model})"
        else:
            label = raw_label

        profiles[profile_id] = ModelProfile(
            id=profile_id,
            label=label,
            kind=kind,
            is_local=is_local,
            model=model,
            base_url=base_url,
            api_key=api_key,
            api_key_env=api_key_env,
            model_path=model_path,
            server_path=server_path,
            host=host,
            port=port,
            args=[str(a) for a in (entry.get("args") or [])],
            ctx_size=entry.get("ctx_size"),
            kv_cache=entry.get("kv_cache"),
            no_mmap=entry.get("no_mmap", False),
            enable_thinking=entry.get("enable_thinking"),
            max_output_tokens=entry.get("max_output_tokens"),
            thinking_budget_tokens=entry.get("thinking_budget_tokens"),
            min_free_ram_mb=entry.get("min_free_ram_mb", 0),
            resident_min_free_ram_mb=entry.get("resident_min_free_ram_mb", 1024),
            min_free_vram_mb=entry.get("min_free_vram_mb", 0),
            max_post_load_swap_growth_mb=entry.get("max_post_load_swap_growth_mb", 0),
            fallback_profile_id=entry.get("fallback_profile_id", ""),
            fallbacks=[str(f) for f in (entry.get("fallbacks") or [])],
        )
    return profiles


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def get_profiles() -> dict[str, ModelProfile]:
    return load_profiles(get_settings())
