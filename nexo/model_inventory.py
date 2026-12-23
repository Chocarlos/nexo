from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from nexo.config import Settings
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
from nexo.llm_providers.base import ProviderModelInfo
from nexo.llm_providers.factory import ProviderRegistry, provider_display_name
from nexo.model_targets import (
    AUTO_MODEL_TARGET,
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
    model_target_id,
)
from nexo.models import (
    ModelProfile,
    ModelRegistry,
    cloud_capability_allowed,
    cloud_egress_allowed,
    is_cloud_egress_profile,
    is_cloud_egress_provider,
    is_openai_compatible_provider,
    with_effective_ollama_base_url,
)
from nexo.ollama_client import OllamaClient, OllamaClientError


@dataclass(frozen=True)
class ModelInventorySnapshot:
    targets: tuple[ModelTarget, ...]
    refreshed_at: float

    def to_dict(self) -> dict[str, object]:
        return {
            "targets": [target.to_dict() for target in self.targets],
            "refreshed_at": self.refreshed_at,
        }


class ModelInventoryService:
    """Combines configured and discovered models without implicit cloud egress."""

    def __init__(
        self,
        *,
        settings: Settings,
        model_registry: ModelRegistry,
        provider_registry: ProviderRegistry,
        ollama_client: OllamaClient,
        ttl_seconds: float = 15.0,
        cloud_contact_policy: Callable[[ModelProfile], bool] | None = None,
    ) -> None:
        self.settings = settings
        endpoint = getattr(ollama_client, "base_url", None)
        self._ollama_endpoint = (
            endpoint if isinstance(endpoint, str) else getattr(settings, "ollama_base_url", "http://localhost:11434")
        )
        self.model_registry = with_effective_ollama_base_url(model_registry, self._ollama_endpoint)
        self.provider_registry = provider_registry
        self.ollama_client = ollama_client
        self.ttl_seconds = max(0.1, float(ttl_seconds))
        self._cloud_contact_policy = cloud_contact_policy
        self._cache_lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._snapshot: ModelInventorySnapshot | None = None
        self._bindings: dict[str, ModelTargetBinding] = {"auto": ModelTargetBinding(AUTO_MODEL_TARGET)}

    def list_targets(self, *, force: bool = False) -> tuple[ModelTarget, ...]:
        return self.snapshot(force=force).targets

    def selector_options(self, *, force: bool = False) -> tuple[ModelTarget, ...]:
        return (AUTO_MODEL_TARGET, *self.list_targets(force=force))

    def snapshot(self, *, force: bool = False) -> ModelInventorySnapshot:
        now = time.time()
        with self._cache_lock:
            if not force and self._snapshot is not None and now - self._snapshot.refreshed_at < self.ttl_seconds:
                return self._snapshot
        with self._refresh_lock:
            with self._cache_lock:
                if (
                    not force
                    and self._snapshot is not None
                    and time.time() - self._snapshot.refreshed_at < self.ttl_seconds
                ):
                    return self._snapshot
            snapshot, bindings = self._refresh(force=force)
            with self._cache_lock:
                self._snapshot = snapshot
                self._bindings = {"auto": ModelTargetBinding(AUTO_MODEL_TARGET), **bindings}
            return snapshot

    def resolve_target(self, target_id: str) -> ModelTargetBinding:
        normalized = str(target_id or "auto").strip()
        if normalized == "auto":
            return ModelTargetBinding(AUTO_MODEL_TARGET)
        self.snapshot()
        with self._cache_lock:
            try:
                return self._bindings[normalized]
            except KeyError as exc:
                raise ValueError(f"ModelTarget desconocido: {normalized!r}.") from exc

    def local_fallbacks(self, *, exclude_target_id: str = "") -> tuple[ModelTarget, ...]:
        self.snapshot()
        ordered: list[ModelTarget] = []
        seen: set[str] = set()
        for alias in self.model_registry.selection.fallback_order:
            profile = self.model_registry.get(alias)
            if (
                profile is None
                or not profile.is_configured()
                or not profile.enabled
                or is_cloud_egress_profile(profile)
            ):
                continue
            target_id = model_target_id(profile.provider, _inventory_model(profile.provider, profile.model))
            if target_id == exclude_target_id or target_id in seen:
                continue
            try:
                binding = self.resolve_target(target_id)
            except ValueError:
                continue
            if binding.target.ready:
                ordered.append(binding.target)
                seen.add(target_id)
        return tuple(ordered)

    def invalidate(self, *, invalidate_ollama: bool = True) -> None:
        # Same lock order as snapshot(): an in-flight refresh cannot publish a
        # stale snapshot after invalidation returns.
        with self._refresh_lock:
            with self._cache_lock:
                self._snapshot = None
                self._bindings = {"auto": ModelTargetBinding(AUTO_MODEL_TARGET)}
        if invalidate_ollama:
            self.ollama_client.invalidate_model_cache()

    def _refresh(self, *, force: bool) -> tuple[ModelInventorySnapshot, dict[str, ModelTargetBinding]]:
        targets: dict[str, ModelTarget] = {}
        bindings: dict[str, ModelTargetBinding] = {}
        for profile in self.model_registry.iter_profiles():
            if not profile.is_configured():
                continue
            target = self._configured_target(profile, force=force)
            self._merge(targets, bindings, target, profile.alias)
        self._discover_ollama(targets, bindings, force=force)
        self._discover_endpoint_models(targets, bindings)
        ordered = tuple(sorted(targets.values(), key=lambda item: (item.scope.value, item.provider, item.model)))
        return ModelInventorySnapshot(targets=ordered, refreshed_at=time.time()), bindings

    def _configured_target(self, profile: ModelProfile, *, force: bool) -> ModelTarget:
        scope = ModelTargetScope.CLOUD if is_cloud_egress_profile(profile) else ModelTargetScope.LOCAL
        target_model = _inventory_model(profile.provider, profile.model)
        capabilities: tuple[str, ...] = ()
        ready = False
        cloud_blocked = scope is ModelTargetScope.CLOUD and not self._cloud_selectable_allowed()
        blocker = "target cloud bloqueado por politica local-first" if cloud_blocked else profile.runtime_blocker()
        if not cloud_blocked and (
            profile.provider.lower() == "anthropic" or is_openai_compatible_provider(profile.provider)
        ):
            provider = self.provider_registry.get(profile.alias)
            capabilities = (
                tuple(
                    capability
                    for capability in provider.capabilities()
                    if capability in {"chat", "streaming", "json_mode", "image", "pdf", "tools"}
                )
                if provider is not None
                else ()
            )
            # A configured cloud target is selectable without contacting the
            # provider. Execution still crosses ModelCaller's approval gate.
            ready = not blocker
        elif not blocker:
            try:
                health = self.provider_registry.health_for_alias(profile.alias, force=force)
                ready = health.available
                blocker = health.error or ""
                capabilities = health.capabilities
            except Exception:
                blocker = "healthcheck no disponible"
        return ModelTarget(
            target_id=model_target_id(profile.provider, target_model),
            provider=profile.provider.lower(),
            model=target_model,
            display_name=f"{provider_display_name(profile.provider)} - {target_model}",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=scope,
            ready=ready,
            blocker=blocker,
            capabilities=tuple(dict.fromkeys(capabilities)),
            discovery_verified=False,
        )

    def _discover_ollama(
        self,
        targets: dict[str, ModelTarget],
        bindings: dict[str, ModelTargetBinding],
        *,
        force: bool,
    ) -> None:
        # La identidad del target descubierto no incluye un destino remoto
        # aprobado. Los perfiles configurados si tienen un endpoint concreto.
        if is_cloud_egress_provider("ollama", base_url=self._ollama_endpoint):
            return
        try:
            models = self.ollama_client.list_models(force=force)
        except OllamaClientError:
            return
        for model in models:
            if is_cloud_egress_provider("ollama", model):
                continue
            capabilities = ["chat", "streaming"]
            blocker = ""
            try:
                detail = self.ollama_client.show_model(model, force=force)
                # Keep probing /api/show for diagnostics and expose tools when
                # reported, without advertising vision until native wiring exists.
                if "tools" in detail.capabilities:
                    capabilities.append("tools")
            except OllamaClientError:
                blocker = "capacidades /api/show no disponibles"
            target = ModelTarget(
                target_id=model_target_id("ollama", model),
                provider="ollama",
                model=model,
                display_name=f"Ollama - {model}",
                origin=ModelTargetOrigin.DISCOVERED,
                scope=ModelTargetScope.LOCAL,
                ready=True,
                blocker=blocker,
                capabilities=tuple(capabilities),
                discovery_verified=True,
            )
            self._merge(targets, bindings, target, self._configured_alias("ollama", model))

    def _discover_endpoint_models(
        self,
        targets: dict[str, ModelTarget],
        bindings: dict[str, ModelTargetBinding],
    ) -> None:
        for profile in self.model_registry.iter_profiles():
            provider_name = profile.provider.lower()
            if not profile.enabled or provider_name in {"ollama", "llamacpp", "none", ""}:
                continue
            if provider_name != "anthropic" and not is_openai_compatible_provider(provider_name):
                continue
            if is_cloud_egress_profile(profile):
                if not self._cloud_contact_allowed(profile):
                    continue
                grant = EgressGrant(
                    component="provider",
                    destination=profile.base_url or f"https://api.{provider_name}.com",
                    purpose="model_inventory_discovery",
                    data_categories=("prompts",),
                    expires_at=time.time() + 60.0,
                )
                allowed, _ = authorize_component_egress(
                    grant,
                    privacy_strict=is_privacy_strict(
                        privacy_mode=str(getattr(self.settings, "model_privacy_mode", "") or "") or None
                    ),
                    category="prompts",
                    channel="provider",
                    destination=grant.destination,
                )
                if not allowed:
                    continue
            if not profile.runtime_ready():
                continue
            provider = self.provider_registry.get(profile.alias)
            if provider is None:
                continue
            try:
                discovered = provider.list_models()
            except Exception:
                self._set_endpoint_blocker(
                    targets,
                    profile,
                    "inventario /models no disponible",
                )
                continue
            configured_seen = False
            for item in discovered:
                if item.model == profile.model:
                    configured_seen = True
                target = self._discovered_endpoint_target(profile, item)
                self._merge(targets, bindings, target, profile.alias)
            if not configured_seen:
                self._set_endpoint_blocker(
                    targets,
                    profile,
                    "modelo configurado no anunciado por /models",
                )

    @staticmethod
    def _set_endpoint_blocker(
        targets: dict[str, ModelTarget],
        profile: ModelProfile,
        blocker: str,
    ) -> None:
        target_id = model_target_id(profile.provider, _inventory_model(profile.provider, profile.model))
        current = targets.get(target_id)
        if current is not None and not current.ready:
            targets[target_id] = replace(current, blocker=blocker, capabilities=())

    @staticmethod
    def _discovered_endpoint_target(profile: ModelProfile, item: ProviderModelInfo) -> ModelTarget:
        scope = ModelTargetScope.CLOUD if is_cloud_egress_profile(profile) else ModelTargetScope.LOCAL
        return ModelTarget(
            target_id=model_target_id(profile.provider, item.model),
            provider=profile.provider.lower(),
            model=item.model,
            display_name=item.display_name or f"{provider_display_name(profile.provider)} - {item.model}",
            origin=ModelTargetOrigin.DISCOVERED,
            scope=scope,
            ready=True,
            capabilities=tuple(dict.fromkeys(item.capabilities)),
            discovery_verified=True,
        )

    @staticmethod
    def _merge(
        targets: dict[str, ModelTarget],
        bindings: dict[str, ModelTargetBinding],
        incoming: ModelTarget,
        profile_alias: str,
    ) -> None:
        current = targets.get(incoming.target_id)
        if current is None:
            targets[incoming.target_id] = incoming
            bindings[incoming.target_id] = ModelTargetBinding(incoming, profile_alias)
            return
        origin = (
            ModelTargetOrigin.CONFIGURED
            if ModelTargetOrigin.CONFIGURED in {current.origin, incoming.origin}
            else ModelTargetOrigin.DISCOVERED
        )
        preferred = current if current.origin is ModelTargetOrigin.CONFIGURED else incoming
        if incoming.origin is ModelTargetOrigin.DISCOVERED and incoming.ready:
            capabilities = incoming.capabilities
        elif current.origin is ModelTargetOrigin.DISCOVERED and current.ready:
            capabilities = current.capabilities
        else:
            capabilities = tuple(dict.fromkeys((*current.capabilities, *incoming.capabilities)))
        merged = replace(
            preferred,
            origin=origin,
            ready=current.ready or incoming.ready,
            blocker="" if current.ready or incoming.ready else (current.blocker or incoming.blocker),
            # A successful discovery is authoritative. Provider-level defaults
            # describe possibilities, not capabilities of this concrete model.
            capabilities=capabilities,
            discovery_verified=current.discovery_verified or incoming.discovery_verified,
        )
        targets[incoming.target_id] = merged
        existing_alias = bindings.get(incoming.target_id, ModelTargetBinding(merged)).profile_alias
        bindings[incoming.target_id] = ModelTargetBinding(merged, existing_alias or profile_alias)

    def _configured_alias(self, provider: str, model: str) -> str:
        target_id = model_target_id(provider, _inventory_model(provider, model))
        provider_fallback = ""
        for profile in self.model_registry.iter_profiles():
            if not profile.is_configured():
                continue
            if profile.provider.lower() == provider.lower() and not provider_fallback:
                provider_fallback = profile.alias
            profile_target_id = model_target_id(
                profile.provider,
                _inventory_model(profile.provider, profile.model),
            )
            if profile_target_id == target_id:
                return profile.alias
        return provider_fallback

    def _cloud_contact_allowed(self, profile: ModelProfile) -> bool:
        if self._cloud_contact_policy is not None:
            return bool(self._cloud_contact_policy(profile))
        return cloud_egress_allowed(
            privacy_mode=str(getattr(self.settings, "model_privacy_mode", "")),
            allow_cloud_fallback=bool(getattr(self.settings, "allow_cloud_fallback", False)),
            ask_before_cloud=bool(getattr(self.settings, "ask_before_cloud", True)),
        )

    def _cloud_selectable_allowed(self) -> bool:
        return cloud_capability_allowed(
            privacy_mode=str(getattr(self.settings, "model_privacy_mode", "")),
            allow_cloud_fallback=bool(getattr(self.settings, "allow_cloud_fallback", False)),
        )


def _inventory_model(provider: str, model: str) -> str:
    normalized = str(model or "").strip()
    if str(provider or "").strip().lower() == "ollama" and ":" not in normalized:
        return f"{normalized}:latest"
    return normalized
