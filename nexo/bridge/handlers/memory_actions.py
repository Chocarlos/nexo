"""Operaciones explicitas de memoria, con aprobacion humana ligada al objetivo."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.http_handlers.http_action_grants import HttpActionGrantStore, http_action_digest
from nexo.redaction import redact_sensitive_text

_GRANTS = HttpActionGrantStore()
_KIND = "desktop_memory_action"


def perform(context: RequestContext, request: Mapping[str, Any]) -> None:
    operation = request.get("operation")
    if operation not in {"status", "dream", "forget"}:
        raise ValueError("Operacion de memoria invalida")
    allowed = {"type", "id", "conversation_id", "operation"}
    if operation != "status":
        allowed |= {"approval_id", "confirmation_token"}
    if operation == "forget":
        allowed.add("pattern_id")
    if set(request) - allowed:
        raise ValueError("Campos de memoria no admitidos")
    engine = context.session().engine
    memory = getattr(getattr(engine, "agent_runtime", None), "operational_memory", None)
    if memory is None:
        raise ValueError("Memoria operativa no disponible")
    patterns = memory.pattern_catalog()
    pattern_id = request.get("pattern_id", "")
    if operation == "forget" and (not isinstance(pattern_id, str) or not any(p["id"] == pattern_id for p in patterns)):
        raise ValueError("El patron ya no coincide con la memoria vigente")
    result: dict[str, Any] = {
        "operation": operation,
        "status": "ok",
        "summary": "Memoria operativa",
        "patterns": [],
        "approval_id": None,
        "confirmation_token": None,
        "expires_at": None,
    }
    if operation != "status":
        if operation == "dream" and getattr(engine, "learning_runtime", None) is None:
            raise ValueError("Auto Dream no disponible")
        digest = http_action_digest(
            action_kind=_KIND,
            argv=(context.conversation_id, str(context.scope().primary_working_directory), operation, pattern_id),
        )
        grant_id = request.get("approval_id")
        if grant_id is None:
            grant = _GRANTS.issue(action_kind=_KIND, action_digest=digest)
            result.update(
                status="approval_required",
                summary="Confirma la operacion de memoria",
                approval_id=grant["grant_id"],
                confirmation_token=operation,
                expires_at=grant["expires_at"],
            )
        else:
            if not isinstance(grant_id, str) or request.get("confirmation_token") != operation:
                raise ValueError("Confirmacion de memoria invalida")
            redeemed, _ = _GRANTS.redeem(grant_id=grant_id, action_kind=_KIND, action_digest=digest)
            if not redeemed:
                raise ValueError("Grant de memoria invalido o expirado")
            if operation == "forget":
                if not memory.forget_pattern(pattern_id):
                    raise ValueError("El patron cambio antes de olvidarlo")
                result["summary"] = "Patron olvidado"
            else:
                cycle = engine.learning_runtime.maybe_run_dream_cycle(
                    turn_count=engine.turn_count,
                    last_dream_turn=engine.last_dream_turn,
                    last_dream_at=engine.last_dream_at,
                    dream_interval_turns=engine.settings.dream_interval_turns,
                    dream_interval_seconds=engine.settings.dream_interval_seconds,
                    force=True,
                )
                engine.last_dream_turn, engine.last_dream_at = cycle.last_dream_turn, cycle.last_dream_at
                engine.learning_profile, engine.learning_context = cycle.snapshot.profile, cycle.snapshot.context
                result["summary"] = "Ciclo Dream completado" if cycle.ran else "Dream no produjo cambios"
            patterns = memory.pattern_catalog()
    result["patterns"] = [
        {**p, "module": redact_sensitive_text(p["module"], 600), "summary": redact_sensitive_text(p["summary"], 300)}
        for p in patterns[:100]
    ]
    context.emit(
        {
            "type": "memory.action.result",
            "id": context.request_id,
            "conversation_id": context.conversation_id,
            "result": result,
        }
    )


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            session = context.session()
            if request.get("operation") == "status":
                perform(context, request)
            elif not session.sync_bindings_if_idle(lambda _engine: perform(context, request)):
                raise ValueError("La conversacion esta ocupada")
        except Exception as exc:  # noqa: BLE001 - error redactado, sin contenido privado
            context.emit(
                events.error(
                    f"memory.action: {type(exc).__name__}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return {"memory.action": handle}


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"memory_actions": 1} if registry.get("memory.action") is handle else {}
