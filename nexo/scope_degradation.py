from __future__ import annotations

from collections.abc import Callable

from nexo.event_bus import AgentEvent, EventBus

ScopeDegradationNotifier = Callable[[str, str, str], None]

_CAUSE_TEXT = {
    "missing": "el archivo scope.json de la conversacion no existe",
    "unreadable": "el archivo scope.json de la conversacion esta ilegible",
}


def make_scope_degradation_notifier(event_bus: EventBus) -> ScopeDegradationNotifier:
    """Publica en el EventBus el degradado a ask del scope de una conversacion.

    El resolver ya falla cerrado (A01); esto solo hace visible la perdida de
    autoridad. Se emite como evento `permission_degraded` con severidad `warning`,
    el canal que ya leen la TUI, `/events`, el dashboard y la consola web.
    """

    def _notify(conversation_id: str, cause: str, previous_mode: str) -> None:
        detail = _CAUSE_TEXT.get(cause, "no se pudo leer el estado de la conversacion")
        event_bus.emit(
            AgentEvent(
                event_type="permission_degraded",
                source="filesystem_scope",
                severity="warning",
                payload={
                    "conversation_id": conversation_id,
                    "cause": cause,
                    "previous_mode": previous_mode,
                    "reason": f"Permiso degradado a ask: {detail}.",
                },
            )
        )

    return _notify
