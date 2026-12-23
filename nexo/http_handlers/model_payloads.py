from __future__ import annotations

import inspect

from nexo.http_contracts import redact_base_url
from nexo.input_validation import optional_bool
from nexo.model_benchmark import run_backend_benchmark
from nexo.models import cloud_capability_allowed
from nexo.redaction import redact_sensitive_text


def models_payload(handler) -> dict:
    registry = handler._model_registry()
    if registry is None:
        return {"available": False, "reason": "model registry no disponible en este runtime"}
    data = handler._models_static_public_payload(registry)
    for profile in data.values():
        if isinstance(profile, dict) and profile.get("base_url"):
            profile["base_url"] = redact_base_url(str(profile["base_url"]))
        if isinstance(profile, dict):
            profile.pop("api_key_env", None)
    return {
        "available": True,
        "models": data,
        "selection": models_selection_payload(handler, registry=registry),
        "availability_hint": (
            "configuration_ready/runtime_ready in /models reflect static profile configuration. "
            "Use /models/providers for live provider health."
        ),
        "egress_policy": registry.egress_policy(
            privacy_mode=handler.model_routing_policy.privacy_mode,
            allow_cloud_fallback=handler.model_routing_policy.allow_cloud_fallback,
            ask_before_cloud=handler.model_routing_policy.ask_before_cloud,
        ),
    }


def models_static_public_payload(registry, *, privacy_mode: str, allow_cloud_fallback: bool) -> dict:
    to_dict = registry.to_dict
    params = inspect.signature(to_dict).parameters
    accepts_cloud_allowed = "cloud_allowed" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_cloud_allowed:
        data = to_dict(
            cloud_allowed=cloud_capability_allowed(privacy_mode=privacy_mode, allow_cloud_fallback=allow_cloud_fallback)
        )
    else:
        data = to_dict()
    for profile in data.values():
        if isinstance(profile, dict):
            profile["configuration_ready"] = bool(profile.get("enabled")) and bool(profile.get("configured"))
            profile["runtime_health_checked"] = False
            profile.pop("api_key_env", None)
            if profile.get("base_url"):
                profile["base_url"] = redact_base_url(str(profile["base_url"]))
    return data


def models_status_payload(handler) -> dict:
    caller = handler._model_caller()
    if caller is None:
        return {"available": False, "reason": "model caller no disponible"}
    snapshot = caller.selection_snapshot()
    providers = snapshot.get("providers", []) if isinstance(snapshot, dict) else []
    return {
        "selection": snapshot.get("selection", {}) if isinstance(snapshot, dict) else {},
        "active": snapshot.get("active", {}) if isinstance(snapshot, dict) else {},
        "providers": [safe_provider_health_payload(item) for item in providers if isinstance(item, dict)],
        "last_justification": snapshot.get("last_justification", {}) if isinstance(snapshot, dict) else {},
    }


def models_providers_payload(handler) -> dict:
    caller = handler._model_caller()
    if caller is None:
        return {"available": False, "reason": "model caller no disponible"}
    return {"providers": [safe_provider_health_payload(item) for item in caller.provider_health_snapshot()]}


def models_selection_payload(handler, *, registry=None) -> dict:
    registry = registry or handler._model_registry()
    if registry is None:
        return {"available": False, "reason": "model registry no disponible"}
    selection = registry.selection.to_dict()
    active_alias = str(selection.get("default_backend", "") or "local_default")
    if active_alias not in registry.aliases():
        active_alias = "local_default" if "local_default" in registry.aliases() else next(iter(registry.aliases()), "")
    profile = registry.resolve(active_alias) if active_alias else None
    return {
        "selection": selection,
        "active": {
            "alias": active_alias,
            "provider": profile.provider if profile else "",
            "model": profile.model if profile else "",
            "performance_profile": profile.performance_profile if profile else "",
        },
        "providers": [],
    }


def switch_model(handler, body: dict) -> dict:
    registry = handler._model_registry()
    manager = handler._model_config_manager()
    caller = handler._model_caller()
    if registry is None:
        raise ValueError("model registry no disponible")
    alias = str(body.get("alias", body.get("model", ""))).strip()
    if alias not in registry.aliases():
        raise ValueError(f"alias invalido: {alias!r}")
    profile = registry.resolve(alias)
    from nexo.models import is_cloud_egress_profile

    if is_cloud_egress_profile(profile):
        from nexo.cloud_license_gate import cloud_profiles_block_reason

        reason = cloud_profiles_block_reason()
        if reason:
            return {"switched": False, "requires_approval": False, "reason": reason, "alias": alias}

    approved = optional_bool(body, "approved", default=False)
    if is_cloud_egress_profile(profile) and not approved:
        return {
            "switched": False,
            "requires_approval": True,
            "reason": "cambiar a un perfil cloud requiere aprobacion explicita (privacy local-first)",
            "alias": alias,
        }
    if manager is not None and caller is not None:
        manager.update_selection(mode="manual", default_backend=alias)
        updated_registry = manager.load_registry()
        if handler.engine is not None and hasattr(handler.engine, "_reload_model_registry"):
            handler.engine._reload_model_registry(updated_registry)
    return {
        "switched": True,
        "alias": alias,
        "provider": profile.provider,
        "model": profile.model,
        "base_url": redact_base_url(profile.base_url),
    }


def update_models_selection(handler, body: dict) -> dict:
    manager = handler._model_config_manager()
    caller = handler._model_caller()
    if manager is None or caller is None:
        raise ValueError("configuración de modelos no disponible")
    mode = body.get("mode")
    default_backend = body.get("default_backend")
    allow_runtime_switching = (
        optional_bool(body, "allow_runtime_switching", default=False) if "allow_runtime_switching" in body else None
    )
    fallback_order_raw = body.get("fallback_order")
    fallback_order = None
    if isinstance(fallback_order_raw, list):
        fallback_order = tuple(str(item).strip() for item in fallback_order_raw if str(item).strip())
    manager.update_selection(
        mode=str(mode).strip().lower() if mode is not None else None,
        default_backend=str(default_backend).strip() if default_backend is not None else None,
        allow_runtime_switching=allow_runtime_switching,
        fallback_order=fallback_order,
    )
    updated_registry = manager.load_registry()
    if handler.engine is not None and hasattr(handler.engine, "_reload_model_registry"):
        handler.engine._reload_model_registry(updated_registry)
    return models_selection_payload(handler, registry=updated_registry)


def benchmark_models(handler) -> dict:
    caller = handler._model_caller()
    registry = handler._model_registry()
    if caller is None or registry is None:
        raise ValueError("benchmark de modelos no disponible")
    output_path = caller.providers.benchmark_path(data_dir=handler.runtime.job_store.jobs_dir.parent)
    return run_backend_benchmark(
        providers=caller.providers,
        registry=registry,
        output_path=output_path,
        allow_cloud=caller._cloud_fallback_allowed_for_attempt(),
    )


def test_model_provider(handler, alias: str) -> dict:
    registry = handler._model_registry()
    caller = handler._model_caller()
    if registry is None or caller is None:
        raise ValueError("runtime de modelos no disponible")
    if alias not in registry.aliases():
        raise ValueError(f"alias invalido: {alias!r}")
    return {
        "alias": alias,
        "health": safe_provider_health_payload(caller.providers.health_for_alias(alias).to_dict()),
    }


def safe_provider_health_payload(item: dict[str, object]) -> dict[str, object]:
    data = dict(item)
    endpoint = str(data.get("endpoint") or "")
    redacted_endpoint = redact_base_url(endpoint) if endpoint else ""
    if endpoint:
        data["endpoint"] = redacted_endpoint
    if data.get("error") is not None:
        error = redact_sensitive_text(str(data.get("error", "")), 600)
        if endpoint and redacted_endpoint:
            error = error.replace(endpoint, redacted_endpoint)
        data["error"] = error
    return data
