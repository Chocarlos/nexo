"""Cliente in-process del bridge de Desktop para la cara terminal (ADR-0004).

La TUI no habla con el engine directamente: envia los mismos requests que el
renderer de Desktop a un ``BridgeMultiplexer`` que vive en este proceso y recibe
sus eventos por ``on_event``. Un unico hilo despachador entrega los requests en
orden, igual que el lector NDJSON de ``BridgeStdioServer``; los turnos corren en
los workers del propio bridge, asi que un ``cancel`` llega aunque haya un turno
en vuelo.

``on_event`` se invoca desde hilos del bridge: el consumidor (la app Textual) lo
reenvia a su hilo de UI con ``post_message``.
"""

from __future__ import annotations

import itertools
import json
import logging
import queue
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import nexo.bridge.protocol as protocol
from nexo.bridge import events
from nexo.conversation_scope import CLI_CONVERSATION_ID

LOGGER = logging.getLogger(__name__)

DEFAULT_TERMINAL_CONVERSATION_ID = CLI_CONVERSATION_ID

Event = dict[str, Any]
EventSink = Callable[[Event], None]
Emit = Callable[[Event], None]


class _Started:
    """Resultado de construir el multiplexer: el despachador y el engine de arranque."""

    def __init__(self, multiplexer: Any, bootstrap_engine: Any) -> None:
        self.multiplexer = multiplexer
        self.bootstrap_engine = bootstrap_engine


MultiplexerFactory = Callable[[Emit], _Started]

_STOP = object()


class TerminalBridgeClient:
    """Despacha requests al bridge in-process y entrega sus eventos a la TUI."""

    def __init__(self, multiplexer_factory: MultiplexerFactory, on_event: EventSink | None = None) -> None:
        self._factory = multiplexer_factory
        self._on_event = on_event
        self._requests: queue.Queue[object] = queue.Queue()
        self._ids = itertools.count(1)
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._started: _Started | None = None
        self._chat_scope: str | None = None
        self._failure: BaseException | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    # -- ciclo de vida ---------------------------------------------------------

    def set_event_sink(self, on_event: EventSink) -> None:
        self._on_event = on_event

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self._closed.is_set():
                return
            # No-daemon como la carga del engine de la TUI: el cold-load de
            # dependencias pesadas es hostil a hilos daemon.
            self._thread = threading.Thread(target=self._run, name="nexo-tui-bridge", daemon=False)
            self._thread.start()

    def wait_ready(self, timeout: float | None = None) -> Any:
        """Bloquea hasta que el bridge existe; devuelve el engine de arranque."""

        if not self._ready.wait(timeout):
            raise TimeoutError("El bridge de la terminal no termino de arrancar")
        if self._failure is not None:
            raise RuntimeError(f"No se pudo arrancar el bridge: {self._failure}") from self._failure
        assert self._started is not None
        return self._started.bootstrap_engine

    def close(self, timeout: float | None = None) -> None:
        from nexo.terminal.lifecycle import request_shutdown

        with self._lock:
            thread = self._thread
            if not self._closed.is_set():
                if thread is not None and thread.is_alive():
                    request_shutdown(self)
                self._closed.set()
                self._requests.put(_STOP)  # Salida de respaldo si falla el despacho.
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if (timeout is None or timeout > 0) and thread.is_alive():
                raise TimeoutError("El bridge de la terminal no termino de cerrar")

    # -- requests --------------------------------------------------------------

    @property
    def active_conversation_id(self) -> str:
        started = self._started
        if started is None:
            raise RuntimeError("El bridge de la terminal aun no esta listo")
        return str(getattr(started.multiplexer, "active_conversation_id", DEFAULT_TERMINAL_CONVERSATION_ID))

    def bind_chat(self, conversation_id: str) -> Any:
        """Bind chat and cancel to the acknowledged scope and return its hosted engine."""
        self._chat_scope = conversation_id
        if self._started is None:
            return None
        return next(
            (
                session.engine
                for session in self._started.multiplexer.open_sessions()
                if session.conversation_id == conversation_id
            ),
            None,
        )

    def send(self, request_type: str, **fields: Any) -> str:
        """Encola un request del contrato y devuelve su ``id``."""

        with self._lock:
            if self._closed.is_set():
                raise RuntimeError("El bridge de la terminal esta cerrado")
            request_id = f"tui-{next(self._ids)}"
            self._requests.put({"type": request_type, "id": request_id, **fields})
            return request_id

    def chat(self, text: str, *, mission_mode: str | None = None, attachment_ids: tuple[str, ...] = ()) -> str:
        fields: dict[str, Any] = {"conversation_id": self._chat_scope or self.active_conversation_id, "text": text}
        if mission_mode:
            fields["mission_mode"] = mission_mode
        if attachment_ids:
            fields["attachment_ids"] = list(attachment_ids)
        return self.send(protocol.REQ_CHAT, **fields)

    def cancel(self, turn_id: str = "") -> str:
        return self.send(
            protocol.REQ_CANCEL,
            conversation_id=self._chat_scope or self.active_conversation_id,
            turn_id=turn_id,
        )

    # -- hilo despachador ------------------------------------------------------

    def _run(self) -> None:
        from nexo.terminal.lifecycle import request_status

        try:
            self._started = self._factory(self._emit)
        except BaseException as exc:  # noqa: BLE001 - el fallo se entrega a wait_ready y a la UI
            self._failure = exc
            self._ready.set()
            self._deliver(events.error(f"No se pudo arrancar el bridge: {type(exc).__name__}: {exc}"))
            return
        self._ready.set()
        multiplexer = self._started.multiplexer
        try:
            multiplexer.handle({"type": protocol.REQ_HELLO, "id": "tui-hello"})
            with self._lock:
                if not self._closed.is_set() and self._started.bootstrap_engine is not None:
                    request_status(self)
            while True:
                request = self._requests.get()
                if request is _STOP:
                    break
                assert isinstance(request, dict)
                try:
                    keep_going = multiplexer.handle(request)
                except Exception as exc:  # noqa: BLE001 - un request nunca tumba el cliente
                    self._deliver(
                        events.error(
                            f"{type(exc).__name__}: {exc}",
                            conversation_id=request.get("conversation_id"),
                            request_id=request.get("id"),
                        )
                    )
                    continue
                if not keep_going:
                    break
        finally:
            multiplexer.close()
            multiplexer.wait(timeout=10)

    def _emit(self, event: Event) -> None:
        if self._closed.is_set() and event.get("type") not in {protocol.EVT_TURN_END, protocol.EVT_ERROR}:
            return
        self._deliver(event)

    def _deliver(self, event: Event) -> None:
        # Misma forma que el wire NDJSON de Desktop: la TUI nunca comparte
        # objetos mutables con el bridge.
        wire = json.loads(protocol.encode_event(event))
        sink = self._on_event
        if sink is None:
            return
        try:
            sink(wire)
        except Exception:
            LOGGER.debug("La TUI rechazo un evento del bridge", exc_info=True)


def production_multiplexer_factory(
    *,
    data_root: str | Path | None = None,
    conversation_id: str = DEFAULT_TERMINAL_CONVERSATION_ID,
) -> MultiplexerFactory:
    """Bridge de produccion con checkpoint y conversacion activa propios de la terminal.

    Comparte catalogo, conversaciones y aprobaciones con Desktop (misma carpeta de
    datos), pero el estado bridge-owned del pool va en ``<datos>/terminal/`` para
    no pisar el ``bridge/runtime-state.json`` del sidecar de Desktop, y la conversacion
    ACTIVA tambien es propia (``TerminalLifecycleAdapter``): la TUI no adopta ni cambia
    la activa de Desktop (NEXO-7d6, bloque A1).
    """

    def build(emit: Emit) -> _Started:
        from nexo.bridge import build_production_bridge
        from nexo.bridge.multiplexer import BridgeMultiplexer
        from nexo.bridge.service_ports import FileBridgeStatePort
        from nexo.terminal.lifecycle import TerminalLifecycleAdapter

        production = build_production_bridge(
            data_root=data_root,
            conversation_id=conversation_id,
            lifecycle_factory=lambda catalog, root: TerminalLifecycleAdapter(catalog, root / "terminal"),
            restrict_attachment_sources=True,
        )
        try:
            multiplexer = BridgeMultiplexer(
                production.engine_factory,
                emit,
                initial_conversation_id=production.initial_conversation_id,
                state_port=FileBridgeStatePort(production.data_root / "terminal"),
                defer_engine_creation=True,
                # La terminal es el unico host del proceso: sin conductor, /mission new
                # queda en queued con 0 ticks (NEXO-sv7.3). NEXO_BRIDGE_MISSION_CONDUCTOR=off
                # lo apaga.
                mission_conductor_default=True,
                drain_on_close=True,
                **production.ports,
            )
            return _Started(multiplexer, production.bootstrap_engine)
        except BaseException:
            production.engine_factory.close_unused()
            raise

    return build
