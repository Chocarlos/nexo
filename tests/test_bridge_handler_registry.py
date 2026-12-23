"""Registro de handlers del bridge (F2.12): una busqueda antes de caer a BridgeSession."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

import nexo.bridge.handlers as bridge_handlers
from nexo.bridge import events, protocol
from nexo.bridge.handlers import RequestContext
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.service_ports import MemoryBridgeStatePort
from nexo.conversation_scope import ConversationScope


class _Engine:
    """Engine minimo: BridgeSession solo lee scope, pendientes y bus."""

    def __init__(self, scope: ConversationScope) -> None:
        self.conversation_scope = scope
        self.pending_patch = None
        self.pending_action = None
        self.pending_plan = None
        self.agent_runtime = None
        self.event_bus = None

    def close(self) -> None:
        return None


class _RecordingStatePort(MemoryBridgeStatePort):
    def __init__(self) -> None:
        super().__init__()
        self.loads = 0

    def load(self) -> Mapping[str, object]:
        self.loads += 1
        return super().load()


def _mux(
    tmp_path: Path,
    *,
    handlers: Mapping[str, Any] | None = None,
    defer: bool = False,
) -> tuple[BridgeMultiplexer, list[dict[str, Any]], list[str]]:
    created: list[str] = []

    def factory(conversation_id: str) -> _Engine:
        created.append(conversation_id)
        return _Engine(ConversationScope(conversation_id, tmp_path / conversation_id))

    emitted: list[dict[str, Any]] = []
    mux = BridgeMultiplexer(
        factory,
        emitted.append,
        initial_conversation_id="a",
        request_handlers=handlers,
        defer_engine_creation=defer,
    )
    return mux, emitted, created


def test_registered_handler_runs_before_the_session_fall_through(tmp_path: Path) -> None:
    calls: list[tuple[RequestContext, dict[str, Any], list[str]]] = []

    def handler(context: RequestContext, request: Mapping[str, Any]) -> None:
        calls.append((context, dict(request), list(created)))
        context.emit(events.ack(context.request_id, conversation_id=context.conversation_id))

    registry = {"search.cancel": handler}
    mux, emitted, created = _mux(tmp_path, handlers=registry)
    registry.clear()  # el multiplexor guarda una copia validada del registro
    request = {"type": "search.cancel", "id": 7, "conversation_id": "a", "search_id": "s-1"}

    assert mux.handle(request) is True

    assert len(calls) == 1
    context, seen_request, created_at_entry = calls[0]
    assert created_at_entry == []  # ningun BridgeSession/engine antes del handler
    assert (context.request_type, context.conversation_id, context.request_id) == ("search.cancel", "a", 7)
    assert seen_request == request
    assert emitted[-1] == {"type": "ack", "id": 7, "conversation_id": "a"}
    session = context.session()
    assert created == ["a"]
    assert session.conversation_id == "a"
    assert context.session() is session
    assert context.scope() is session.engine.conversation_scope
    mux.close()


def test_registered_handler_errors_are_reported_like_native_handler_errors(tmp_path: Path) -> None:
    secret = "sk-live-secret-value-123456"

    def failing(context: RequestContext, request: Mapping[str, Any]) -> None:
        raise RuntimeError(f"fallo con {secret}")

    mux, emitted, _ = _mux(tmp_path, handlers={"tool.run": failing})

    assert mux.handle({"type": "tool.run", "id": "req-9", "conversation_id": "a", "name": "x"}) is True

    # Mismo formato "<tipo>: <Excepcion>: <detalle>" y redaccion que los handlers propios.
    expected = events.error(f"tool.run: RuntimeError: fallo con {secret}", conversation_id="a", request_id="req-9")
    assert emitted[-1] == expected
    assert expected["message"] == "tool.run: RuntimeError: fallo con [REDACTED_API_KEY]"
    assert secret not in str(emitted)
    # El reader sigue vivo y un tipo no registrado sigue cayendo a BridgeSession.
    assert mux.handle({"type": "status", "id": 10, "conversation_id": "a"}) is True
    assert emitted[-1] == {"type": "status", "snapshot": {}, "conversation_id": "a"}
    mux.close()


def test_unregistered_types_keep_the_current_dispatch(tmp_path: Path) -> None:
    seen: list[Mapping[str, Any]] = []
    mux, emitted, created = _mux(tmp_path, handlers={"search.cancel": lambda context, request: seen.append(request)})

    assert mux.handle({"type": "status", "id": 1, "conversation_id": "a"}) is True
    assert created == ["a"]
    assert emitted[-1] == {"type": "status", "snapshot": {}, "conversation_id": "a"}
    assert mux.handle({"type": "missions.list", "id": 2, "conversation_id": "a"}) is True
    assert emitted[-1] == events.error("Tipo de request desconocido: missions.list")
    # El registro no salta la validacion de conversation_id ni de conversacion conocida.
    assert mux.handle({"type": "search.cancel", "id": 3}) is True
    assert emitted[-1] == events.error("conversation_id es obligatorio y debe ser texto")
    assert mux.handle({"type": "search.cancel", "id": 4, "conversation_id": "zzz"}) is True
    assert emitted[-1] == events.error("Conversacion desconocida", conversation_id="zzz")
    assert seen == []
    mux.close()


@pytest.mark.parametrize(
    ("request_type", "match"),
    [
        ("missions.list", "Tipo de request desconocido"),
        ("hello", "El multiplexor ya resuelve hello"),
        ("model.set", "El multiplexor ya resuelve model.set"),
    ],
)
def test_registry_fails_closed_before_touching_any_port(tmp_path: Path, request_type: str, match: str) -> None:
    state = _RecordingStatePort()
    created: list[str] = []

    with pytest.raises(ValueError, match=match):
        BridgeMultiplexer(
            created.append,
            lambda event: None,
            initial_conversation_id="a",
            state_port=state,
            request_handlers={request_type: lambda context, request: None},
        )

    assert state.loads == 0
    assert created == []


def test_registry_rejects_non_callable_handlers() -> None:
    with pytest.raises(TypeError, match="El handler de search.cancel debe ser invocable"):
        BridgeMultiplexer(
            lambda conversation_id: None,
            lambda event: None,
            initial_conversation_id="a",
            request_handlers={"search.cancel": "no-invocable"},  # type: ignore[dict-item]
        )


def test_registry_mirror_matches_the_real_multiplexer_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MULTIPLEXER_REQUEST_TYPES es exactamente lo que el multiplexor resuelve antes del registro."""

    monkeypatch.setattr(bridge_handlers, "REGISTRABLE_REQUEST_TYPES", protocol.REQUEST_TYPES)
    reached: list[str] = []
    mux, _, created = _mux(
        tmp_path,
        handlers=dict.fromkeys(protocol.REQUEST_TYPES, lambda context, request: reached.append(context.request_type)),
    )

    for index, request_type in enumerate(sorted(protocol.REQUEST_TYPES - {protocol.REQ_SHUTDOWN})):
        assert mux.handle({"type": request_type, "id": index, "conversation_id": "a"}) is True
    assert mux.handle({"type": protocol.REQ_SHUTDOWN, "id": "bye"}) is False

    assert sorted(reached) == sorted(protocol.REQUEST_TYPES - bridge_handlers.MULTIPLEXER_REQUEST_TYPES)
    assert created == []  # ningun request cayo a BridgeSession


def test_deferred_engine_creation_runs_registered_handlers_in_the_conversation_worker(tmp_path: Path) -> None:
    threads: list[str] = []
    created_at_entry: list[list[str]] = []

    def handler(context: RequestContext, request: Mapping[str, Any]) -> None:
        threads.append(threading.current_thread().name)
        created_at_entry.append(list(created))

    mux, _, created = _mux(tmp_path, handlers={"search.cancel": handler}, defer=True)

    # Sin sesion aun: mismo worker diferido que el fall-through, nunca el hilo lector.
    assert mux.handle({"type": "search.cancel", "id": 1, "conversation_id": "a", "search_id": "s"}) is True
    mux.wait(2)
    assert threads == ["nexo-bridge-create-a"]
    assert created_at_entry == [[]]
    # FIFO por conversacion: un request detras de la creacion diferida ve la sesion ya creada.
    assert mux.handle({"type": "status", "id": 2, "conversation_id": "a"}) is True
    assert mux.handle({"type": "search.cancel", "id": 3, "conversation_id": "a", "search_id": "s"}) is True
    mux.wait(2)
    assert created == ["a"]
    assert created_at_entry[-1] == ["a"]
    mux.close()


def test_closed_multiplexer_never_runs_registered_handlers(tmp_path: Path) -> None:
    seen: list[Mapping[str, Any]] = []
    mux, _, _ = _mux(tmp_path, handlers={"search.cancel": lambda context, request: seen.append(request)})
    mux.close()

    assert mux.handle({"type": "search.cancel", "id": 1, "conversation_id": "a", "search_id": "s"}) is False
    assert seen == []
