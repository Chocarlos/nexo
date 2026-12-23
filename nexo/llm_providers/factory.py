from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from nexo.config import Settings
from nexo.models import (
    ModelProfile,
    ModelRegistry,
    cloud_egress_allowed,
    is_cloud_egress_profile,
    is_openai_compatible_provider,
    with_effective_ollama_base_url,
)
from nexo.ollama_client import OllamaClient
from nexo.provider_egress import EgressDecisionPort

from .anthropic_provider import AnthropicProvider
from .base import AttachmentDeliveryPort, ModelProvider
from .health import ProviderHealth
from .llamacpp_provider import DEFAULT_LLAMACPP_BASE_URL, LlamaCppProvider
from .ollama_provider import OllamaProvider
from .openai_compatible_provider import OpenAICompatibleProvider

# Nombres de mostrario de los providers con nombre nativo (Ola A1).
NAMED_CLOUD_DISPLAY_NAMES = {
    "deepseek": "DeepSeek",
    "moonshot": "Moonshot",
    "xai": "xAI",
    "qwen": "Qwen",
    "minimax": "MiniMax",
    "zai": "Z.AI",
    "gemini": "Gemini",
    "openrouter": "OpenRouter",
}


def provider_display_name(provider: str) -> str:
    normalized = str(provider or "").strip().lower()
    if normalized == "ollama":
        return "Ollama"
    if normalized == "anthropic":
        return "Anthropic"
    if normalized == "llamacpp":
        return "llama.cpp"
    named = NAMED_CLOUD_DISPLAY_NAMES.get(normalized)
    if named:
        return named
    if normalized in {"openai", "openai_compatible", "openai_compatible_cloud"}:
        return "OpenAI-compatible"
    if normalized in {"openai_compatible_local", "lmstudio", "jan"}:
        return normalized
    if normalized in {"", "none"}:
        return "none"
    return normalized


# TTL de la cache de healthchecks de red. El healthcheck se invoca desde rutas
# calientes (CommandContext en cada turno, heartbeat de la TUI, seleccion de
# modelo); con un backend caido cada llamada pagaria el timeout de conexion
# completo. Mismo TTL que la cache de OllamaClient.list_models. Un reload de
# modelos crea un ProviderRegistry nuevo, asi que la cache no sobrevive a
# cambios de configuracion.
HEALTH_CACHE_TTL_SECONDS = 15.0


@dataclass
class ProviderRegistry:
    model_registry: ModelRegistry
    providers: dict[str, ModelProvider] = field(default_factory=dict)
    shared_clients: dict[str, object] = field(default_factory=dict)
    settings: Settings | None = None
    project_cloud_allowed: Callable[[], bool] | None = None
    _health_cache: dict[str, tuple[float, ProviderHealth]] = field(default_factory=dict, repr=False)
    _health_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        model_registry: ModelRegistry,
        *,
        ollama_client: OllamaClient | None = None,
        attachment_port: AttachmentDeliveryPort | None = None,
        egress_port: EgressDecisionPort | None = None,
    ) -> ProviderRegistry:
        shared_ollama = ollama_client or OllamaClient(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            timeout_seconds=settings.request_timeout_seconds,
        )
        effective_endpoint = getattr(shared_ollama, "base_url", None)
        if not isinstance(effective_endpoint, str):
            effective_endpoint = settings.ollama_base_url
        effective_registry = with_effective_ollama_base_url(model_registry, effective_endpoint)
        registry = cls(model_registry=effective_registry, settings=settings)
        registry.shared_clients["ollama"] = shared_ollama
        for profile in effective_registry.iter_profiles():
            provider = cls._provider_for_profile(
                settings,
                profile,
                shared_ollama,
                attachment_port=attachment_port,
                egress_port=egress_port,
            )
            if provider is not None:
                registry.providers[profile.alias] = provider
        return registry

    @staticmethod
    def _provider_for_profile(
        settings: Settings,
        profile: ModelProfile,
        shared_ollama: OllamaClient,
        *,
        attachment_port: AttachmentDeliveryPort | None = None,
        egress_port: EgressDecisionPort | None = None,
    ) -> ModelProvider | None:
        provider = profile.provider.lower()
        if provider in {"", "none"}:
            return None
        if provider == "ollama":
            client = shared_ollama.for_endpoint(profile.base_url) if profile.base_url else shared_ollama
            return OllamaProvider(alias=profile.alias, model=profile.model, client=client)
        if provider == "llamacpp":
            return LlamaCppProvider(
                alias=profile.alias,
                model=profile.model,
                base_url=profile.base_url or DEFAULT_LLAMACPP_BASE_URL,
                timeout_seconds=settings.request_timeout_seconds,
            )
        if provider == "anthropic":
            return AnthropicProvider(
                alias=profile.alias,
                model=profile.model,
                base_url=profile.base_url,
                api_key_env=profile.credential_env_name(),
                timeout_seconds=settings.request_timeout_seconds,
                attachment_port=attachment_port,
                egress_port=egress_port,
            )
        if is_openai_compatible_provider(provider):
            return OpenAICompatibleProvider(
                alias=profile.alias,
                model=profile.model,
                base_url=profile.base_url,
                api_key_env=profile.api_key_env,
                timeout_seconds=settings.request_timeout_seconds,
                require_api_key=is_cloud_egress_profile(profile),
                provider_name=provider,
            )
        return None

    def resolve(self, alias: str) -> ModelProvider:
        return self.providers[alias]

    def get(self, alias: str) -> ModelProvider | None:
        return self.providers.get(alias)

    def health_for_alias(self, alias: str, *, force: bool = False) -> ProviderHealth:
        # Las ramas de politica (disabled, gate cloud, provider ausente) se evaluan
        # SIEMPRE en vivo: la cache cubre solo el healthcheck de red, de modo que
        # un cambio de configuracion o de politica nunca queda enmascarado.
        profile = self.model_registry.resolve(alias)
        provider = self.providers.get(alias)
        if not profile.enabled:
            return ProviderHealth(
                provider=profile.provider,
                alias=alias,
                available=False,
                endpoint=profile.base_url or None,
                model=profile.model or None,
                error="desactivado por configuracion",
                capabilities=(),
                enabled=False,
                performance_profile=profile.performance_profile or None,
                max_context_tokens=profile.max_context_tokens or None,
            )
        if is_cloud_egress_profile(profile) and not self._cloud_healthcheck_allowed():
            return ProviderHealth(
                provider=profile.provider,
                alias=alias,
                available=False,
                endpoint=profile.base_url or None,
                model=profile.model or None,
                error="healthcheck cloud bloqueado por politica local-first",
                capabilities=(),
                enabled=profile.enabled,
                performance_profile=profile.performance_profile or None,
                max_context_tokens=profile.max_context_tokens or None,
            )
        if provider is None:
            return ProviderHealth(
                provider=profile.provider,
                alias=alias,
                available=False,
                endpoint=profile.base_url or None,
                model=profile.model or None,
                error=profile.runtime_blocker() or "provider no disponible",
                capabilities=(),
                enabled=profile.enabled,
                performance_profile=profile.performance_profile or None,
                max_context_tokens=profile.max_context_tokens or None,
            )
        base = self._network_health(alias, provider, force=force)
        return ProviderHealth(
            provider=base.provider,
            alias=base.alias,
            available=base.available,
            endpoint=base.endpoint,
            model=base.model,
            latency_ms=base.latency_ms,
            error=base.error,
            capabilities=base.capabilities,
            enabled=profile.enabled,
            performance_profile=profile.performance_profile or None,
            max_context_tokens=profile.max_context_tokens or None,
        )

    def _network_health(self, alias: str, provider: ModelProvider, *, force: bool) -> ProviderHealth:
        now = time.time()
        if not force:
            with self._health_lock:
                cached = self._health_cache.get(alias)
                if cached is not None and (now - cached[0]) < HEALTH_CACHE_TTL_SECONDS:
                    return cached[1]
        # El healthcheck corre fuera del lock: un backend lento no debe serializar
        # las consultas de salud de otros hilos (heartbeat de la TUI vs turno).
        # force se propaga al provider para atravesar TODAS las caches (tambien
        # la negativa de list_models): forzar salud es medir la red de verdad.
        health = provider.healthcheck(force=force)
        with self._health_lock:
            self._health_cache[alias] = (time.time(), health)
        return health

    def all_health(self, *, force: bool = False) -> tuple[ProviderHealth, ...]:
        # Cada healthcheck de red puede esperar su timeout contra un backend
        # apagado; se sondean en hilos para que el coste sea el del mas lento y
        # no la suma. map conserva el orden de aliases y propaga excepciones.
        aliases = tuple(self.model_registry.aliases())
        if len(aliases) <= 1:
            return tuple(self.health_for_alias(alias, force=force) for alias in aliases)
        with ThreadPoolExecutor(max_workers=len(aliases), thread_name_prefix="nexo-health") as pool:
            return tuple(pool.map(lambda alias: self.health_for_alias(alias, force=force), aliases))

    def available_aliases(self) -> tuple[str, ...]:
        aliases: list[str] = []
        for alias in self.model_registry.aliases():
            if self.health_for_alias(alias).available:
                aliases.append(alias)
        return tuple(aliases)

    def benchmark_path(self, *, data_dir: Path) -> Path:
        return data_dir / "benchmarks" / "model_backends.json"

    def _cloud_healthcheck_allowed(self) -> bool:
        settings = self.settings
        if settings is None:
            return False
        # Sin callback (registry fuera de ModelCaller) rige solo la politica global.
        if self.project_cloud_allowed is not None and not self.project_cloud_allowed():
            return False
        # Seguridad local-first: el healthcheck hace un GET autenticado con la API key
        # al endpoint cloud. Debe usar el gate de EGRESS (no el de capacidad), de modo
        # que con ask_before_cloud=1 NO se contacte la nube sin aprobación. La rama
        # `not _cloud_healthcheck_allowed()` ya degrada el ProviderHealth limpiamente.
        return cloud_egress_allowed(
            privacy_mode=str(getattr(settings, "model_privacy_mode", "")),
            allow_cloud_fallback=bool(getattr(settings, "allow_cloud_fallback", False)),
            ask_before_cloud=bool(getattr(settings, "ask_before_cloud", True)),
        )
