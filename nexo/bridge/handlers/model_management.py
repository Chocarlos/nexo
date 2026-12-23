"""Gestion humana de modelos; no se expone como tool del agente."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

import requests

import nexo.bridge.events as events
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
from nexo.http_handlers.http_action_grants import HttpActionGrantStore, http_action_digest
from nexo.model_benchmark import run_backend_benchmark
from nexo.models import is_cloud_egress_profile, is_cloud_egress_provider
from nexo.ollama_client import loopback_proxies
from nexo.redaction import redact_before_persist, redact_sensitive_text

OPERATIONS = frozenset({"status", "connection", "download", "benchmark", "fallback"})
_GRANTS = HttpActionGrantStore()
_KIND = "desktop_model_action"
_FIELDS = {
    "status": set(),
    "connection": {"alias"},
    "download": {"alias", "model"},
    "benchmark": set(),
    "fallback": {"fallback_order"},
}


def _reply(
    context: RequestContext,
    operation: str,
    status: str,
    summary: str,
    *,
    details: dict[str, Any] | None = None,
    grant: dict[str, object] | None = None,
) -> None:
    context.emit(
        {
            "type": "model.action.result",
            "id": context.request_id,
            "conversation_id": context.conversation_id,
            "result": {
                "operation": operation,
                "status": status,
                "summary": redact_sensitive_text(summary, 1000),
                "details": redact_before_persist(details or {}),
                "approval_id": (grant or {}).get("grant_id"),
                "confirmation_token": "models" if grant else None,
                "expires_at": (grant or {}).get("expires_at"),
            },
        }
    )


def _endpoint(provider: Any, profile: Any) -> str:
    value = getattr(getattr(provider, "client", provider), "base_url", "")
    return value if isinstance(value, str) and value else str(profile.base_url or "")


def _snapshot(engine: Any) -> dict[str, Any]:
    registry = engine.model_registry
    profiles = []
    for alias in registry.aliases()[:64]:
        profile = registry.resolve(alias)
        provider = engine.provider_registry.get(alias) if engine.provider_registry else None
        bound = replace(profile, base_url=_endpoint(provider, profile))
        profiles.append(
            {
                "alias": alias,
                "provider": profile.provider,
                "model": profile.model,
                "scope": "cloud" if is_cloud_egress_profile(bound) else "local",
                "enabled": profile.enabled,
            }
        )
    return {"profiles": profiles, "fallback_order": list(registry.selection.fallback_order)}


def _pull_lines(response: Any) -> Iterator[bytes]:
    """Acota también la línea incompleta antes de que iter_lines pueda acumularla."""
    pending = bytearray()
    for chunk in response.iter_content(chunk_size=1024):
        if len(chunk) > 16_384:
            raise ValueError("Respuesta de descarga demasiado grande")
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            if end > 16_384:
                raise ValueError("Respuesta de descarga demasiado grande")
            yield bytes(pending[:end])
            del pending[: end + 1]
        if len(pending) > 16_384:
            raise ValueError("Respuesta de descarga demasiado grande")
    if pending:
        yield bytes(pending)


def _download(context: RequestContext, provider: Any, profile: Any, model: str) -> dict[str, Any]:
    endpoint_url = _endpoint(provider, profile).rstrip("/")
    grant = EgressGrant(
        component="provider",
        destination=endpoint_url,
        purpose="ollama_loopback_download",
        data_categories=("prompts",),
        expires_at=time.time() + 60.0,
    )
    if is_cloud_egress_provider(getattr(profile, "provider", ""), base_url=endpoint_url):
        allowed, reason = authorize_component_egress(
            grant,
            privacy_strict=is_privacy_strict(),
            category="prompts",
            channel="provider",
            destination=endpoint_url,
        )
        if not allowed:
            raise ValueError(f"Descarga bloqueada ({reason})")
    endpoint = urlsplit(endpoint_url)
    if (
        profile.provider != "ollama"
        or endpoint.scheme not in {"http", "https"}
        or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("La descarga requiere Ollama en loopback")
    # El endpoint y el nombre proceden de configuracion validada + accion humana.
    # Sin shell, rutas arbitrarias, redirects ni entorno del repositorio.
    with requests.post(
        endpoint_url + "/api/pull",
        json={"model": model, "stream": True},
        timeout=(5, 30),
        proxies=loopback_proxies(endpoint_url),
        stream=True,
        allow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise ValueError("Ollama rechazo la descarga")
        completed = False
        for index, raw in enumerate(_pull_lines(response)):
            if getattr(context.session(), "_closed", False) or index > 100_000 or len(raw) > 16_384:
                raise ValueError("Descarga interrumpida")
            if not raw:
                continue
            record = json.loads(raw)
            if not isinstance(record, dict) or record.get("error"):
                raise ValueError("Ollama no pudo descargar el modelo")
            completed = completed or record.get("status") == "success"
        if not completed:
            raise ValueError("Ollama no confirmo la descarga")
    return {"model": model, "downloaded": True}


def perform(context: RequestContext, request: Mapping[str, Any]) -> None:
    operation = request.get("operation")
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise ValueError("Operacion de modelos invalida")
    allowed = {"type", "id", "conversation_id", "operation", "approval_id", "confirmation_token"} | _FIELDS[operation]
    if set(request) - allowed:
        raise ValueError("Campos de modelos no admitidos")
    session = context.session()
    engine = session.engine
    registry, providers = engine.model_registry, engine.provider_registry
    if providers is None:
        _reply(context, operation, "unavailable", "Proveedores no disponibles")
        return
    if operation == "status":
        _reply(context, operation, "ok", "Configuracion de modelos", details=_snapshot(engine))
        return
    args: dict[str, Any] = {}
    profile = provider = None
    if operation in {"connection", "download"}:
        alias = request.get("alias")
        if not isinstance(alias, str) or alias not in registry.aliases():
            raise ValueError("Alias de modelo invalido")
        profile = registry.resolve(alias)
        provider = providers.get(alias)
        if provider is None or not profile.enabled:
            _reply(context, operation, "unavailable", "Proveedor desactivado o no disponible")
            return
        args["alias"] = alias
        if operation == "download":
            model = request.get("model", profile.model)
            if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", model):
                raise ValueError("Nombre de modelo invalido")
            if profile.provider != "ollama" or is_cloud_egress_profile(
                replace(profile, base_url=_endpoint(provider, profile))
            ):
                _reply(context, operation, "unavailable", "Descargas disponibles solo para Ollama local")
                return
            args["model"] = model
    if operation == "fallback":
        order = request.get("fallback_order")
        if (
            not isinstance(order, list)
            or len(order) > 16
            or any(not isinstance(alias, str) or alias not in registry.aliases() for alias in order)
            or len(set(order)) != len(order)
        ):
            raise ValueError("Orden de respaldo invalido")
        args["fallback_order"] = order
    cloud = profile is not None and is_cloud_egress_profile(replace(profile, base_url=_endpoint(provider, profile)))
    if operation in {"download", "fallback"} or cloud:
        binding = [
            context.conversation_id,
            str(context.scope().primary_working_directory),
            operation,
            json.dumps(args, sort_keys=True),
            str(profile),
            _endpoint(provider, profile) if profile else "",
        ]
        digest = http_action_digest(action_kind=_KIND, argv=binding)
        grant_id = request.get("approval_id")
        if grant_id is None:
            _reply(
                context,
                operation,
                "approval_required",
                "Confirma esta operacion de modelos. La nube conserva sus gates de politica.",
                details=args,
                grant=_GRANTS.issue(action_kind=_KIND, action_digest=digest),
            )
            return
        if request.get("confirmation_token") != "models" or not isinstance(grant_id, str):
            raise ValueError("Confirmacion de modelos invalida")
        accepted, _ = _GRANTS.redeem(grant_id=grant_id, action_kind=_KIND, action_digest=digest)
        if not accepted:
            raise ValueError("Grant de modelos invalido o expirado")
    elif "approval_id" in request or "confirmation_token" in request:
        raise ValueError("Esta operacion no admite grants")
    if operation == "connection":
        if cloud and profile is not None:
            dest = _endpoint(provider, profile) or f"https://api.{profile.provider}.com"
            allowed, reason = authorize_component_egress(
                EgressGrant(
                    component="provider",
                    destination=dest,
                    purpose="model_connection_probe",
                    data_categories=("prompts",),
                    expires_at=time.time() + 60.0,
                    session_id=context.conversation_id,
                ),
                privacy_strict=is_privacy_strict(),
                category="prompts",
                channel="provider",
                destination=dest,
                session_id=context.conversation_id,
            )
            if not allowed:
                _reply(context, operation, "unavailable", f"Conexion bloqueada por politica ({reason})")
                return
        health = providers.health_for_alias(args["alias"], force=True)
        _reply(
            context,
            operation,
            "ok" if health.available else "unavailable",
            "Conexion disponible" if health.available else "Conexion no disponible o bloqueada por politica",
            details={"available": health.available, "latency_ms": health.latency_ms, "provider": health.provider},
        )
    elif operation == "download":
        _reply(
            context, operation, "ok", "Modelo descargado", details=_download(context, provider, profile, args["model"])
        )
    elif operation == "benchmark":
        output = providers.benchmark_path(data_dir=engine.project_context.profile.data_dir)
        payload = run_backend_benchmark(providers=providers, registry=registry, output_path=output, allow_cloud=False)
        _reply(context, operation, "ok", "Benchmark local completado; perfiles cloud omitidos", details=payload)
    elif operation == "fallback":
        manager = engine.model_config_manager
        if manager is None:
            raise ValueError("Configuracion de modelos no disponible")
        manager.update_selection(fallback_order=tuple(args["fallback_order"]))
        engine.model_registry = manager.reload_into(engine.model_caller)
        engine.provider_registry = engine.model_caller.providers
        engine.model_selection_policy = engine.model_caller.selection_policy
        _reply(context, operation, "ok", "Orden de respaldo guardado", details=_snapshot(engine))


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            session = context.session()
            if request.get("operation") == "status":
                perform(context, request)
            elif not session.sync_bindings_if_idle(lambda _engine: perform(context, request)):
                raise ValueError("La conversacion esta ocupada")
        except Exception as exc:  # noqa: BLE001 - errores externos nunca incluyen endpoints/credenciales
            context.emit(
                events.error(
                    f"model.action: {type(exc).__name__}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return {"model.action": handle}


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"model_management": 1} if registry.get("model.action") is handle else {}
