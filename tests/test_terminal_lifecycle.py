"""La TUI tiene su propia conversacion activa y no mueve la de Desktop (NEXO-7d6, bloque A1).

Antes el bridge de produccion adoptaba la conversacion ACTIVA del catalogo compartido
con Desktop y, en un catalogo fresco, creaba el respaldo activandolo: abrir la TUI
cambiaba la conversacion activa de Desktop. Se usa un catalogo real y, para el
ensamblado, el mismo engine de arranque falso que las pruebas del sidecar.
"""

from __future__ import annotations

from dataclasses import replace
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import nexo.bridge as bridge
from nexo.bridge import protocol
from nexo.bridge.mission_conductor import MissionConductor
from nexo.bridge.session import BridgeSession
from nexo.conversation_catalog import ConversationCatalog, ConversationConflictError, ConversationNotFoundError
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScopeStore
from nexo.jobs import AgentJob
from nexo.runtime.interruption import checkpoint_interrupted_job
from nexo.runtime.license_slots import FOREGROUND_TURN_ARTIFACT
from nexo.runtime.storage import JobStore
from nexo.terminal.bridge_client import production_multiplexer_factory
from nexo.terminal.lifecycle import POINTER_FILE, TerminalLifecycleAdapter, request_status
from nexo.terminal.screens.modals import ConfirmExitModal
from tests.terminal_bridge_harness import EngineProbe, submit, wait_ready
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


def _catalog(root: Path) -> ConversationCatalog:
    return ConversationCatalog(ConversationScopeStore(root))


def _shared_active(root: Path) -> str | None:
    """Conversacion activa del catalogo compartido, releida desde disco como lo haria Desktop."""
    return _catalog(root).active_conversation_id


def _adapter(root: Path, catalog: ConversationCatalog | None = None) -> TerminalLifecycleAdapter:
    return TerminalLifecycleAdapter(catalog or _catalog(root), root / "terminal")


def _bootstrap() -> SimpleNamespace:
    return SimpleNamespace(
        provider_registry=object(),
        settings=SimpleNamespace(),
        model_registry=SimpleNamespace(),
        client=object(),
    )


def test_arranque_en_fresco_crea_el_respaldo_sin_activarlo_en_el_catalogo(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)

    assert adapter.ensure_initial(CLI_CONVERSATION_ID) == CLI_CONVERSATION_ID

    assert adapter.get_active_conversation_id() == CLI_CONVERSATION_ID
    assert _shared_active(tmp_path) is None  # la activa compartida (Desktop) no se toca
    assert (tmp_path / "terminal" / POINTER_FILE).exists()


def test_no_adopta_la_conversacion_activa_de_desktop(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    catalog.create("desktop-1", activate=True)

    assert _adapter(tmp_path, catalog).ensure_initial(CLI_CONVERSATION_ID) == CLI_CONVERSATION_ID

    assert _shared_active(tmp_path) == "desktop-1"


def test_activate_mueve_solo_el_puntero_de_la_terminal(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    catalog.create("desktop-1", activate=True)
    catalog.create("otra")
    adapter = _adapter(tmp_path, catalog)
    adapter.ensure_initial(CLI_CONVERSATION_ID)

    summary = adapter.activate("otra")

    assert summary.conversation_id == "otra"
    assert adapter.get_active_conversation_id() == "otra"
    assert _shared_active(tmp_path) == "desktop-1"


def test_create_activando_no_toca_la_activa_del_catalogo(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    catalog.create("desktop-1", activate=True)
    adapter = _adapter(tmp_path, catalog)
    adapter.ensure_initial(CLI_CONVERSATION_ID)

    created = adapter.create(title="nueva", activate=True)

    assert adapter.get_active_conversation_id() == created.conversation_id
    assert _shared_active(tmp_path) == "desktop-1"


def test_create_sin_activar_conserva_la_activa_de_la_terminal(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    adapter.ensure_initial(CLI_CONVERSATION_ID)

    created = adapter.create(title="lateral", activate=False)

    assert created.conversation_id != CLI_CONVERSATION_ID
    assert adapter.get_active_conversation_id() == CLI_CONVERSATION_ID


def test_el_puntero_sobrevive_al_reinicio(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    first = _adapter(tmp_path, catalog)
    first.ensure_initial(CLI_CONVERSATION_ID)
    catalog.create("otra")
    first.activate("otra")

    second = _adapter(tmp_path)

    assert second.get_active_conversation_id() == "otra"
    assert second.ensure_initial(CLI_CONVERSATION_ID) == "otra"


def test_activa_archivada_deja_de_serlo_y_el_arranque_vuelve_al_respaldo(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    adapter = _adapter(tmp_path, catalog)
    adapter.ensure_initial(CLI_CONVERSATION_ID)
    catalog.create("otra")
    adapter.activate("otra")

    adapter.archive("otra")

    assert adapter.get_active_conversation_id() is None
    assert adapter.ensure_initial(CLI_CONVERSATION_ID) == CLI_CONVERSATION_ID
    assert adapter.get_active_conversation_id() == CLI_CONVERSATION_ID


def test_respaldo_archivado_se_restaura_sin_activarlo_en_el_catalogo(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    catalog.create(CLI_CONVERSATION_ID)
    catalog.archive(CLI_CONVERSATION_ID)

    assert _adapter(tmp_path, catalog).ensure_initial(CLI_CONVERSATION_ID) == CLI_CONVERSATION_ID

    assert catalog.get(CLI_CONVERSATION_ID).archived_at is None
    assert _shared_active(tmp_path) is None


def test_activate_de_archivada_o_inexistente_falla_como_el_catalogo(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    catalog.create("archivada")
    catalog.archive("archivada")
    adapter = _adapter(tmp_path, catalog)

    with pytest.raises(ConversationConflictError):
        adapter.activate("archivada")
    with pytest.raises(ConversationNotFoundError):
        adapter.activate("no-existe")


def test_puntero_ilegible_se_ignora(tmp_path: Path) -> None:
    pointer = tmp_path / "terminal" / POINTER_FILE
    pointer.parent.mkdir(parents=True)
    pointer.write_text("{no es json", encoding="utf-8")

    adapter = _adapter(tmp_path)

    assert adapter.get_active_conversation_id() is None
    assert adapter.ensure_initial(CLI_CONVERSATION_ID) == CLI_CONVERSATION_ID


def test_build_production_bridge_con_ciclo_de_vida_de_la_terminal_no_mueve_la_activa_de_desktop(
    monkeypatch, tmp_path: Path
) -> None:
    _catalog(tmp_path).create("desktop-1", activate=True)
    built: list[dict[str, object]] = []

    def fake_build(workspace, **kwargs):
        built.append({"workspace": workspace, **kwargs})
        return _bootstrap()

    monkeypatch.setattr(bridge, "_build_engine", fake_build)

    production = bridge.build_production_bridge(
        data_root=tmp_path,
        conversation_id=CLI_CONVERSATION_ID,
        lifecycle_factory=lambda catalog, root: TerminalLifecycleAdapter(catalog, root / "terminal"),
    )

    assert production.initial_conversation_id == CLI_CONVERSATION_ID
    assert built[0]["conversation_id"] == CLI_CONVERSATION_ID
    assert isinstance(production.ports["lifecycle"], TerminalLifecycleAdapter)
    assert _shared_active(tmp_path) == "desktop-1"
    production.engine_factory.close_unused()


def test_build_production_bridge_de_desktop_sigue_adoptando_la_activa_del_catalogo(monkeypatch, tmp_path: Path) -> None:
    # Regresion del camino de Desktop: sin lifecycle_factory nada cambia.
    catalog = _catalog(tmp_path)
    catalog.create("desktop-1", activate=True)
    monkeypatch.setattr(bridge, "_build_engine", lambda workspace, **kwargs: _bootstrap())

    production = bridge.build_production_bridge(data_root=tmp_path, conversation_id="desktop-default")

    assert production.initial_conversation_id == "desktop-1"
    assert not isinstance(production.ports["lifecycle"], TerminalLifecycleAdapter)
    production.engine_factory.close_unused()


def test_fabrica_de_la_tui_usa_el_ciclo_de_vida_propio(monkeypatch, tmp_path: Path) -> None:
    _catalog(tmp_path).create("desktop-1", activate=True)
    monkeypatch.setattr(bridge, "_build_engine", lambda workspace, **kwargs: _bootstrap())

    started = production_multiplexer_factory(data_root=tmp_path)(lambda _event: None)
    try:
        assert _shared_active(tmp_path) == "desktop-1"
        assert _catalog(tmp_path).get(CLI_CONVERSATION_ID).archived_at is None
    finally:
        started.multiplexer.close()


class TerminalStatusPilotTests(PilotTestCase):
    async def test_status_al_arrancar_y_bajo_demanda_usa_la_conversacion_activa(self) -> None:
        with (
            TemporaryDirectory(prefix="nexo-terminal-status-") as temp,
            patch.dict(environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
            EngineProbe(Path(temp) / "probe") as probe,
        ):
            catalog = _catalog(probe.data_root)
            catalog.create("desktop", activate=True)
            catalog.create("terminal")
            _adapter(probe.data_root, catalog).activate("terminal")
            client = probe.client
            assert client is not None

            async with probe.app.run_test(size=(80, 24)) as pilot:
                await wait_ready(probe.app, pilot)
                await _wait_until(pilot, lambda: bool(probe.events.of(protocol.EVT_STATUS)))
                [initial] = probe.events.of(protocol.EVT_STATUS)
                self.assertEqual(initial["conversation_id"], "terminal")
                self.assertEqual(initial["snapshot"]["queued_count"], 0)
                self.assertEqual(_shared_active(probe.data_root), "desktop")

                await submit(probe.app, pilot, "/mission new Explica calc.py")
                await _wait_until(pilot, lambda: bool(probe.events.of(protocol.EVT_TURN_END)))
                self.assertEqual(len(probe.events.of(protocol.EVT_STATUS)), 1)
                request_status(client)
                await _wait_until(pilot, lambda: len(probe.events.of(protocol.EVT_STATUS)) == 2)
                latest = probe.events.of(protocol.EVT_STATUS)[-1]
                self.assertEqual(latest["conversation_id"], "terminal")
                self.assertEqual(latest["snapshot"]["queued_count"], 1)
                self.assertEqual(latest["snapshot"]["active_status"], "queued")

    async def test_confirmar_salida_espera_el_checkpoint_del_turno(self) -> None:
        with (
            TemporaryDirectory(prefix="nexo-terminal-shutdown-") as temp,
            patch.dict(environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
            EngineProbe(Path(temp) / "probe", gate_first=True) as probe,
        ):
            async with probe.app.run_test(size=(80, 24)) as pilot:
                await wait_ready(probe.app, pilot)
                await submit(probe.app, pilot, "trabaja")
                await _wait_until(pilot, probe.entered.is_set)
                runtime = probe.engine.agent_runtime
                job_id = probe.engine.response_cycle.current_job_id
                self.assertTrue(job_id)
                # El runtime puede apuntar a una mision de fondo mientras el turno sigue vivo.
                other = runtime.create_job(kind="task", objective="otro", input_query="otro")
                runtime.active_job_id = other.job_id
                prior_acks = probe.events.of(protocol.EVT_ACK)

                await pilot.press("ctrl+q")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmExitModal))
                await pilot.click("#exit-no")
                await _wait_until(pilot, lambda: not isinstance(probe.app.screen, ConfirmExitModal))
                self.assertEqual(probe.events.of(protocol.EVT_ACK), prior_acks)
                self.assertTrue(probe.app._busy)

                await pilot.press("ctrl+q")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmExitModal))
                await pilot.click("#exit-yes")

            self.assertEqual(len(probe.events.of(protocol.EVT_ACK)), len(prior_acks) + 1)
            self.assertEqual(probe.new_non_daemon_threads(), [])
            self.assertFalse(probe.release.is_set())
            scope = ConversationScopeStore(probe.data_root).load(CLI_CONVERSATION_ID)
            self.assertEqual(scope.interrupted_job_id, job_id)
            self.assertEqual(runtime.get_job(job_id).artifacts["interrupted_checkpoint"]["job_id"], job_id)
            self.assertEqual(runtime.get_job(other.job_id).status, "queued")
            self.assertNotIn("interrupted_checkpoint", runtime.get_job(other.job_id).artifacts)


def test_shutdown_del_bridge_persiste_el_turno_antes_de_cerrar(tmp_path: Path) -> None:
    with (
        patch.dict(environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
        EngineProbe(tmp_path / "probe", gate_first=True) as probe,
    ):
        ready = Event()
        client = probe.client
        assert client is not None

        def observe(event: dict[str, object]) -> None:
            if event["type"] == protocol.EVT_READY:
                ready.set()

        client.set_event_sink(observe)
        client.start()
        assert ready.wait(15)
        client.chat("trabaja")
        assert probe.entered.wait(10)
        job_id = probe.engine.response_cycle.current_job_id
        assert client._started is not None
        mux = client._started.multiplexer
        (session,) = mux.open_sessions()
        runtime = probe.engine.agent_runtime
        close_session, close_mux, checkpoint = session.close, mux.close, runtime.checkpoint_interrupted_job
        bounded_close_finished, checkpoint_entered, release_checkpoint = Event(), Event(), Event()

        def close_session_with_signal(timeout: float) -> None:
            close_session(timeout)
            bounded_close_finished.set()

        def delayed_checkpoint(*, job_id: str) -> AgentJob | None:
            checkpoint_entered.set()
            assert release_checkpoint.wait(10)
            return checkpoint(job_id=job_id)

        with (
            patch.object(mux, "close", side_effect=lambda: close_mux(timeout=0)),
            patch.object(session, "close", side_effect=close_session_with_signal),
            patch.object(runtime, "checkpoint_interrupted_job", side_effect=delayed_checkpoint),
        ):
            try:
                request_id = client.send(protocol.REQ_SHUTDOWN)
                assert checkpoint_entered.wait(5)
                assert bounded_close_finished.wait(5)
                with pytest.raises(TimeoutError, match="no termino de cerrar"):
                    client.close(timeout=0.2)
            finally:
                release_checkpoint.set()
                client.close()

        assert any(event["id"] == request_id for event in probe.events.of(protocol.EVT_ACK))
        assert not probe.new_non_daemon_threads()
        assert ConversationScopeStore(probe.data_root).load(CLI_CONVERSATION_ID).interrupted_job_id == job_id
        job = probe.engine.agent_runtime.get_job(job_id)
        assert job.artifacts["interrupted_checkpoint"]["job_id"] == job_id


@pytest.mark.parametrize("status", ["completed", "failed", "blocked", "awaiting_approval"])
def test_shutdown_checkpoint_preserva_un_job_ya_estable(tmp_path: Path, status: str) -> None:
    store = JobStore.for_data_dir(tmp_path)
    job = AgentJob.create(kind="task", objective="trabaja", input_query="trabaja")
    job = replace(job, status=status, artifacts={FOREGROUND_TURN_ARTIFACT: True})
    store.save(job)
    assert checkpoint_interrupted_job(SimpleNamespace(job_store=store), job_id=job.job_id) is None
    assert store.get(job.job_id) == job


def test_shutdown_cierra_el_job_de_fondo_en_ejecucion(tmp_path: Path) -> None:
    with (
        patch.dict(environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "on"}),
        EngineProbe(tmp_path / "probe", gate_first=True) as probe,
    ):
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        client.chat("/mission new Explica calc.py")
        assert probe.entered.wait(10)
        runtime = probe.engine.agent_runtime
        [job] = runtime.list_jobs()
        client.close()

        assert runtime.get_job(job.job_id).status == "cancelled"
        assert not probe.new_non_daemon_threads()


def test_shutdown_vence_al_arranque_del_worker() -> None:
    starting, release_start, processed = Event(), Event(), Event()

    def observe(event: dict[str, object]) -> None:
        if event["type"] == protocol.EVT_TURN_START:
            starting.set()
            release_start.wait(5)

    def process(_text: str, **_kwargs: object) -> str:
        processed.set()
        return "respuesta"

    session = BridgeSession(SimpleNamespace(process=process), observe)
    reader = Thread(target=session.handle, args=({"type": protocol.REQ_CHAT, "text": "trabaja"},))
    reader.start()
    try:
        assert starting.wait(5)
        assert session.handle({"type": protocol.REQ_SHUTDOWN}) is False
    finally:
        release_start.set()
        reader.join(5)
        session.wait(5)
    assert not reader.is_alive()
    assert not processed.is_set()


def test_shutdown_del_conductor_no_cancela_el_turno_del_puntero_global() -> None:
    job = AgentJob.create(kind="task", objective="trabaja", input_query="trabaja")
    job = replace(job, status="planning", artifacts={FOREGROUND_TURN_ARTIFACT: True})
    requests: list[str] = []
    runtime = SimpleNamespace(active_job_id=job.job_id, get_job=lambda _: job, request_cancel_job=requests.append)
    MissionConductor._request_cancel(runtime)
    assert requests == []
