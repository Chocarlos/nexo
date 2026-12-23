from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import nexo.bridge as bridge
from nexo.bridge import protocol
from nexo.bridge.leased_engines import LeasedEngineFactory
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import ConversationCatalogLifecycleAdapter
from nexo.bridge.service_ports import MemoryBridgeStatePort
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_lease import ConversationLease, ConversationLeaseBusy
from nexo.conversation_scope import ConversationScopeStore
from nexo.terminal.lifecycle import TerminalLifecycleAdapter


class Engine:
    pending_action = pending_patch = pending_plan = agent_runtime = event_bus = None

    def __init__(self, gate=None) -> None:
        self.gate = gate
        self.entered = threading.Event()
        self.closed = threading.Event()

    def process(self, text, progress_callback=None, stream_callback=None, attachment_ids=()):
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(10)
        return "ok"

    def close(self):
        self.closed.set()


def test_factory_reserves_before_builder_and_releases_failed_build(tmp_path: Path) -> None:
    def build(conversation_id):
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, conversation_id)
        raise ValueError("fallo de construccion")

    factory = LeasedEngineFactory(build, tmp_path)
    with pytest.raises(ValueError, match="construccion"):
        factory("shared")
    lease = ConversationLease.acquire(tmp_path, "shared")
    lease.close()


def test_unused_bootstrap_is_closed_on_mux_shutdown(tmp_path: Path) -> None:
    engine = Engine()
    factory = LeasedEngineFactory(lambda _id: engine, tmp_path)
    factory.prime("shared")
    mux = BridgeMultiplexer(factory, lambda _event: None, initial_conversation_id="shared")
    mux.close()
    assert engine.closed.is_set()
    lease = ConversationLease.acquire(tmp_path, "shared")
    lease.close()


def test_second_host_emits_error_before_constructing_engine(tmp_path: Path) -> None:
    owner = LeasedEngineFactory(lambda _id: Engine(), tmp_path)
    owner.prime("shared")
    built = []
    second = LeasedEngineFactory(lambda cid: built.append(cid), tmp_path)
    events: list[dict] = []
    mux = BridgeMultiplexer(second, events.append, initial_conversation_id="shared")
    try:
        mux.handle({"type": "chat", "id": "second", "conversation_id": "shared", "text": "hola"})
        assert built == []
        assert any(e["type"] == "error" and "otra instancia" in e["message"] for e in events)
    finally:
        mux.close()
        owner.close_unused()


def test_lease_survives_shutdown_until_uncooperative_worker_exits(tmp_path: Path) -> None:
    gate = threading.Event()
    engine = Engine(gate)
    factory = LeasedEngineFactory(lambda _id: engine, tmp_path)
    mux = BridgeMultiplexer(factory, lambda _event: None, initial_conversation_id="shared")
    try:
        mux.handle({"type": "chat", "id": "turn", "conversation_id": "shared", "text": "largo"})
        assert engine.entered.wait(2)
        mux.close(timeout=0.01)
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "shared")
        assert not engine.closed.is_set()
    finally:
        gate.set()
        mux.wait(3)
        mux.close()
    deadline = time.monotonic() + 3
    while True:
        try:
            lease = ConversationLease.acquire(tmp_path, "shared")
            break
        except ConversationLeaseBusy:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    lease.close()
    assert engine.closed.is_set()


def test_foreign_running_catalog_and_stale_checkpoint_are_not_interrupted(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("shared", activate=True)
    catalog.set_runtime_status("shared", "running")
    lease = ConversationLease.acquire(tmp_path, "shared")
    factory = LeasedEngineFactory(lambda _id: Engine(), tmp_path)
    state = MemoryBridgeStatePort()
    state.save({"active": [{"conversation_id": "shared", "operation_id": "old"}]})
    mux = BridgeMultiplexer(
        factory,
        lambda _event: None,
        initial_conversation_id="shared",
        lifecycle=ConversationCatalogLifecycleAdapter(catalog),
        state_port=state,
    )
    try:
        assert not mux.pool.snapshot().recovery
        mux._sync_catalog_status("shared", protocol.RUNTIME_INTERRUPTED, None)
        assert catalog.get("shared").runtime_status.value == "running"
    finally:
        mux.close()
        lease.close()


def test_production_bootstrap_is_reserved_before_build_and_failed_setup_releases(monkeypatch, tmp_path: Path) -> None:
    def build(_workspace, **kwargs):
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, kwargs["conversation_id"])
        return SimpleNamespace(provider_registry=None)

    monkeypatch.setattr(bridge, "_build_engine", build)
    with pytest.raises(RuntimeError, match="ProviderRegistry"):
        bridge.build_production_bridge(data_root=tmp_path, conversation_id="shared")
    lease = ConversationLease.acquire(tmp_path, "shared")
    lease.close()


def test_borrowed_lease_survives_engine_close_without_blocking_its_thread(tmp_path: Path) -> None:
    factory = LeasedEngineFactory(lambda _id: Engine(), tmp_path)
    factory("shared")
    with factory.guard("shared"):
        closer = threading.Thread(target=lambda: factory.release("shared"))
        closer.start()
        closer.join(2)
        assert not closer.is_alive()
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "shared")
    lease = ConversationLease.acquire(tmp_path, "shared")
    lease.close()


@pytest.mark.parametrize("operation", ["conversation.archive", "conversation.delete", "conversation.rename"])
def test_foreign_host_cannot_mutate_lifecycle(tmp_path: Path, operation: str) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("shared", activate=True)
    lease = ConversationLease.acquire(tmp_path, "shared")
    factory = LeasedEngineFactory(lambda _id: Engine(), tmp_path)
    events: list[dict] = []
    mux = BridgeMultiplexer(
        factory,
        events.append,
        initial_conversation_id="shared",
        lifecycle=ConversationCatalogLifecycleAdapter(catalog),
    )
    before = catalog.get("shared")
    try:
        mux.handle(
            {
                "type": operation,
                "id": "foreign",
                "conversation_id": "shared",
                "confirmation": "borrar shared",
                "expected_updated_at": before.updated_at,
                "title": "otro",
            }
        )
        assert any(e["type"] == "error" and "otra instancia" in e["message"] for e in events)
        assert catalog.get("shared") == before
    finally:
        mux.close()
        lease.close()


def test_close_error_does_not_release_live_engine_lease(tmp_path: Path) -> None:
    engine = Engine()

    def failed_close():
        raise OSError("cierre fallido")

    engine.close = failed_close
    factory = LeasedEngineFactory(lambda _id: engine, tmp_path)
    mux = BridgeMultiplexer(factory, lambda _event: None, initial_conversation_id="shared")
    session = mux._session_for("shared")
    try:
        session.close()
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "shared")
    finally:
        engine.close = engine.closed.set
        session.close()
        mux.close()
    lease = ConversationLease.acquire(tmp_path, "shared")
    lease.close()


def test_terminal_opens_another_conversation_if_desktop_owns_its_last_one(monkeypatch, tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("shared", activate=True)
    built = []

    def build(_workspace, **kwargs):
        built.append(kwargs["conversation_id"])
        return SimpleNamespace(
            provider_registry=object(),
            settings=SimpleNamespace(),
            model_registry=SimpleNamespace(),
            client=object(),
        )

    monkeypatch.setattr(bridge, "_build_engine", build)
    desktop = bridge.build_production_bridge(data_root=tmp_path, conversation_id="shared")
    terminal = None
    try:
        terminal = bridge.build_production_bridge(
            data_root=tmp_path,
            conversation_id="shared",
            lifecycle_factory=lambda cat, root: TerminalLifecycleAdapter(cat, root / "terminal"),
        )
        assert terminal.initial_conversation_id != "shared"
        assert built == ["shared", terminal.initial_conversation_id]
        assert catalog.active_conversation_id == "shared"
        assert terminal.ports["lifecycle"].get_active_conversation_id() == terminal.initial_conversation_id
    finally:
        if terminal is not None:
            terminal.engine_factory.close_unused()
        desktop.engine_factory.close_unused()


def test_desktop_opens_another_conversation_if_terminal_owns_its_last_one(monkeypatch, tmp_path: Path) -> None:
    """NEXO-7d6.10.3: antes el sidecar de Desktop fallaba al arrancar con ConversationLeaseBusy."""
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("shared", activate=True)
    built = []

    def build(_workspace, **kwargs):
        built.append(kwargs["conversation_id"])
        return SimpleNamespace(
            provider_registry=object(),
            settings=SimpleNamespace(),
            model_registry=SimpleNamespace(),
            client=object(),
        )

    monkeypatch.setattr(bridge, "_build_engine", build)
    terminal = bridge.build_production_bridge(
        data_root=tmp_path,
        conversation_id="shared",
        lifecycle_factory=lambda cat, root: TerminalLifecycleAdapter(cat, root / "terminal"),
    )
    desktop = None
    try:
        assert terminal.initial_conversation_id == "shared"
        desktop = bridge.build_production_bridge(data_root=tmp_path, conversation_id="shared")
        assert desktop.initial_conversation_id != "shared"
        assert built == ["shared", desktop.initial_conversation_id]
        # Desktop mueve SU puntero (la activa del catalogo); la terminal conserva el suyo.
        assert catalog.active_conversation_id == desktop.initial_conversation_id
        assert terminal.ports["lifecycle"].get_active_conversation_id() == "shared"
    finally:
        if desktop is not None:
            desktop.engine_factory.close_unused()
        terminal.engine_factory.close_unused()


def test_owner_delete_keeps_reservation_through_scope_purge(monkeypatch, tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("shared", activate=True)
    catalog.create("spare")
    engine = Engine()
    factory = LeasedEngineFactory(lambda _id: engine, tmp_path)
    events: list[dict] = []
    mux = BridgeMultiplexer(
        factory,
        events.append,
        initial_conversation_id="shared",
        lifecycle=ConversationCatalogLifecycleAdapter(catalog),
    )
    mux._session_for("shared")
    original = catalog.delete
    checked = []

    def checked_delete(*args, **kwargs):
        assert engine.closed.is_set()
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "shared")
        checked.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(catalog, "delete", checked_delete)
    try:
        mux.handle(
            {
                "type": "conversation.delete",
                "id": "delete",
                "conversation_id": "shared",
                "confirmation": "borrar shared",
                "expected_updated_at": catalog.get("shared").updated_at,
            }
        )
        assert checked == [True], events
        assert not catalog.scope_store.scope_file("shared").exists()
        lease = ConversationLease.acquire(tmp_path, "shared")
        lease.close()
    finally:
        mux.close()
