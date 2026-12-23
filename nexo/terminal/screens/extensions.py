"""Puntos de extension del compositor y requests correlacionados del bridge."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from textual.app import App
from textual.timer import Timer

EventCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class ComposerAction:
    """Accion/chip estable. Label y enabled se recalculan en el hilo UI."""

    id: str
    label: Callable[[Any], str]
    action: Callable[[Any], None]
    enabled: Callable[[Any], bool] = lambda app: True


_COMPOSER_ACTIONS: dict[str, ComposerAction] = {}


def registrar_accion_compositor(action: ComposerAction) -> None:
    if not action.id.isidentifier() or action.id in _COMPOSER_ACTIONS:
        raise ValueError("Id de accion invalido o duplicado")
    _COMPOSER_ACTIONS[action.id] = action


def composer_actions() -> tuple[ComposerAction, ...]:
    return tuple(_COMPOSER_ACTIONS.values())


class BridgeRequests:
    """send encola en el dispatcher threading de TerminalBridgeClient.

    El host llama receive desde su mensaje Textual. Timeout, error y resultado
    llegan al callback en el hilo UI. Cambiar de conversacion invalida pendientes.
    """

    def __init__(self, app: App, bridge: Any) -> None:
        self.app = app
        self.bridge = bridge
        self.pending: dict[str, tuple[str, frozenset[str], frozenset[str], EventCallback, Timer]] = {}
        # Ventana acotada para descartar respuestas tardias y duplicadas.
        self.retired_ids: deque[str] = deque(maxlen=256)
        self._closed = False

    def submit(
        self,
        enqueue: Callable[[], str],
        callback: EventCallback,
        *,
        responses: tuple[str, ...],
        timeout: float = 15,
        updates: tuple[str, ...] = (),
    ) -> str:
        """Encola mediante un caller literal y correlaciona su respuesta."""
        if self._closed:
            raise RuntimeError("Solicitudes de bridge cerradas")
        if not responses or timeout <= 0:
            raise ValueError("El request requiere respuestas y timeout positivo")
        scope = str(self.bridge.active_conversation_id)
        request_id = enqueue()
        timer = self.app.set_timer(timeout, lambda: self._expire(request_id))
        self.pending[request_id] = (scope, frozenset(responses), frozenset(updates), callback, timer)
        return request_id

    def receive(self, event: dict[str, Any]) -> None:
        if self._closed:
            return
        request_id = str(event.get("id", ""))
        pending = self.pending.get(request_id)
        if pending is None:
            return
        scope, responses, updates, callback, timer = pending
        if event.get("conversation_id", scope) != scope:
            return
        kind = event.get("type")
        if kind in updates:
            callback(event)
            return
        if kind not in responses | {"error"}:
            return
        del self.pending[request_id]
        self.retired_ids.append(request_id)
        timer.stop()
        callback(event)

    def _expire(self, request_id: str) -> None:
        pending = self.pending.pop(request_id, None)
        if pending is not None:
            self.retired_ids.append(request_id)
            if self._closed:
                return
            scope, _, _, callback, _ = pending
            callback(
                {"type": "error", "id": request_id, "conversation_id": scope, "message": "Tiempo de espera agotado"}
            )

    def retain_scope(self, conversation_id: str) -> None:
        """Conserva requests ya encolados para el alcance que acaba de activarse."""
        for request_id, pending in tuple(self.pending.items()):
            if pending[0] != conversation_id:
                self.retire(request_id)

    def close(self) -> None:
        self._closed = True
        for request_id in tuple(self.pending):
            self.retire(request_id)

    def retire(self, request_id: str) -> None:
        """Retira una espera propia y descarta resultados tardios sin callbacks."""
        pending = self.pending.pop(request_id, None)
        if pending is not None:
            pending[-1].stop()
            self.retired_ids.append(request_id)
