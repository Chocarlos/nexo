"""Aislamiento de ejecucion: leer y cambiar las preferencias del usuario (Ola 6.4).

``isolation.get`` y ``isolation.set`` responden con el mismo evento
``isolation.changed``: las preferencias vigentes, el estado real del tier detectado
en este sidecar y si hace falta reiniciar para que un cambio surta efecto.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo import isolation_settings as settings
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.handlers.settings_confirmation import FIELDS, confirm_settings, settings_lock

_TEXT_CAP = 300


def _text(value: object, cap: int = _TEXT_CAP) -> str:
    return str(value or "")[:cap]


# Tier aun no detectado: la vista re-consulta en vez de bloquear el despachador.
_DETECTING: dict[str, Any] = {
    "kind": "unknown",
    "provider": "unknown",
    "available": False,
    "real": False,
    "can_execute": False,
    "wrapper_ready": False,
    "reason": "detecting",
    "risk_profile": None,
}


def _status(engine: Any) -> dict[str, Any]:
    """Estado del tier que usa el runner de este sidecar (el que de verdad ejecuta).

    No fuerza la deteccion: con la distro de WSL2 fria el sondeo puede tardar ~25 s
    y bloquearia el despachador hasta reventar el timeout del renderer (NEXO-bt4).
    Si el tier aun no se conoce responde ``detecting`` y lanza el sondeo en segundo
    plano; la vista re-consulta.
    """
    runner = getattr(engine, "shell_runner", None)
    if runner is not None and getattr(runner, "isolation_if_known", False) is None:
        resolve = getattr(runner, "resolve_isolation_in_background", None)
        if callable(resolve):
            resolve()
        return dict(_DETECTING)
    status_for = getattr(runner, "isolation_status", None)
    status = status_for() if callable(status_for) else None
    if not isinstance(status, Mapping):
        return {
            "kind": "none",
            "provider": "none",
            "available": False,
            "real": False,
            "can_execute": False,
            "wrapper_ready": False,
            "reason": "runner_unavailable",
            "risk_profile": None,
        }
    return {
        "kind": _text(status.get("kind"), 40),
        "provider": _text(status.get("provider"), 40),
        "available": bool(status.get("available")),
        "real": bool(status.get("fs_isolated")) and bool(status.get("net_isolated")),
        "can_execute": bool(status.get("can_execute_untrusted")),
        "wrapper_ready": bool(status.get("wrapper_ready")),
        "reason": _text(status.get("reason")) or None,
        "risk_profile": _text(status.get("risk_profile"), 60) or None,
    }


def build_view(engine: Any, preferences: settings.IsolationPreferences) -> dict[str, Any]:
    return {
        "preferences": preferences.to_dict(),
        "status": _status(engine),
        "restart_required": settings.restart_required(preferences),
        "env_locked": settings.env_locked(),
    }


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            changing = context.request_type == "isolation.set"
            allowed = {"type", "id", "conversation_id"}
            if changing:
                allowed |= set(settings.ENV_BY_FIELD) | FIELDS
            if set(request) - allowed:
                raise ValueError("Campos de aislamiento no admitidos")
            changes = {name: request[name] for name in settings.ENV_BY_FIELD if name in request}
            if changing and not changes:
                raise ValueError("isolation.set requiere al menos un campo")
            engine = context.session().engine
            review = None
            data_root = engine.conversation_scope_store.data_root
            with settings_lock(data_root):
                preferences = settings.IsolationPreferences.current()
                if changing:
                    store = settings.IsolationPreferencesStore(data_root)
                    saved = store.load()
                    locked = settings.env_locked()
                    if any(settings.ENV_BY_FIELD[field] in locked for field in changes):
                        raise ValueError("Una variable de entorno bloquea el cambio de aislamiento")
                    candidate = (saved or preferences).updated(changes)
                    review = confirm_settings(
                        context.session(),
                        context.request_type,
                        request,
                        binding=[
                            str(data_root),
                            preferences.to_dict(),
                            locked,
                            saved.to_dict() if saved is not None else None,
                            candidate.to_dict(),
                            changes,
                        ],
                        token="confirmar aislamiento",
                    )
                    if review is None:
                        store.save(candidate)
                        settings.apply_preferences(candidate, preserve_external=True)
                        preferences = settings.IsolationPreferences.current()
            view = build_view(engine, preferences)
            if review is not None:
                view["confirmation"] = review
            context.emit(
                {
                    "type": "isolation.changed",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "isolation": view,
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.ISOLATION_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"isolation_settings": 1} if all(registry.get(name) is handle for name in handlers()) else {}
