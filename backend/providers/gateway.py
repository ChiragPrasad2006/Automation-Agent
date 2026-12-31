"""Provider router: circuit breaker, fallback chain, privacy and VRAM telemetry."""

from __future__ import annotations

import logging
import time
from enum import Enum
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

from backend.config import ModelProfile
from backend.providers.base import ChatRequest, ModelProvider, ProviderDelta
from backend.providers.gemini import GeminiProvider
from backend.providers.llama_manager import LlamaServerManager
from backend.providers.openai_compat import OpenAICompatProvider
from backend.providers.privacy import SecretRedactor
from backend.providers.resource_scheduler import Priority, ResourceDeferred, ResourceScheduler
from backend.security.secrets import WindowsSecretStore, get_secret_store

logger = logging.getLogger(__name__)


def _api_key_env_name(profile: ModelProfile) -> str:
    """The environment-variable name a profile's API key comes from."""
    return str(getattr(profile, "api_key_env", "") or "")


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Trips after N consecutive failures and half-opens after a cooldown."""

    def __init__(self, threshold: int = 3, cooldown: float = 60.0) -> None:
        self.threshold = threshold
        self.cooldown = cooldown
        self.failures = 0
        self.opened_at: float | None = None

    @property
    def state(self) -> CircuitState:
        if self.opened_at is None:
            return CircuitState.CLOSED
        if time.monotonic() - self.opened_at >= self.cooldown:
            return CircuitState.HALF_OPEN
        return CircuitState.OPEN

    def allow_request(self) -> bool:
        return self.state is not CircuitState.OPEN

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = time.monotonic()

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "failures": self.failures,
            "threshold": self.threshold,
            "cooldown_seconds": self.cooldown,
        }


class ProviderRouter:
    """Resolves a profile id to a live provider instance."""

    def __init__(
        self,
        profiles: dict[str, ModelProfile],
        llama_manager: LlamaServerManager,
        redactor: SecretRedactor | None = None,
        secret_store: WindowsSecretStore | None = None,
    ) -> None:
        self.profiles = profiles
        self.llama_manager = llama_manager
        self.redactor = redactor or SecretRedactor()
        self.redactor.register_secrets(profile.api_key for profile in profiles.values() if profile.api_key != "ollama")
        if secret_store is not None:
            self.redactor.register_vault(secret_store)
        # Phase 7 — the DPAPI vault.  A secret stored in the vault wins over
        # the plaintext ``.env`` / environment value of the same name.
        self.secret_store = secret_store
        self._providers: dict[str, ModelProvider] = {}

    def resolve_api_key(self, profile: ModelProfile) -> str:
        """The API key of a profile — the vault first, the config second.

        The vault is keyed by the *environment variable name* the profile
        uses (``DSH_API_KEY``, ``GEMINI_API_KEY``, ...), so the same name
        that worked in ``.env`` keeps working — it is just encrypted now.
        """
        fallback = str(profile.api_key or "")
        env_name = _api_key_env_name(profile)
        if not env_name:
            return fallback
        store = self.secret_store or get_secret_store()
        value = store.get(env_name)
        return value or fallback

    def provider_for(self, profile: ModelProfile) -> ModelProvider:
        cached = self._providers.get(profile.id)
        if cached is not None:
            return cached
        if profile.kind.value == "llama":
            provider: ModelProvider = OpenAICompatProvider(
                base_url=f"http://{profile.host}:{profile.port}/v1",
                api_key="",
                model=profile.model or profile.id,
                is_local=True,
                enable_thinking=profile.enable_thinking,
                max_output_tokens=profile.max_output_tokens,
                thinking_budget_tokens=profile.thinking_budget_tokens,
            )
        elif profile.kind.value == "gemini":
            provider = GeminiProvider(
                api_key=self.resolve_api_key(profile), model=profile.model
            )
        else:
            provider = OpenAICompatProvider(
                base_url=profile.openai_base_url,
                api_key=self.resolve_api_key(profile),
                model=profile.model,
                is_local=profile.is_local,
                enable_thinking=profile.enable_thinking,
                max_output_tokens=profile.max_output_tokens,
                thinking_budget_tokens=profile.thinking_budget_tokens,
            )
        self._providers[profile.id] = provider
        return provider

    def invalidate(self, profile_id: str) -> None:
        self._providers.pop(profile_id, None)

    def invalidate_all(self) -> None:
        """Clear cached provider instances so updated secrets take effect immediately."""
        self._providers.clear()


class ModelGateway:
    """Single entry point the orchestrator uses to talk to any model."""

    def __init__(
        self,
        profiles: dict[str, ModelProfile],
        router: ProviderRouter,
        breaker_threshold: int = 3,
        breaker_cooldown: float = 60.0,
        resource_scheduler: Any = None,
    ) -> None:
        self.profiles = profiles
        self.router = router
        self.redactor = router.redactor
        self.breakers: dict[str, CircuitBreaker] = {}
        self.breaker_threshold = breaker_threshold
        self.breaker_cooldown = breaker_cooldown
        # Phase 6 — the priority resource scheduler.  Local inference takes
        # a GPU slot; cloud providers bypass the local lock.
        self.resource_scheduler = resource_scheduler

    def breaker_for(self, profile_id: str) -> CircuitBreaker:
        breaker = self.breakers.get(profile_id)
        if breaker is None:
            breaker = CircuitBreaker(self.breaker_threshold, self.breaker_cooldown)
            self.breakers[profile_id] = breaker
        return breaker

    def fallback_chain(self, profile_id: str) -> list[str]:
        """Primary profile followed by its configured fallbacks."""
        chain = [profile_id]
        profile = self.profiles.get(profile_id)
        if not profile:
            return chain
        for fallback in profile.fallbacks:
            if fallback in self.profiles and fallback not in chain:
                chain.append(fallback)
        return chain

    def prepare_request(self, profile: ModelProfile, request: ChatRequest) -> ChatRequest:
        """Redact secrets before any cloud egress."""
        # A local label must never exempt a remote URL from egress filtering.
        if profile.is_local and profile.kind.value != "gemini":
            host = profile.host if profile.kind.value == "llama" else urlsplit(profile.base_url).hostname
            if host in {"localhost", "127.0.0.1", "::1"}:
                return request
        return ChatRequest.model_validate(self.redactor.redact_value(request.model_dump()))

    def check_capacity(self, profile: ModelProfile) -> None:
        if not (profile.min_free_ram_mb or profile.min_free_vram_mb):
            return
        manager = self.router.llama_manager
        active = manager.status if manager is not None else None
        resident = bool(active and active.running and active.profile_id == profile.id)
        resources = self.resource_scheduler or ResourceScheduler()
        resources.require_capacity(profile, resident=resident)

    async def stream_chat(
        self,
        profile_id: str,
        request: ChatRequest,
        priority: Priority | int = Priority.P1_INTERACTIVE,
    ) -> AsyncIterator[ProviderDelta]:
        """Stream from the primary profile, falling back on failure.

        Phase 6: a local profile acquires a slot from the resource
        scheduler first, so a background job cannot starve an interactive
        session of VRAM.
        """
        chain = self.fallback_chain(profile_id)
        last_error: Exception | None = None
        deferred_error: ResourceDeferred | None = None
        for candidate in chain:
            profile = self.profiles.get(candidate)
            if profile is None:
                continue
            breaker = self.breaker_for(candidate)
            if not breaker.allow_request():
                logger.warning("Circuit breaker open for profile %s", candidate)
                last_error = RuntimeError(f"Circuit breaker open for profile '{candidate}'")
                continue
            provider = self.router.provider_for(profile)
            prepared = self.prepare_request(profile, request)
            emitted = False
            slot = None
            try:
                if self.resource_scheduler is not None:
                    slot = await self.resource_scheduler.acquire(
                        priority, candidate, profile.is_local
                    )
                self.check_capacity(profile)
                manager = self.router.llama_manager
                if (profile.kind.value == "llama" and manager is not None
                        and isinstance(provider, OpenAICompatProvider)):
                    active = manager.status
                    if not active.running or active.profile_id != candidate:
                        if not profile.is_configured():
                            raise ResourceDeferred(f"Configure the GGUF and server paths for {candidate}")
                        active = await manager.swap(profile)
                        if not active.running:
                            raise RuntimeError(active.error or "Local model launch failed")
                stream = provider.stream_chat(prepared)
                try:
                    async for delta in stream:
                        if delta.type.value in {"text", "tool_call", "reasoning"}:
                            emitted = True
                        yield delta
                finally:
                    close = getattr(stream, "aclose", None)
                    if close is not None:
                        await close()
                breaker.record_success()
                return
            except ResourceDeferred as exc:
                # A VRAM deferral is not a provider fault — never trip the circuit breaker.
                if emitted:
                    raise
                deferred_error = exc
                fallback = profile.fallback_profile_id
                if fallback and fallback in self.profiles and fallback not in chain:
                    chain.append(fallback)
                logger.info("Profile %s deferred by resource scheduler: %s", candidate, exc)
            except Exception as exc:  # noqa: BLE001 - router must survive provider faults
                breaker.record_failure()
                last_error = exc
                logger.warning("Provider %s failed: %s", candidate, exc)
                if emitted:
                    raise RuntimeError(
                        f"Provider '{candidate}' failed mid-stream: {exc}"
                    ) from exc
            finally:
                if slot is not None and self.resource_scheduler is not None:
                    await self.resource_scheduler.release(slot)
        if deferred_error is not None and last_error is None:
            raise deferred_error
        raise RuntimeError(f"All providers failed for '{profile_id}': {last_error}")

    async def close(self) -> None:
        for provider in list(self.router._providers.values()):
            await provider.close()


class VramTelemetry:
    """NVML-backed VRAM telemetry with a graceful fallback."""

    def __init__(self) -> None:
        self._nvml: Any = None
        self._handles: list[Any] = []
        self.available = False
        self.error: str | None = None
        self._init_nvml()

    def _init_nvml(self) -> None:
        try:
            import pynvml

            pynvml.nvmlInit()
            self._nvml = pynvml
            count = pynvml.nvmlDeviceGetCount()
            for index in range(count):
                self._handles.append(pynvml.nvmlDeviceGetHandleByIndex(index))
            self.available = bool(self._handles)
            if not self.available:
                self.error = "No NVIDIA devices reported by NVML"
        except Exception as exc:  # noqa: BLE001 - telemetry must never crash the app
            self._nvml = None
            self._handles = []
            self.available = False
            self.error = str(exc)

    def snapshot(self) -> dict[str, Any]:
        if not self.available or self._nvml is None:
            return {
                "available": False,
                "error": self.error or "NVML unavailable",
                "gpus": [],
                "used_mb": 0,
                "free_mb": 0,
                "total_mb": 0,
                "utilization_percent": 0,
            }
        gpus: list[dict[str, Any]] = []
        total_used = total_free = total_total = 0
        utilization = 0
        for index, handle in enumerate(self._handles):
            try:
                name = self._nvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode("utf-8", "replace")
                memory = self._nvml.nvmlDeviceGetMemoryInfo(handle)
                util = self._nvml.nvmlDeviceGetUtilizationRates(handle)
                used_mb = int(memory.used) // (1024 * 1024)
                free_mb = int(memory.free) // (1024 * 1024)
                total_mb = int(memory.total) // (1024 * 1024)
                gpu_util = int(util.gpu) if util else 0
                gpus.append(
                    {
                        "index": index,
                        "name": name,
                        "used_mb": used_mb,
                        "free_mb": free_mb,
                        "total_mb": total_mb,
                        "utilization_percent": gpu_util,
                    }
                )
                total_used += used_mb
                total_free += free_mb
                total_total += total_mb
                utilization = max(utilization, gpu_util)
            except Exception as exc:  # noqa: BLE001
                logger.debug("NVML read failed for device %s: %s", index, exc)
        return {
            "available": True,
            "error": None,
            "gpus": gpus,
            "used_mb": total_used,
            "free_mb": total_free,
            "total_mb": total_total,
            "utilization_percent": utilization,
        }

    async def health(self) -> dict[str, Any]:
        """Async wrapper so callers never block the event loop on NVML."""
        return self.snapshot()
