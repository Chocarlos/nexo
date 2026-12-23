from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlparse

from nexo.contracts import ReasoningEffort, effort_to_budget
from nexo.llamacpp_profiles import apply_llamacpp_profile, normalize_llamacpp_profile_name

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - fallback para entornos minimos
    yaml = None


LOGGER = logging.getLogger(__name__)
LOCAL_OPENAI_COMPATIBLE_PROVIDERS = {"openai_compatible_local", "lmstudio", "jan"}
LOCAL_PROVIDERS = {"ollama", "local", "llamacpp", *LOCAL_OPENAI_COMPATIBLE_PROVIDERS}
# Providers cloud con nombre nativo (Ola A1, T-INTEGRACION-ARNES): viajan por el
# adaptador openai_compatible y quedan gated por la clasificacion de egress
# (string-match sobre dominios publicos https). Presets verificados contra la doc
# oficial de cada provider el 2026-10-24; re-verificar si un endpoint cambia.
NAMED_CLOUD_PROVIDERS = {
    "deepseek",
    "moonshot",
    "xai",
    "qwen",
    "minimax",
    "zai",
    "gemini",
    "openrouter",
}
CLOUD_PROVIDERS = {"anthropic", "openai", "openai_compatible", "openai_compatible_cloud", *NAMED_CLOUD_PROVIDERS}
OLLAMA_CLOUD_MODEL_SUFFIXES = ("-cloud",)
OPENAI_COMPATIBLE_PROVIDERS = {
    "openai_compatible",
    "openai_compatible_cloud",
    *LOCAL_OPENAI_COMPATIBLE_PROVIDERS,
    *NAMED_CLOUD_PROVIDERS,
}
ALLOWED_PROVIDERS = {"none", *LOCAL_PROVIDERS, *CLOUD_PROVIDERS}
MCP_CLIENT_NAMES = {"opencode", "open-code", "open_code", "cursor", "vscode", "vs_code", "antigravity"}
ALLOWED_PROMPT_PROFILES = {"terse", "standard", "structured"}
ALLOWED_SELECTION_MODES = {"auto", "manual"}
MODEL_PROFILE_KEYS = {
    "provider",
    "model",
    "model_id",
    "enabled",
    "base_url",
    "api_key_env",
    "max_context_tokens",
    "reserved_reasoning_tokens",
    "max_output_tokens",
    "prefer_cloud_for_tasks",
    "prompt_profile",
    "supports_prompt_caching",
    "prompt_cache_header",
    "performance_profile",
    "advanced",
}
MODEL_SELECTION_KEYS = {
    "mode",
    "default_backend",
    "allow_runtime_switching",
    "fallback_order",
}


def _resolve_credential(env_name: str, *, decision_authorized: bool | None = None) -> str:
    """Env first, then the secure CredentialStore. Lazy import keeps models.py
    importable in minimal environments and avoids cycles."""
    try:
        from nexo.egress_policy import is_privacy_strict

        if is_privacy_strict() or decision_authorized is False:
            return ""
    except ImportError:
        if os.getenv("NEXO_MODEL_PRIVACY_MODE", "").strip().lower() == "privacy_strict" or decision_authorized is False:
            return ""
    from_env = os.getenv(env_name, "").strip()
    if from_env:
        return from_env
    try:
        from nexo.credentials import resolve_api_key

        return resolve_api_key(env_name, decision_authorized=decision_authorized)
    except Exception:
        return ""


@dataclass(frozen=True)
class ModelSelectionConfig:
    mode: str = "auto"
    default_backend: str = "local_default"
    allow_runtime_switching: bool = True
    fallback_order: tuple[str, ...] = ("local_fast", "local_default", "cloud_fallback")

    def normalized(self, aliases: tuple[str, ...]) -> ModelSelectionConfig:
        known = set(aliases)
        default_backend = self.default_backend if self.default_backend in known else "local_default"
        fallback: list[str] = []
        for alias in self.fallback_order:
            if alias in known and alias not in fallback:
                fallback.append(alias)
        for alias in ("local_fast", "local_default", "cloud_fallback"):
            if alias in known and alias not in fallback:
                fallback.append(alias)
        return ModelSelectionConfig(
            mode=self.mode if self.mode in ALLOWED_SELECTION_MODES else "auto",
            default_backend=default_backend,
            allow_runtime_switching=bool(self.allow_runtime_switching),
            fallback_order=tuple(fallback),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "default_backend": self.default_backend,
            "allow_runtime_switching": self.allow_runtime_switching,
            "fallback_order": list(self.fallback_order),
        }


@dataclass(frozen=True)
class ModelProfile:
    provider: str
    model: str
    alias: str = ""
    enabled: bool = True
    base_url: str = ""
    api_key_env: str = ""
    max_context_tokens: int = 0
    reserved_reasoning_tokens: int = 0
    max_output_tokens: int = 0
    prefer_cloud_for_tasks: tuple[str, ...] = ()
    prompt_profile: str = "standard"
    supports_prompt_caching: bool = False
    prompt_cache_header: str = ""
    performance_profile: str = ""
    advanced: dict[str, object] = field(default_factory=dict)

    def with_alias(self, alias: str) -> ModelProfile:
        return self if self.alias == alias else replace(self, alias=alias)

    def is_configured(self) -> bool:
        return self.provider not in {"", "none"} and bool(self.model)

    def credential_env_name(self) -> str:
        if self.api_key_env:
            return self.api_key_env
        if self.provider.lower() == "anthropic":
            return "ANTHROPIC_API_KEY"
        return ""

    def runtime_ready(self) -> bool:
        if not self.enabled:
            return False
        if not self.is_configured():
            return False
        provider = self.provider.lower()
        if provider == "llamacpp":
            return bool(self.base_url) and _is_local_base_url(self.base_url)
        if provider in OPENAI_COMPATIBLE_PROVIDERS or provider == "openai":
            if not self.base_url:
                return False
        if provider in CLOUD_PROVIDERS:
            from nexo.egress_policy import is_privacy_strict

            if is_privacy_strict():
                return False
            credential_env = self.credential_env_name()
            if not self.base_url or not credential_env:
                return False
            return bool(_resolve_credential(credential_env))
        if provider in LOCAL_OPENAI_COMPATIBLE_PROVIDERS and self.api_key_env:
            return bool(_resolve_credential(self.api_key_env))
        return True

    def runtime_blocker(self) -> str:
        if not self.enabled:
            return "desactivado por configuracion"
        if not self.is_configured():
            return "perfil desconfigurado"
        provider = self.provider.lower()
        if provider == "llamacpp":
            if not self.base_url:
                return "base_url faltante"
            if not _is_local_base_url(self.base_url):
                return "base_url debe ser local/loopback"
            return ""
        if provider in OPENAI_COMPATIBLE_PROVIDERS or provider == "openai":
            if not self.base_url:
                return "base_url faltante"
        if provider in CLOUD_PROVIDERS:
            from nexo.egress_policy import is_privacy_strict

            if is_privacy_strict():
                return "bloqueado por privacy_strict"
            if not self.base_url:
                return "base_url faltante"
            credential_env = self.credential_env_name()
            if not credential_env:
                return "api_key_env faltante"
            if not _resolve_credential(credential_env):
                return f"credencial {credential_env} no disponible (env o /keys)"
        if (
            provider in LOCAL_OPENAI_COMPATIBLE_PROVIDERS
            and self.api_key_env
            and not _resolve_credential(self.api_key_env)
        ):
            return f"credencial {self.api_key_env} no disponible (env o /keys)"
        return ""

    def reasoning_budget_tokens(self, effort: ReasoningEffort) -> int:
        baseline = self.reserved_reasoning_tokens or _default_reasoning_tokens(self.provider, self.max_context_tokens)
        budget = max(0, int(round(baseline * effort_to_budget(effort).reasoning_token_fraction)))
        if self.max_context_tokens > 0:
            return min(budget, max(256, self.max_context_tokens // 3))
        return budget

    def output_budget_tokens(self) -> int:
        budget = self.max_output_tokens if self.max_output_tokens > 0 else _default_output_tokens(self.provider)
        if self.max_context_tokens > 0:
            return min(budget, max(256, self.max_context_tokens // 3))
        return budget

    def to_dict(self, *, cloud_allowed: bool = True) -> dict[str, object]:
        cloud = is_cloud_egress_profile(self)
        blocked = cloud and not cloud_allowed
        return {
            "alias": self.alias,
            "provider": self.provider,
            "provider_scope": "cloud" if cloud else "local",
            "model": self.model,
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key_env": self.credential_env_name(),
            "max_context_tokens": self.max_context_tokens,
            "reserved_reasoning_tokens": self.reserved_reasoning_tokens,
            "max_output_tokens": self.max_output_tokens,
            "prefer_cloud_for_tasks": list(self.prefer_cloud_for_tasks),
            "prompt_profile": self.prompt_profile,
            "supports_prompt_caching": self.supports_prompt_caching,
            "prompt_cache_header": self.prompt_cache_header,
            "performance_profile": self.performance_profile,
            "advanced": dict(self.advanced),
            "configured": self.is_configured(),
            "runtime_ready": not blocked and self.runtime_ready(),
            "runtime_blocker": "perfil cloud bloqueado por politica local-first" if blocked else self.runtime_blocker(),
        }


@dataclass(frozen=True)
class ModelRegistry:
    local_default: ModelProfile
    local_fast: ModelProfile
    cloud_fallback: ModelProfile
    extra_profiles: tuple[ModelProfile, ...] = ()
    selection: ModelSelectionConfig = field(default_factory=ModelSelectionConfig)
    source_files: tuple[str, ...] = ()
    load_errors: tuple[str, ...] = ()
    _profiles_by_alias: dict[str, ModelProfile] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        canonical = [
            self.local_default.with_alias("local_default"),
            self.local_fast.with_alias("local_fast"),
            self.cloud_fallback.with_alias("cloud_fallback"),
        ]
        extras: list[ModelProfile] = []
        seen = {profile.alias for profile in canonical}
        for profile in self.extra_profiles:
            alias = profile.alias.strip()
            if not alias or alias in seen:
                continue
            extras.append(profile.with_alias(alias))
            seen.add(alias)
        object.__setattr__(self, "local_default", canonical[0])
        object.__setattr__(self, "local_fast", canonical[1])
        object.__setattr__(self, "cloud_fallback", canonical[2])
        object.__setattr__(self, "extra_profiles", tuple(extras))
        profiles_by_alias = {profile.alias: profile for profile in [*canonical, *extras]}
        object.__setattr__(self, "_profiles_by_alias", profiles_by_alias)
        object.__setattr__(self, "selection", self.selection.normalized(tuple(profiles_by_alias)))

    @classmethod
    def load(cls, config_path: Path, fallback_model: str) -> ModelRegistry:
        if not config_path.exists():
            return cls.default(fallback_model)

        raw_text = config_path.read_text(encoding="utf-8")
        if yaml is None:
            LOGGER.warning(
                "models.yaml parser fallback activo: PyYAML no esta instalado. "
                "Evita anchors, mappings inline complejos y anidamiento profundo."
            )
        try:
            data = _load_yaml_like(raw_text)
        except ValueError as exc:
            if yaml is None:
                raise RuntimeError("PyYAML is required for models.yaml. Install it with: pip install pyyaml") from exc
            raise
        _validate_profiles_payload(data)
        registry = cls.from_payload(
            data,
            fallback_model=fallback_model,
            source_files=(str(config_path),),
        )
        diagnostics = ModelConfigValidator().validate_registry(registry)
        for issue in diagnostics:
            LOGGER.warning("models.yaml %s: %s", issue.severity, issue.message)
        return registry

    @classmethod
    def from_payload(
        cls,
        data: dict[str, object] | None,
        *,
        fallback_model: str,
        source_files: tuple[str, ...] = (),
        load_errors: tuple[str, ...] = (),
    ) -> ModelRegistry:
        payload = dict(data or {})
        selection = _selection_from_dict(payload.get("model_selection"))
        profiles: dict[str, ModelProfile] = {}
        for alias, raw in payload.items():
            normalized_alias = str(alias).strip()
            if normalized_alias == "model_selection":
                continue
            profiles[normalized_alias] = _profile_from_dict(
                normalized_alias,
                raw if isinstance(raw, dict) else None,
                fallback_model if normalized_alias != "cloud_fallback" else "",
                default_provider=_default_provider_for_alias(normalized_alias),
            )
        local_default = profiles.get("local_default") or ModelProfile(
            provider="ollama", model=fallback_model, alias="local_default"
        )
        local_fast = profiles.get("local_fast") or ModelProfile(
            provider="ollama", model=fallback_model, alias="local_fast"
        )
        cloud_fallback = profiles.get("cloud_fallback") or ModelProfile(
            provider="none", model="", alias="cloud_fallback"
        )
        extras = tuple(
            profile
            for alias, profile in profiles.items()
            if alias not in {"local_default", "local_fast", "cloud_fallback"}
        )
        return cls(
            local_default=local_default,
            local_fast=local_fast,
            cloud_fallback=cloud_fallback,
            extra_profiles=extras,
            selection=selection,
            source_files=source_files,
            load_errors=load_errors,
        )

    @classmethod
    def default(cls, fallback_model: str) -> ModelRegistry:
        return cls.from_payload({}, fallback_model=fallback_model)

    def resolve(self, alias: str) -> ModelProfile:
        return self._profiles_by_alias[alias]

    def get(self, alias: str, default: ModelProfile | None = None) -> ModelProfile | None:
        return self._profiles_by_alias.get(alias, default)

    def aliases(self) -> tuple[str, ...]:
        return tuple(self._profiles_by_alias)

    def iter_profiles(self) -> tuple[ModelProfile, ...]:
        return tuple(self._profiles_by_alias.values())

    def diagnostics(self) -> tuple[ModelConfigIssue, ...]:
        return ModelConfigValidator().validate_registry(self)

    def egress_policy(
        self,
        *,
        privacy_mode: str = "local_first",
        allow_cloud_fallback: bool = False,
        ask_before_cloud: bool = True,
    ) -> dict[str, object]:
        cloud = self.cloud_fallback
        privacy = str(privacy_mode or "local_first").strip().lower()
        cloud_scope = (
            "cloud"
            if is_cloud_egress_profile(cloud)
            else ("local" if is_local_provider(cloud.provider) else "disabled")
        )
        cloud_profiles = tuple(
            (alias, profile)
            for alias, profile in self._profiles_by_alias.items()
            if is_cloud_egress_profile(profile) and profile.is_configured()
        )
        cloud_allowed = cloud_capability_allowed(privacy_mode=privacy, allow_cloud_fallback=allow_cloud_fallback)
        ready_cloud_aliases = tuple(
            alias for alias, profile in cloud_profiles if cloud_allowed and profile.runtime_ready()
        )
        fallback = cloud.to_dict(cloud_allowed=cloud_allowed)
        can_use_cloud = bool(ready_cloud_aliases)
        return {
            "privacy_mode": privacy,
            "cloud_fallback_configured": cloud.is_configured(),
            "cloud_fallback_provider_scope": cloud_scope,
            "cloud_fallback_runtime_ready": fallback["runtime_ready"],
            "cloud_fallback_blocker": fallback["runtime_blocker"],
            "configured_cloud_profiles": [alias for alias, _ in cloud_profiles],
            "runtime_ready_cloud_profiles": list(ready_cloud_aliases),
            "cloud_fallback_allowed": can_use_cloud,
            "cloud_requires_approval": can_use_cloud and bool(ask_before_cloud),
            "cloud_egress_without_additional_approval": can_use_cloud and not bool(ask_before_cloud),
            "local_only_now": not (can_use_cloud and not bool(ask_before_cloud)),
        }

    def to_dict(self, *, cloud_allowed: bool = True) -> dict[str, object]:
        return {
            alias: profile.to_dict(cloud_allowed=cloud_allowed) for alias, profile in self._profiles_by_alias.items()
        }


@dataclass(frozen=True)
class ModelConfigIssue:
    severity: str
    profile: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "profile": self.profile,
            "field": self.field,
            "message": self.message,
        }


class ModelConfigValidator:
    def validate_registry(self, registry: ModelRegistry) -> tuple[ModelConfigIssue, ...]:
        issues: list[ModelConfigIssue] = []
        for alias in registry.aliases():
            profile = registry.resolve(alias)
            issues.extend(self.validate_profile(alias, profile))
        return tuple(issues)

    def validate_profile(self, name: str, profile: ModelProfile) -> tuple[ModelConfigIssue, ...]:
        issues: list[ModelConfigIssue] = []
        provider = profile.provider.strip().lower()
        if provider not in ALLOWED_PROVIDERS:
            issues.append(_issue(name, "provider", _provider_not_allowed_message(provider)))
        if provider != "none" and not profile.model.strip():
            issues.append(_issue(name, "model", "model debe ser un string no vacio."))
        if profile.max_context_tokens < 0:
            issues.append(_issue(name, "max_context_tokens", "max_context_tokens debe ser positivo o cero."))
        if profile.reserved_reasoning_tokens < 0:
            issues.append(
                _issue(name, "reserved_reasoning_tokens", "reserved_reasoning_tokens debe ser positivo o cero.")
            )
        if profile.max_output_tokens < 0:
            issues.append(_issue(name, "max_output_tokens", "max_output_tokens debe ser positivo o cero."))
        if profile.max_context_tokens > 0:
            reserved = max(0, profile.reserved_reasoning_tokens)
            output = max(0, profile.max_output_tokens)
            if reserved + output >= profile.max_context_tokens:
                issues.append(
                    _issue(
                        name,
                        "token_budget",
                        "reserved_reasoning_tokens + max_output_tokens debe quedar por debajo del contexto.",
                    )
                )
        if profile.prompt_profile not in ALLOWED_PROMPT_PROFILES:
            issues.append(_issue(name, "prompt_profile", f"prompt_profile no permitido: {profile.prompt_profile!r}"))
        if not isinstance(profile.prefer_cloud_for_tasks, tuple):
            issues.append(_issue(name, "prefer_cloud_for_tasks", "prefer_cloud_for_tasks debe ser lista/tupla."))
        if provider == "llamacpp":
            if not profile.base_url:
                issues.append(_issue(name, "base_url", "llama.cpp requiere base_url."))
            elif not _is_local_base_url(profile.base_url):
                issues.append(_issue(name, "base_url", "llama.cpp requiere base_url loopback/local."))
        if provider in OPENAI_COMPATIBLE_PROVIDERS or provider == "openai":
            if not profile.base_url:
                issues.append(_issue(name, "base_url", "provider compatible con OpenAI requiere base_url."))
        if (
            provider in LOCAL_OPENAI_COMPATIBLE_PROVIDERS
            and profile.base_url
            and not _is_local_base_url(profile.base_url)
        ):
            issues.append(
                _issue(name, "base_url", "provider local compatible con OpenAI requiere base_url loopback/local.")
            )
        if provider in CLOUD_PROVIDERS:
            if not profile.credential_env_name():
                issues.append(_issue(name, "api_key_env", "provider cloud activo requiere api_key_env."))
            if not profile.base_url:
                issues.append(_issue(name, "base_url", "provider cloud activo requiere base_url."))
        if provider == "ollama" and is_ollama_cloud_model(profile.model):
            issues.append(
                _issue(
                    name,
                    "model",
                    "modelo Ollama cloud requiere politica cloud/egress; no debe tratarse como backend local puro.",
                )
            )
        if name == "cloud_fallback" and provider not in {
            "none",
            *CLOUD_PROVIDERS,
            "ollama",
            "llamacpp",
            *LOCAL_OPENAI_COMPATIBLE_PROVIDERS,
        }:
            issues.append(_issue(name, "cloud_fallback", "cloud_fallback usa provider incompatible."))
        return tuple(issues)


def _issue(profile: str, field: str, message: str, *, severity: str = "warning") -> ModelConfigIssue:
    return ModelConfigIssue(severity=severity, profile=profile, field=field, message=message)


def _provider_not_allowed_message(provider: str) -> str:
    if provider in MCP_CLIENT_NAMES:
        return (
            f"usa provider no permitido: {provider!r}. "
            f"{provider} es un cliente MCP/editor, no un provider de modelo; "
            "configuralo en integrations/editors o usa nexo.editor_integrations."
        )
    return f"usa provider no permitido: {provider!r}."


def _selection_from_dict(raw: object) -> ModelSelectionConfig:
    if not isinstance(raw, dict):
        return ModelSelectionConfig()
    mode = str(raw.get("mode", "auto")).strip().lower() or "auto"
    default_backend = str(raw.get("default_backend", "local_default")).strip() or "local_default"
    allow_runtime_switching = _parse_bool(raw.get("allow_runtime_switching"), default=True)
    fallback_order = _parse_task_preferences(raw.get("fallback_order")) or ModelSelectionConfig().fallback_order
    return ModelSelectionConfig(
        mode=mode if mode in ALLOWED_SELECTION_MODES else "auto",
        default_backend=default_backend,
        allow_runtime_switching=allow_runtime_switching,
        fallback_order=fallback_order,
    )


def _profile_from_dict(
    alias: str,
    raw: dict[str, object] | None,
    fallback_model: str,
    *,
    default_provider: str,
) -> ModelProfile:
    if not raw:
        return ModelProfile(
            provider=default_provider, model=fallback_model, alias=alias, enabled=default_provider != "none"
        )
    provider = str(raw.get("provider", default_provider)).strip().lower() or default_provider
    model = str(raw.get("model", raw.get("model_id", fallback_model))).strip()
    base_url = str(raw.get("base_url", "")).strip() or _default_base_url(provider)
    api_key_env = str(raw.get("api_key_env", "")).strip() or _default_api_key_env(provider)
    max_context_tokens = _parse_int(raw.get("max_context_tokens"), default=0)
    reserved_reasoning_tokens = _parse_int(
        raw.get("reserved_reasoning_tokens"),
        default=_default_reasoning_tokens(provider, max_context_tokens),
    )
    max_output_tokens = _parse_int(raw.get("max_output_tokens"), default=_default_output_tokens(provider))
    prefer_cloud_for_tasks = _parse_task_preferences(raw.get("prefer_cloud_for_tasks"))
    prompt_profile = _parse_prompt_profile(raw.get("prompt_profile"))
    supports_prompt_caching = _parse_bool(raw.get("supports_prompt_caching"), default=False)
    prompt_cache_header = str(raw.get("prompt_cache_header", "")).strip()
    enabled = _parse_bool(raw.get("enabled"), default=provider != "none")
    performance_profile = ""
    advanced = _parse_advanced(raw.get("advanced"))
    if provider == "llamacpp":
        performance_profile = normalize_llamacpp_profile_name(raw.get("performance_profile", "balanced"))
        max_context_tokens, reserved_reasoning_tokens, max_output_tokens, advanced = apply_llamacpp_profile(
            performance_profile=performance_profile,
            max_context_tokens=max_context_tokens,
            reserved_reasoning_tokens=reserved_reasoning_tokens,
            max_output_tokens=max_output_tokens,
            advanced=advanced,
        )
    return ModelProfile(
        alias=alias,
        provider=provider,
        model=model,
        enabled=enabled,
        base_url=base_url,
        api_key_env=api_key_env,
        max_context_tokens=max_context_tokens,
        reserved_reasoning_tokens=reserved_reasoning_tokens,
        max_output_tokens=max_output_tokens,
        prefer_cloud_for_tasks=prefer_cloud_for_tasks,
        prompt_profile=prompt_profile,
        supports_prompt_caching=supports_prompt_caching,
        prompt_cache_header=prompt_cache_header,
        performance_profile=performance_profile,
        advanced=advanced,
    )


def _validate_profiles_payload(data: object) -> None:
    if not isinstance(data, dict):
        raise ValueError("models.yaml debe contener un mapping de perfiles.")
    for name, raw in data.items():
        normalized = str(name).strip()
        if normalized == "model_selection":
            _validate_selection_payload(raw)
            continue
        _validate_profile(normalized, raw)


def _validate_selection_payload(raw: object) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("models.yaml model_selection debe ser un mapping.")
    unknown = sorted(str(key) for key in raw if str(key) not in MODEL_SELECTION_KEYS)
    if unknown:
        raise ValueError("models.yaml model_selection contiene campo(s) desconocidos: " + ", ".join(unknown) + ".")
    mode = str(raw.get("mode", "auto")).strip().lower()
    if mode and mode not in ALLOWED_SELECTION_MODES:
        raise ValueError(f"models.yaml model_selection usa mode no permitido: {mode!r}.")


def _validate_profile(name: str, raw: object) -> None:
    if not isinstance(raw, dict):
        raise ValueError(f"models.yaml perfil {name} debe ser un mapping.")
    unknown = sorted(str(key) for key in raw if str(key) not in MODEL_PROFILE_KEYS)
    if unknown:
        raise ValueError(f"models.yaml perfil {name} contiene campo(s) desconocidos: {', '.join(unknown)}.")
    provider = str(raw.get("provider", "")).strip().lower()
    if not provider:
        raise ValueError(f"models.yaml perfil {name} requiere provider.")
    if provider not in ALLOWED_PROVIDERS:
        raise ValueError(f"models.yaml perfil {name} {_provider_not_allowed_message(provider)}")
    model = str(raw.get("model", raw.get("model_id", ""))).strip()
    if provider != "none" and not model:
        raise ValueError(f"models.yaml perfil {name} requiere model.")
    base_url = str(raw.get("base_url", "")).strip()
    if provider == "llamacpp" and base_url and not _is_local_base_url(base_url):
        raise ValueError(f"models.yaml perfil {name} requiere base_url local/loopback para provider {provider}.")
    if provider in LOCAL_OPENAI_COMPATIBLE_PROVIDERS and base_url and not _is_local_base_url(base_url):
        raise ValueError(f"models.yaml perfil {name} requiere base_url local/loopback para provider {provider}.")
    if "model" in raw and "model_id" in raw and str(raw.get("model")) != str(raw.get("model_id")):
        raise ValueError(f"models.yaml perfil {name} no debe mezclar model y model_id con valores distintos.")
    for field_name in ("max_context_tokens", "reserved_reasoning_tokens", "max_output_tokens"):
        if field_name in raw and _parse_int(raw.get(field_name), default=-1) < 0:
            raise ValueError(f"models.yaml perfil {name} tiene {field_name} invalido.")


def _load_yaml_like(raw_text: str) -> dict[str, dict[str, object]]:
    if yaml is not None:
        loaded = yaml.safe_load(raw_text) or {}
        if not isinstance(loaded, dict):
            raise ValueError("models.yaml debe contener un mapping top-level")
        return loaded

    data: dict[str, dict[str, object]] = {}
    current_key: str | None = None
    current_list_key: str | None = None
    for raw_line in raw_text.splitlines():
        line = _strip_inline_comment(raw_line.rstrip())
        if not line or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0:
            if not stripped.endswith(":"):
                raise ValueError(f"solo se soportan secciones top-level, linea: {stripped}")
            current_key = stripped[:-1].strip()
            if not current_key:
                raise ValueError("seccion top-level vacia")
            data[current_key] = {}
            current_list_key = None
            continue
        if current_key and indent >= 2 and stripped.startswith("- "):
            if not current_list_key:
                raise ValueError(f"lista sin clave asociada en seccion {current_key}")
            current_existing = data[current_key].get(current_list_key)
            if current_existing == "" or current_existing is None:
                data[current_key][current_list_key] = []
            current_values = data[current_key][current_list_key]
            if isinstance(current_values, list):
                current_values.append(_parse_scalar(stripped[2:].strip()))
            continue
        if current_key and indent == 2 and ":" in stripped:
            key, value = stripped.split(":", 1)
            normalized_key = key.strip()
            normalized_value = value.strip()
            if not normalized_key:
                raise ValueError(f"clave vacia en seccion {current_key}")
            if normalized_value:
                data[current_key][normalized_key] = _parse_scalar(normalized_value)
                current_list_key = None
            else:
                data[current_key][normalized_key] = ""
                current_list_key = normalized_key
            continue
        if indent > 2:
            raise ValueError(f"estructura anidada no soportada: {stripped}")
        raise ValueError(f"linea no soportada: {stripped}")
    return data


def _strip_inline_comment(raw_line: str) -> str:
    in_single = False
    in_double = False
    for index, char in enumerate(raw_line):
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif char == "#" and not in_single and not in_double:
            before = raw_line[index - 1] if index > 0 else " "
            if before.isspace():
                return raw_line[:index].rstrip()
    return raw_line.rstrip()


def _parse_scalar(raw_value: str) -> object:
    value = raw_value.strip()
    if not value:
        return ""
    if value.startswith("{"):
        raise ValueError("mappings inline no soportados por parser fallback")
    if value.startswith("["):
        if not value.endswith("]"):
            raise ValueError("lista inline incompleta")
        body = value[1:-1].strip()
        if not body:
            return []
        return [_parse_scalar(part.strip()) for part in _split_inline_list(body)]
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    return value


def _split_inline_list(body: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    escape = False
    for char in body:
        if escape:
            current.append(char)
            escape = False
            continue
        if char == "\\" and (in_single or in_double):
            current.append(char)
            escape = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            current.append(char)
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            current.append(char)
            continue
        if char == "," and not in_single and not in_double:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if in_single or in_double:
        raise ValueError("lista inline con comillas sin cerrar")
    parts.append("".join(current))
    return parts


def _parse_int(raw_value: object, *, default: int) -> int:
    if raw_value is None or raw_value == "":
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _parse_task_preferences(raw_value: object) -> tuple[str, ...]:
    if raw_value is None or raw_value == "":
        return ()
    if isinstance(raw_value, str):
        values = [part.strip() for part in raw_value.split(",")]
        return tuple(value for value in values if value)
    if isinstance(raw_value, list):
        return tuple(str(item).strip() for item in raw_value if str(item).strip())
    if isinstance(raw_value, tuple):
        return tuple(str(item).strip() for item in raw_value if str(item).strip())
    return ()


def _parse_bool(raw_value: object, *, default: bool) -> bool:
    if raw_value in (None, ""):
        return default
    if isinstance(raw_value, bool):
        return raw_value
    return str(raw_value).strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _parse_prompt_profile(raw_value: object) -> str:
    normalized = str(raw_value or "standard").strip().lower()
    if normalized in ALLOWED_PROMPT_PROFILES:
        return normalized
    return "standard"


def _parse_advanced(raw_value: object) -> dict[str, object]:
    if isinstance(raw_value, dict):
        return {str(key): value for key, value in raw_value.items()}
    return {}


def is_cloud_provider(provider: str) -> bool:
    return str(provider or "").strip().lower() in CLOUD_PROVIDERS


def is_ollama_cloud_model(model: str) -> bool:
    normalized = str(model or "").strip().lower()
    if not normalized:
        return False
    tag = normalized.rsplit(":", 1)[-1]
    return any(tag.endswith(suffix) for suffix in OLLAMA_CLOUD_MODEL_SUFFIXES)


def is_cloud_egress_provider(provider: str, model: str = "", *, base_url: str = "") -> bool:
    normalized = str(provider or "").strip().lower()
    if is_cloud_provider(normalized):
        return True
    if normalized == "ollama":
        if is_ollama_cloud_model(model):
            return True
        # A15 (informe #25): un endpoint ollama remoto configurado es egress
        # aunque el modelo no lleve sufijo cloud: el transporte sale del host y
        # debe pasar por el mismo gate de visibilidad/aprobacion que cloud.
        remote_base = str(base_url or "").strip()
        if remote_base and not _is_local_base_url(remote_base):
            return True
    return False


def is_cloud_egress_profile(profile: ModelProfile) -> bool:
    return is_cloud_egress_provider(profile.provider, profile.model, base_url=profile.base_url)


def with_effective_ollama_profile(profile: ModelProfile, base_url: str) -> ModelProfile:
    endpoint = base_url.strip()
    if (
        profile.provider.strip().lower() == "ollama"
        and not profile.base_url.strip()
        and endpoint
        and not _is_local_base_url(endpoint)
    ):
        return replace(profile, base_url=endpoint)
    return profile


def with_effective_ollama_base_url(registry: ModelRegistry, base_url: str) -> ModelRegistry:
    """A15 (informe #25): estampa el endpoint efectivo de ollama (settings /
    OLLAMA_BASE_URL) en los perfiles ollama sin base_url explicita cuando ese
    endpoint es REMOTO, para que la clasificacion de egress los trate como
    cloud. Endpoint local o vacio: registry intacto (comportamiento previo)."""
    endpoint = str(base_url or "").strip()
    if not endpoint or _is_local_base_url(endpoint):
        return registry

    return ModelRegistry(
        local_default=with_effective_ollama_profile(registry.local_default, endpoint),
        local_fast=with_effective_ollama_profile(registry.local_fast, endpoint),
        cloud_fallback=with_effective_ollama_profile(registry.cloud_fallback, endpoint),
        extra_profiles=tuple(with_effective_ollama_profile(profile, endpoint) for profile in registry.extra_profiles),
        selection=registry.selection,
        source_files=registry.source_files,
        load_errors=registry.load_errors,
    )


def is_local_provider(provider: str) -> bool:
    normalized = str(provider or "").strip().lower()
    return normalized in LOCAL_PROVIDERS


# --- Política local-first de cloud: fuente ÚNICA de verdad -------------------
# La decisión "¿puedo usar cloud?" se descompone en DOS reglas distintas y
# legítimas que antes estaban duplicadas/inlineadas en 5+ sitios:
#   - capacidad: ¿la política permite cloud en absoluto? (no privacy_strict y allow)
#   - egress sin aprobación: capacidad Y ademas ask_before_cloud está desactivado.
# El routing usa "capacidad" (solo decide preferencia; el egress real se re-gatea
# después); el call-time usa "egress sin aprobación". Centralizarlas evita drift.


def cloud_capability_allowed(*, privacy_mode: str, allow_cloud_fallback: bool) -> bool:
    """¿La política permite cloud como capacidad (sin considerar la confirmación)?"""
    if str(privacy_mode or "").strip().lower() == "privacy_strict":
        return False
    return bool(allow_cloud_fallback)


def cloud_egress_allowed(*, privacy_mode: str, allow_cloud_fallback: bool, ask_before_cloud: bool) -> bool:
    """¿Se permite egress a cloud SIN aprobación adicional? (gate real de call-time)."""
    return cloud_capability_allowed(privacy_mode=privacy_mode, allow_cloud_fallback=allow_cloud_fallback) and not bool(
        ask_before_cloud
    )


# Aliases canónicos del registry (antes literales mágicos dispersos).
ALIAS_LOCAL_DEFAULT = "local_default"
ALIAS_LOCAL_FAST = "local_fast"
ALIAS_CLOUD_FALLBACK = "cloud_fallback"
# Alias "well-known opcional" (solo si el usuario lo define como extra_profile).
ALIAS_LOCAL_CPP = "local_cpp"


def is_openai_compatible_provider(provider: str) -> bool:
    normalized = str(provider or "").strip().lower()
    return normalized in OPENAI_COMPATIBLE_PROVIDERS or normalized == "openai"


def _default_provider_for_alias(alias: str) -> str:
    if alias == "cloud_fallback":
        return "none"
    return "ollama"


# Presets por defecto de los providers con nombre nativo (verificados contra la
# doc oficial de cada provider el 2026-10-24):
#   deepseek  https://api.deepseek.com                       (doc actual: sin /v1)
#   moonshot  https://api.moonshot.ai/v1
#   xai       https://api.x.ai/v1
#   qwen      https://dashscope.aliyuncs.com/compatible-mode/v1 (dominio legacy
#             vigente; los dominios por workspace de Aliyun son la alternativa)
#   minimax   https://api.minimax.io/v1                      (internacional; el
#             endpoint China legacy es api.minimax.chat/v1)
#   zai       https://api.z.ai/api/paas/v4
#   gemini    https://generativelanguage.googleapis.com/v1beta/openai
#   openrouter https://openrouter.ai/api/v1
NAMED_CLOUD_DEFAULTS: dict[str, tuple[str, str]] = {
    "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "moonshot": ("https://api.moonshot.ai/v1", "MOONSHOT_API_KEY"),
    "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY"),
    "minimax": ("https://api.minimax.io/v1", "MINIMAX_API_KEY"),
    "zai": ("https://api.z.ai/api/paas/v4", "ZAI_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}


def _default_base_url(provider: str) -> str:
    normalized = str(provider or "").strip().lower()
    if normalized == "anthropic":
        return "https://api.anthropic.com"
    if normalized == "lmstudio":
        return "http://127.0.0.1:1234/v1"
    if normalized == "jan":
        return "http://127.0.0.1:1337/v1"
    if normalized == "llamacpp":
        return "http://127.0.0.1:8080"
    preset = NAMED_CLOUD_DEFAULTS.get(normalized)
    return preset[0] if preset else ""


def _default_api_key_env(provider: str) -> str:
    normalized = str(provider or "").strip().lower()
    if normalized == "anthropic":
        return "ANTHROPIC_API_KEY"
    preset = NAMED_CLOUD_DEFAULTS.get(normalized)
    return preset[1] if preset else ""


def _is_local_base_url(base_url: str) -> bool:
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").strip().lower()
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback


def _default_reasoning_tokens(provider: str, max_context_tokens: int) -> int:
    normalized = provider.strip().lower()
    if normalized in CLOUD_PROVIDERS:
        return 25000
    if normalized == "llamacpp" and max_context_tokens >= 16000:
        return 5000
    return 4000


def _default_output_tokens(provider: str) -> int:
    normalized = provider.strip().lower()
    if normalized in CLOUD_PROVIDERS:
        return 8000
    if normalized == "llamacpp":
        return 3000
    return 4000
