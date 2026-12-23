"""Borrar la conversacion abierta o la que esta trabajando: el motor para su trabajo y luego borra."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from nexo.bridge import conversation_delete, protocol
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import ConversationCatalogLifecycleAdapter
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from tests.test_bridge_v050 import _Attachments, _Catalog, _Engine, _stage_request

_BUSY = {protocol.RUNTIME_RUNNING, protocol.RUNTIME_QUEUED, protocol.RUNTIME_AWAITING_APPROVAL}


class _CancelAwareEngine(_Engine):
    """Trabaja hasta que se libera la compuerta; el callback de token lanza en cuanto se cancela el turno."""

    def process(self, text, progress_callback=None, stream_callback=None, attachment_ids=()):
        self.calls.append(text)
        self.started.set()
        while self.gate is not None and not self.gate.wait(0.005):
            if stream_callback is not None:
                stream_callback("...")
        return "hecho"


class _StubbornEngine(_Engine):
    """No mira la cancelacion hasta que se libera la compuerta."""

    def process(self, text, progress_callback=None, stream_callback=None, attachment_ids=()):
        self.calls.append(text)
        self.started.set()
        if self.gate is not None:
            self.gate.wait(5)
        return "hecho"


def _build(
    tmp_path: Path,
    engine_cls: type[_Engine] = _CancelAwareEngine,
    *,
    ids: tuple[str, ...] = ("a", "b", "c"),
    catalog: _Catalog | None = None,
    **mux_kwargs: Any,
):
    catalog = catalog or _Catalog(tmp_path, ids=ids)
    gates: dict[str, threading.Event] = {}
    engines: dict[str, _Engine] = {}

    def factory(conversation_id):
        gate = gates.setdefault(conversation_id, threading.Event())
        engine = engine_cls(catalog.scope_for(conversation_id), gate)
        engines[conversation_id] = engine
        return engine

    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        factory,
        emitted.append,
        initial_conversation_id=catalog.active_id or ids[0],
        lifecycle=catalog,
        **mux_kwargs,
    )
    return mux, emitted, engines, catalog, gates


def _delete(mux: BridgeMultiplexer, conversation_id: str, token: str = "u1", request_id: int = 90) -> None:
    mux.handle(
        {
            "type": "conversation.delete",
            "id": request_id,
            "conversation_id": conversation_id,
            "confirmation": f"borrar {conversation_id}",
            "expected_updated_at": token,
        }
    )


def _chat(mux: BridgeMultiplexer, conversation_id: str, request_id: int = 1) -> None:
    mux.handle({"type": "chat", "id": request_id, "conversation_id": conversation_id, "text": "trabaja"})


def _index(emitted: list[dict], event_type: str, **fields: Any) -> int:
    for position, event in enumerate(emitted):
        if event["type"] == event_type and all(event.get(key) == value for key, value in fields.items()):
            return position
    raise AssertionError(f"no hay evento {event_type} {fields}")


def test_delete_open_idle_conversation_hands_the_active_one_to_the_most_recent_other(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b", "c"))
    catalog.versions.update({"a": 1, "b": 2, "c": 5})
    mux, emitted, engines, catalog, _ = _build(tmp_path, catalog=catalog)
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})

    _delete(mux, "a", "u1")

    assert catalog.delete_calls == [("a", True, "u1")]
    assert catalog.deleted == ["a"]
    assert mux.active_conversation_id == "c"
    assert catalog.active_id == "c"
    assert engines["a"].close_calls == 1
    deleted = _index(emitted, "conversation.deleted", conversation_id="a")
    moved = _index(emitted, "conversation.changed", conversation_id="c", change="active")
    assert deleted < moved < _index(emitted, "conversation.catalog")
    assert [event for event in emitted if event["type"] == "conversation.catalog"][-1]["active_conversation_id"] == "c"


def test_delete_only_conversation_creates_an_empty_one_to_land_on(tmp_path: Path) -> None:
    mux, emitted, _, catalog, _ = _build(tmp_path, ids=("only",))

    _delete(mux, "only", "u1")

    assert catalog.deleted == ["only"]
    assert mux.active_conversation_id.startswith("new-")
    assert catalog.active_id == mux.active_conversation_id
    created = next(
        event for event in emitted if event["type"] == "conversation.changed" and event["change"] == "created"
    )
    assert created["conversation_id"] == mux.active_conversation_id


def test_delete_open_idle_conversation_with_stale_token_changes_nothing(tmp_path: Path) -> None:
    mux, emitted, engines, catalog, _ = _build(tmp_path, ids=("a", "b"))
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})

    _delete(mux, "a", "u0")

    assert catalog.deleted == []
    assert mux.active_conversation_id == "a"
    assert catalog.active_id == "a"
    assert "a" in mux._sessions  # noqa: SLF001
    assert engines["a"].close_calls == 0
    assert any("expected_updated_at" in event.get("message", "") for event in emitted if event["type"] == "error")


def test_delete_running_conversation_cancels_the_turn_and_deletes_with_the_fresh_token(tmp_path: Path) -> None:
    mux, emitted, engines, catalog, _ = _build(tmp_path)
    _chat(mux, "b")
    assert engines["b"].started.wait(1)
    seen: dict[str, object] = {}
    original = catalog.delete

    def delete(conversation_id, *, confirmed, expected_updated_at):
        seen["still_working"] = mux.pool.has_operation(conversation_id)
        seen["status_is_busy"] = catalog.runtime[conversation_id][0] in _BUSY
        seen["token_is_fresh"] = expected_updated_at == f"u{catalog.versions[conversation_id]}"
        original(conversation_id, confirmed=confirmed, expected_updated_at=expected_updated_at)

    catalog.delete = delete

    _delete(mux, "b", "u0")  # el trabajo ya movio updated_at: el token del cliente no puede coincidir

    assert seen == {"still_working": False, "status_is_busy": False, "token_is_fresh": True}
    assert catalog.deleted == ["b"]
    assert "b" not in mux._sessions  # noqa: SLF001
    assert engines["b"].close_calls == 1
    _index(emitted, "turn.end", conversation_id="b", status=protocol.TURN_CANCELLED)
    assert _index(emitted, "turn.end", conversation_id="b") < _index(emitted, "conversation.deleted")
    assert not any(event["type"] == "error" for event in emitted)


def test_delete_open_and_running_conversation_moves_to_another_and_stops_the_work(tmp_path: Path) -> None:
    mux, emitted, engines, catalog, _ = _build(tmp_path)
    _chat(mux, "a")
    assert engines["a"].started.wait(1)

    _delete(mux, "a", "u0")

    assert catalog.deleted == ["a"]
    assert mux.active_conversation_id in {"b", "c"}
    assert catalog.active_id == mux.active_conversation_id
    assert not mux.pool.has_operation("a")
    assert not any(event["type"] == "error" for event in emitted)


def test_delete_queued_conversation_leaves_the_queue_and_keeps_the_runner(tmp_path: Path) -> None:
    mux, _, engines, catalog, gates = _build(tmp_path)
    mux.handle({"type": "parallelism.set", "id": 0, "parallelism": 1})
    _chat(mux, "a", 1)
    assert engines["a"].started.wait(1)
    _chat(mux, "b", 2)
    assert mux.pool.state_for("b") == protocol.RUNTIME_QUEUED

    _delete(mux, "b", "u0")

    assert catalog.deleted == ["b"]
    assert mux.pool.state_for("b") == protocol.RUNTIME_IDLE
    assert mux.pool.state_for("a") == protocol.RUNTIME_RUNNING
    assert "b" not in engines or not engines["b"].started.is_set()
    gates["a"].set()
    mux.wait(1)


def test_delete_cancels_a_queued_attachment_copy(tmp_path: Path) -> None:
    attachments = _Attachments()
    mux, _, engines, catalog, gates = _build(tmp_path, attachments=attachments)
    mux.handle({"type": "parallelism.set", "id": 0, "parallelism": 1})
    _chat(mux, "a")
    assert engines["a"].started.wait(1)
    mux.handle(_stage_request("b", "stage-b-1", [tmp_path / "one.txt"]))
    assert mux.pool.state_for("b") == protocol.RUNTIME_QUEUED

    _delete(mux, "b", "u0")

    assert catalog.deleted == ["b"]
    assert attachments.stage_items == []
    assert mux.pool.state_for("b") == protocol.RUNTIME_IDLE
    gates["a"].set()
    mux.wait(1)


def test_delete_while_the_engine_is_still_being_created_stops_the_turn_that_starts_meanwhile(tmp_path: Path) -> None:
    # Con la creacion diferida del engine (modo del Desktop), el primer chat espera a que exista la sesion. Si se borra
    # justo entonces, el turno arranca durante la espera y tambien hay que detenerlo.
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    factory_entered = threading.Event()
    factory_gate = threading.Event()
    gates: dict[str, threading.Event] = {}
    engines: dict[str, _Engine] = {}

    def factory(conversation_id):
        factory_entered.set()
        assert factory_gate.wait(5)
        gate = gates.setdefault(conversation_id, threading.Event())
        engines[conversation_id] = _CancelAwareEngine(catalog.scope_for(conversation_id), gate)
        return engines[conversation_id]

    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        factory,
        emitted.append,
        initial_conversation_id="a",
        lifecycle=catalog,
        defer_engine_creation=True,
    )
    _chat(mux, "b")  # queda diferido: el hilo de creacion espera en la fabrica
    assert "b" not in mux._sessions  # noqa: SLF001
    assert factory_entered.wait(5)

    real_idle = mux._background_is_idle  # noqa: SLF001

    def release_after_stop_enters(conversation_id: str) -> bool:
        if conversation_id == "b":
            factory_gate.set()
        return real_idle(conversation_id)

    mux._background_is_idle = release_after_stop_enters  # type: ignore[method-assign] # noqa: SLF001
    _delete(mux, "b", "u0")

    assert catalog.deleted == ["b"]
    assert engines["b"].started.is_set()
    assert not mux.pool.has_operation("b")
    assert "b" not in mux._sessions  # noqa: SLF001
    assert any(event["type"] == "turn.end" and event["conversation_id"] == "b" for event in emitted)
    mux.wait(1)


def test_delete_conversation_restored_as_awaiting_approval_clears_the_stale_status(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    catalog.runtime["b"] = (protocol.RUNTIME_AWAITING_APPROVAL, None)
    mux, _, _, catalog, _ = _build(tmp_path, catalog=catalog)

    _delete(mux, "b", "u1")

    assert catalog.deleted == ["b"]


def test_delete_conversation_waiting_for_approval_discards_it(tmp_path: Path) -> None:
    mux, emitted, engines, catalog, _ = _build(tmp_path, ids=("a", "b"))
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "b"})
    mux._sessions["b"]._pending_approval_turn_id = "t1"  # noqa: SLF001 - estado que deja un turno en pausa
    catalog.runtime["b"] = (protocol.RUNTIME_AWAITING_APPROVAL, None)

    _delete(mux, "b", "u1")

    assert catalog.deleted == ["b"]
    assert engines["b"].close_calls == 1
    _index(emitted, "runtime.status", conversation_id="b", status=protocol.RUNTIME_INTERRUPTED)


def test_delete_gives_up_without_deleting_when_the_work_does_not_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conversation_delete, "_DELETE_STOP_SECONDS", 0.2)
    mux, emitted, engines, catalog, gates = _build(tmp_path, _StubbornEngine)
    _chat(mux, "b")
    assert engines["b"].started.wait(1)

    _delete(mux, "b", "u0")

    assert catalog.deleted == []
    error = next(event for event in emitted if event["type"] == "error" and event.get("code") == "delete_work_pending")
    assert error["conversation_id"] == "b"
    assert error["id"] == 90
    assert "b" in mux._sessions  # noqa: SLF001
    assert engines["b"].close_calls == 0

    gates["b"].set()
    mux.wait(2)
    _delete(mux, "b", f"u{catalog.versions['b']}")  # ya quieta: vale el token vigente

    assert catalog.deleted == ["b"]


def test_failed_delete_of_the_open_conversation_returns_to_it(tmp_path: Path) -> None:
    mux, emitted, _, catalog, _ = _build(tmp_path, ids=("a", "b"))

    def failing(conversation_id, *, confirmed, expected_updated_at):
        raise RuntimeError("disco lleno")

    catalog.delete = failing

    _delete(mux, "a", "u1")

    assert catalog.deleted == []
    assert mux.active_conversation_id == "a"
    assert catalog.active_id == "a"
    assert any("disco lleno" in event.get("message", "") for event in emitted if event["type"] == "error")
    assert [event for event in emitted if event["type"] == "conversation.catalog"][-1]["active_conversation_id"] == "a"
    last_change = [
        event for event in emitted if event["type"] == "conversation.changed" and event["change"] == "active"
    ]
    assert last_change[-1]["conversation_id"] == "a"


def test_real_catalog_accepts_deleting_the_open_running_conversation(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    first = catalog.create(title="Primera", activate=True)
    second = catalog.create(title="Segunda", activate=False)
    lifecycle = ConversationCatalogLifecycleAdapter(catalog)
    gate = threading.Event()
    engines: dict[str, _Engine] = {}

    def factory(conversation_id):
        engine = _CancelAwareEngine(lifecycle.scope_for(conversation_id), gate)
        engines[conversation_id] = engine
        return engine

    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        factory,
        emitted.append,
        initial_conversation_id=first.conversation_id,
        lifecycle=lifecycle,
    )
    _chat(mux, first.conversation_id)
    assert engines[first.conversation_id].started.wait(2)

    _delete(mux, first.conversation_id, "token-viejo")

    assert not store.conversation_dir(first.conversation_id).exists()
    assert store.conversation_dir(second.conversation_id).exists()
    assert catalog.active_conversation_id == second.conversation_id
    assert mux.active_conversation_id == second.conversation_id
    assert not any(event["type"] == "error" for event in emitted), [
        event for event in emitted if event["type"] == "error"
    ]
    _index(emitted, "conversation.deleted", conversation_id=first.conversation_id)
