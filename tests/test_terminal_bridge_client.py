"""Cara terminal como cliente in-process del bridge (ADR-0004, spike F0 de NEXO-7d6).

Se usa el ``BridgeMultiplexer`` real con engines de prueba (los mismos fakes que
las pruebas del bridge) para demostrar que el turno de la TUI viaja como request
``chat`` del contrato de Desktop, que ``/cancel`` llega con un turno en vuelo y
que el watchdog no libera la cara para un segundo turno.
"""

from __future__ import annotations

import importlib.util
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from nexo.bridge import protocol
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.terminal.bridge_client import TerminalBridgeClient, _Started
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from tests.test_bridge_v050 import _Catalog, _Engine
from tests.textual_pilot_utils import PilotTestCase

_HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


class _CancelAwareEngine(_Engine):
    """Emite tokens hasta que se libera la compuerta; el callback lanza si el turno se cancela."""

    def process(self, text, progress_callback=None, stream_callback=None, attachment_ids=()):
        self.calls.append(text)
        self.started.set()
        if text != "trabaja":
            if stream_callback is not None:
                stream_callback("hola ")
            return "hola desde el bridge"
        while self.gate is not None and not self.gate.wait(0.005):
            if stream_callback is not None:
                stream_callback(".")
        return "terminado"


class _Harness:
    def __init__(self, tmp_path: Path, bootstrap_engine: Any = None) -> None:
        self.catalog = _Catalog(tmp_path, ids=("a",))
        self.engines: dict[str, _CancelAwareEngine] = {}
        self.gate = threading.Event()
        self.bootstrap_engine = bootstrap_engine if bootstrap_engine is not None else object()
        self.multiplexer: BridgeMultiplexer | None = None

    def factory(self, emit) -> _Started:
        def engine_factory(conversation_id: str) -> _CancelAwareEngine:
            engine = _CancelAwareEngine(self.catalog.scope_for(conversation_id), self.gate)
            self.engines[conversation_id] = engine
            return engine

        self.multiplexer = BridgeMultiplexer(
            engine_factory,
            emit,
            initial_conversation_id="a",
            lifecycle=self.catalog,
        )
        return _Started(self.multiplexer, self.bootstrap_engine)


class _Events:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def __call__(self, event: dict[str, Any]) -> None:
        with self._lock:
            self.items.append(event)

    def of(self, event_type: str) -> list[dict[str, Any]]:
        with self._lock:
            return [event for event in self.items if event["type"] == event_type]

    def wait_for(self, event_type: str, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self.of(event_type)
            if found:
                return found[-1]
            time.sleep(0.01)
        raise AssertionError(f"no llego {event_type}")


def test_chat_travels_through_real_multiplexer(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    seen = _Events()
    client = TerminalBridgeClient(harness.factory, seen)
    client.start()
    try:
        assert client.wait_ready(5) is harness.bootstrap_engine
        assert seen.wait_for(protocol.EVT_READY)
        client.chat("hola")
        end = seen.wait_for(protocol.EVT_TURN_END)
    finally:
        client.close()

    assert end["status"] == protocol.TURN_OK
    assert harness.engines["a"].calls == ["hola"]
    assert [event["text"] for event in seen.of(protocol.EVT_TOKEN)] == ["hola "]
    assert seen.of(protocol.EVT_MESSAGE)[-1]["text"] == "hola desde el bridge"


def test_cancel_reaches_inflight_turn(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    seen = _Events()
    client = TerminalBridgeClient(harness.factory, seen)
    client.start()
    try:
        client.wait_ready(5)
        client.chat("trabaja")
        turn_id = seen.wait_for(protocol.EVT_TURN_START)["turn_id"]
        client.cancel(turn_id)
        end = seen.wait_for(protocol.EVT_TURN_END)
    finally:
        harness.gate.set()
        client.close()

    assert end["status"] == protocol.TURN_CANCELLED
    assert harness.engines["a"].calls == ["trabaja"]


def test_events_are_wire_copies(tmp_path: Path) -> None:
    payload = {"type": protocol.EVT_ERROR, "message": "x", "nested": {"k": 1}}
    seen = _Events()

    def factory(emit) -> _Started:
        emit(payload)
        raise RuntimeError("sin engine")

    client = TerminalBridgeClient(factory, seen)
    client.start()
    with pytest.raises(RuntimeError, match="sin engine"):
        client.wait_ready(5)
    client.close()

    first = seen.of(protocol.EVT_ERROR)[0]
    assert first == payload and first is not payload
    first["nested"]["k"] = 2
    assert payload["nested"]["k"] == 1
    assert "No se pudo arrancar el bridge" in seen.of(protocol.EVT_ERROR)[-1]["message"]


def test_second_close_waits_for_shutdown_already_started() -> None:
    closing = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class SlowClose:
        def handle(self, request):
            return True

        def close(self):
            closing.set()
            assert release.wait(5)

        def wait(self, timeout=None):
            pass

    client = TerminalBridgeClient(lambda emit: _Started(SlowClose(), None))
    client.start()
    client.wait_ready(5)
    client.close(timeout=0)
    assert closing.wait(5)

    def finish_close():
        client.close(timeout=5)
        finished.set()

    waiter = threading.Thread(target=finish_close)
    waiter.start()
    try:
        assert not finished.wait(0.05)
    finally:
        release.set()
        waiter.join(5)
        client.close()
    assert finished.is_set()
    assert client._thread is not None and not client._thread.is_alive()


def test_failing_request_becomes_error_event(tmp_path: Path) -> None:
    seen = _Events()

    class _Exploding:
        active_conversation_id = "a"

        def handle(self, request):
            if request["type"] == protocol.REQ_STATUS:
                raise ValueError("boom")
            return True

        def close(self):
            pass

        def wait(self, timeout=None):
            pass

    client = TerminalBridgeClient(lambda emit: _Started(_Exploding(), None), seen)
    client.start()
    client.wait_ready(5)
    client.send(protocol.REQ_STATUS, conversation_id="a")
    error = seen.wait_for(protocol.EVT_ERROR)
    client.close()
    assert error["message"] == "ValueError: boom"
    assert error["conversation_id"] == "a"


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class BridgeModeAppTests(PilotTestCase):
    def test_lanzador_normal_conecta_el_bridge(self) -> None:
        from nexo.terminal.app import run_textual_face

        with (
            patch("nexo.terminal.app.TerminalFaceApp") as app_class,
            patch("nexo.terminal.app.production_multiplexer_factory") as factory,
        ):
            self.assertEqual(run_textual_face(), 0)
            self.assertIsInstance(app_class.call_args.kwargs["bridge"], TerminalBridgeClient)
            factory.assert_called_once_with()
            app_class.return_value.run.assert_called_once_with()

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _app(self):
        from nexo.terminal.app import TerminalFaceApp
        from tests.test_terminal_face_app import _fake_engine

        harness = _Harness(self.tmp_path, bootstrap_engine=_fake_engine())
        client = TerminalBridgeClient(harness.factory)
        return TerminalFaceApp(bridge=client), harness

    async def _submit(self, app, pilot, text: str) -> None:

        prompt = app.query_one("#prompt", Composer)
        prompt.focus()
        prompt.text = text
        await pilot.press("enter")

    async def test_eventos_tardios_no_cierran_el_siguiente_turno(self) -> None:
        from unittest.mock import MagicMock

        from nexo.bridge import events
        from nexo.terminal.app import TerminalFaceApp
        from tests.test_terminal_face_app import _fake_engine, _wait_until

        bridge = MagicMock(spec=TerminalBridgeClient)
        bridge.active_conversation_id = "cli-default"
        app = TerminalFaceApp(_fake_engine(), bridge=bridge)
        async with app.run_test() as pilot:
            await self._submit(app, pilot, "primero")
            await _wait_until(pilot, lambda: app._bridge_chat_pending)
            app._post_bridge_event(events.turn_start("cli-default", "t1"))
            app._post_bridge_event(events.message("cli-default", "t1", "primera respuesta"))
            app._post_bridge_event(events.turn_end("cli-default", "t1", protocol.TURN_OK))
            await _wait_until(pilot, lambda: not app._busy)

            await self._submit(app, pilot, "segundo")
            await _wait_until(pilot, lambda: app._bridge_chat_pending)
            app._post_bridge_event(events.token("cli-default", "t1", 0, "token obsoleto"))
            app._post_bridge_event(events.message("cli-default", "t1", "respuesta obsoleta"))
            app._post_bridge_event(events.turn_end("cli-default", "t1", protocol.TURN_OK))
            app._post_bridge_event(events.turn_start("cli-default", "t2"))
            await _wait_until(pilot, lambda: app._bridge_turn_id == "t2")
            self.assertTrue(app._busy)
            self.assertEqual(app._draft_text, "")
            self.assertNotIn(
                "respuesta obsoleta",
                "\n".join(widget.text for widget in app.query(MarkdownMessage)),
            )
            app._post_bridge_event(events.message("cli-default", "t2", "segunda respuesta"))
            app._post_bridge_event(events.turn_end("cli-default", "t2", protocol.TURN_OK))
            await _wait_until(pilot, lambda: not app._busy)
            self.assertIn(
                "segunda respuesta",
                "\n".join(widget.text for widget in app.query(MarkdownMessage)),
            )

    async def test_turn_renders_bridge_response(self) -> None:
        from tests.test_terminal_face_app import _wait_until

        app, harness = self._app()
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            await self._submit(app, pilot, "hola")
            await _wait_until(pilot, lambda: not app._busy and "a" in harness.engines)
            await _wait_until(
                pilot,
                lambda: any("hola desde el bridge" in w.text for w in app.query(MarkdownMessage)),
            )
        self.assertEqual(harness.engines["a"].calls, ["hola"])
        # El engine de los paneles es el de arranque del bridge, no uno paralelo.
        self.assertIs(app._engine, harness.bootstrap_engine)

    async def test_cancel_while_busy_stops_turn_instead_of_queueing(self) -> None:
        from tests.test_terminal_face_app import _wait_until

        app, harness = self._app()
        try:
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
                await self._submit(app, pilot, "trabaja")
                await _wait_until(pilot, lambda: bool(app._bridge_turn_id))
                self.assertTrue(app._busy)
                await self._submit(app, pilot, "/cancel")
                await _wait_until(pilot, lambda: not app._busy)
                self.assertIsNone(app._queued_turn)
                await _wait_until(
                    pilot,
                    lambda: any("turno detenido" in w.text for w in app.query(MarkdownMessage)),
                )
        finally:
            harness.gate.set()
        self.assertEqual(harness.engines["a"].calls, ["trabaja"])

    async def test_watchdog_never_releases_bridge_turn(self) -> None:
        from tests.test_terminal_face_app import _wait_until

        app, harness = self._app()
        try:
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
                await self._submit(app, pilot, "trabaja")
                await _wait_until(pilot, lambda: bool(app._bridge_turn_id))
                app._turn_deadline = time.monotonic() - 1
                app._check_turn_watchdog()
                self.assertTrue(app._busy)
                await self._submit(app, pilot, "segundo")
                self.assertEqual(app._queued_turn, "segundo")
                harness.gate.set()
                await _wait_until(pilot, lambda: harness.engines["a"].calls == ["trabaja", "segundo"])
                await _wait_until(pilot, lambda: not app._busy)
        finally:
            harness.gate.set()

    async def test_double_escape_stops_bridge_turn(self) -> None:
        from tests.test_terminal_face_app import _wait_until

        app, harness = self._app()
        try:
            with patch("nexo.terminal.turn_control.ESCAPE_CONFIRM_SECONDS", 60.0):
                async with app.run_test() as pilot:
                    await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
                    await self._submit(app, pilot, "trabaja")
                    await _wait_until(pilot, lambda: bool(app._bridge_turn_id))
                    await pilot.press("escape")
                    self.assertTrue(app._busy)
                    self.assertFalse(app._stop_requested)  # el primer Esc solo avisa
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: not app._busy)
                    await _wait_until(
                        pilot,
                        lambda: any("turno detenido" in w.text for w in app.query(MarkdownMessage)),
                    )
        finally:
            harness.gate.set()
        self.assertEqual(harness.engines["a"].calls, ["trabaja"])

    async def test_ctrl_c_stops_bridge_turn_without_exit_prompt(self) -> None:
        from tests.test_terminal_face_app import _wait_until

        app, harness = self._app()
        try:
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
                await self._submit(app, pilot, "trabaja")
                await _wait_until(pilot, lambda: bool(app._bridge_turn_id))
                await pilot.press("ctrl+c")
                self.assertEqual(len(app.screen_stack), 1)  # detener no abre la confirmacion de salida
                await _wait_until(pilot, lambda: not app._busy)
                self.assertTrue(app.is_running)
        finally:
            harness.gate.set()
