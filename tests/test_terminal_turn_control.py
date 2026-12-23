"""Detener el turno y conservar su exclusividad en la cara Textual (NEXO-sv7.2).

Los turnos pasan por el bridge. Se comprueban la cancelacion cooperativa y
la exclusividad mientras el turno sigue en vuelo.
"""

from __future__ import annotations

import asyncio
import importlib.util
import threading
import time
import unittest
from unittest.mock import patch

from nexo.cancellation import raise_if_cancelled
from nexo.terminal.turn_control import TurnControlMixin
from nexo.terminal.widgets.composer import Composer
from tests.test_terminal_face_app import (
    _FACTORY_RELEASE_SAFETY_SECONDS,
    _bridge_test_app,
    _fake_engine,
    _processed_texts,
    _streaming_engine,
    _wait_for_processed,
    _wait_for_screen,
    _wait_for_selector,
    _wait_until,
)
from tests.textual_pilot_utils import PilotTestCase, chat_texts

_HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


class _TurnProbe:
    """``process`` de un engine de prueba que reacciona a la cancelacion como el real.

    El primer turno emite un token parcial y queda esperando ``release``; si
    ``honors_cancel`` consulta ``raise_if_cancelled`` (los puntos de control del
    engine), y si no, simula un turno que ignora la cancelacion. Los siguientes
    turnos responden al instante. ``max_active`` mide el solapamiento real.
    """

    def __init__(self, *, honors_cancel: bool = True) -> None:
        self.honors_cancel = honors_cancel
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []
        self.max_active = 0
        self._active = 0
        self._lock = threading.Lock()

    def process(self, text, progress_callback=None, stream_callback=None):
        with self._lock:
            self.calls.append(text)
            self._active += 1
            self.max_active = max(self.max_active, self._active)
            first = len(self.calls) == 1
        try:
            if not first:
                return f"eco {text}"
            if stream_callback is not None:
                stream_callback("parcial ")
            self.started.set()
            while not self.release.wait(0.005):
                if self.honors_cancel:
                    raise_if_cancelled()
            return "respuesta completa"
        finally:
            with self._lock:
                self._active -= 1


def _ready(app) -> bool:
    return app._engine is not None and bool(app.query("#prompt"))


def _chat_text(app) -> str:

    return "\n".join(chat_texts(app))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class StopTurnTests(PilotTestCase):
    """Detener de verdad: /cancel, Esc doble y Ctrl+C cortan el turno en vuelo."""

    async def _submit(self, app, pilot, text: str) -> None:

        prompt = app.query_one("#prompt", Composer)
        prompt.focus()
        prompt.text = text
        await pilot.press("enter")

    async def _start_turn(self, app, pilot, probe: _TurnProbe, text: str = "trabaja") -> None:
        await _wait_until(pilot, lambda: _ready(app))
        await self._submit(app, pilot, text)
        await _wait_until(pilot, lambda: probe.started.is_set() and app._turn_in_flight())

    async def test_cancel_detiene_el_turno_conserva_lo_escrito_y_no_se_encola(self) -> None:

        probe = _TurnProbe()
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await self._start_turn(app, pilot, probe)
                await self._submit(app, pilot, "/cancel")
                await _wait_until(pilot, lambda: not app._busy)
                self.assertIsNone(app._queued_turn)  # /cancel NO se encola como siguiente turno
                text = _chat_text(app)
                self.assertIn("parcial", text)  # lo ya escrito se conserva
                self.assertIn("turno detenido", text)
        finally:
            probe.release.set()
        self.assertEqual(probe.calls, ["trabaja"])

    async def test_cancel_sin_turno_llega_al_engine_como_comando(self) -> None:

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: _ready(app))
            await self._submit(app, pilot, "/cancel")
            await _wait_for_processed(engine, pilot, 1)
        self.assertEqual(_processed_texts(engine), ["/cancel"])

    async def test_esc_solo_arma_y_el_segundo_esc_detiene(self) -> None:

        probe = _TurnProbe()
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            # Ventana amplia: el test no depende del reloj de una maquina cargada.
            with patch("nexo.terminal.turn_control.ESCAPE_CONFIRM_SECONDS", 60.0):
                async with app.run_test() as pilot:
                    await self._start_turn(app, pilot, probe)
                    await pilot.press("escape")
                    self.assertTrue(app._busy)
                    self.assertFalse(app._stop_requested)  # el primer Esc solo avisa
                    self.assertGreater(app._stop_armed_until, time.monotonic())
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: not app._busy)
                    self.assertIn("turno detenido", _chat_text(app))
        finally:
            probe.release.set()

    async def test_esc_con_ventana_vencida_vuelve_a_armar_sin_detener(self) -> None:

        probe = _TurnProbe()
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await self._start_turn(app, pilot, probe)
                await pilot.press("escape")
                app._stop_armed_until = time.monotonic() - 1.0  # la ventana ya vencio
                await pilot.press("escape")
                self.assertTrue(app._busy)
                self.assertFalse(app._stop_requested)  # re-armo, no detuvo
                self.assertGreater(app._stop_armed_until, time.monotonic())
        finally:
            probe.release.set()

    async def test_ctrl_c_detiene_y_la_segunda_pulsacion_pide_salir(self) -> None:
        from textual.widgets import Button

        from nexo.terminal.screens.modals import ConfirmExitModal

        probe = _TurnProbe(honors_cancel=False)  # un turno que tarda en obedecer
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await self._start_turn(app, pilot, probe)
                await pilot.press("ctrl+c")
                self.assertTrue(app._stop_requested)  # la primera pulsacion detiene
                self.assertEqual(len(app.screen_stack), 1)  # y no abre confirmacion
                await pilot.press("ctrl+c")
                await _wait_for_screen(app, pilot, ConfirmExitModal)
                self.assertIsInstance(app.screen, ConfirmExitModal)
                await _wait_for_selector(app, pilot, "#exit-no")
                app.screen.query_one("#exit-no", Button).press()  # "Seguir aqui"
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                self.assertTrue(app.is_running)
                self.assertTrue(app._busy)  # el turno sigue siendo el unico en vuelo
                probe.release.set()
                await _wait_until(pilot, lambda: not app._busy)
        finally:
            probe.release.set()

    async def test_ctrl_q_con_turno_pide_salir_sin_detenerlo(self) -> None:
        from nexo.terminal.screens.modals import ConfirmExitModal

        probe = _TurnProbe(honors_cancel=False)
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await self._start_turn(app, pilot, probe)
                await pilot.press("ctrl+q")
                await _wait_for_screen(app, pilot, ConfirmExitModal)
                self.assertIsInstance(app.screen, ConfirmExitModal)
                self.assertFalse(app._stop_requested)  # Ctrl+Q es salir: no detiene el turno
        finally:
            probe.release.set()

    async def test_ctrl_c_llega_a_la_app_con_el_prompt_enfocado(self) -> None:
        # Regresion: el Input de Textual 5 enlaza ctrl+c a copiar y se comia la tecla,
        # asi que con el prompt enfocado la app nunca recibia Ctrl+C.

        from nexo.terminal.app import TerminalFaceApp

        called: list[bool] = []
        app = _bridge_test_app(_fake_engine())
        with patch.object(TerminalFaceApp, "action_quit", lambda self: called.append(True)):
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: _ready(app))
                app.query_one("#prompt", Composer).focus()
                await pilot.press("ctrl+c")
                await _wait_until(pilot, lambda: bool(called))

    async def test_ctrl_c_con_texto_seleccionado_copia_y_no_sale(self) -> None:

        from nexo.terminal.app import TerminalFaceApp

        called: list[bool] = []
        app = _bridge_test_app(_fake_engine())
        with patch.object(TerminalFaceApp, "action_quit", lambda self: called.append(True)):
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: _ready(app))
                prompt = app.query_one("#prompt", Composer)
                prompt.focus()
                prompt.text = "hola mundo"
                prompt.select_all()
                await pilot.press("ctrl+c")
                await pilot.pause(0.1)
                self.assertEqual(app.clipboard, "hola mundo")
                self.assertEqual(called, [])

    async def test_detener_dos_veces_no_repite_la_cancelacion(self) -> None:

        probe = _TurnProbe(honors_cancel=False)
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await self._start_turn(app, pilot, probe)
                with patch.object(app._bridge, "cancel", wraps=app._bridge.cancel) as cancel:
                    app.request_stop_turn()
                    app.request_stop_turn()
                cancel.assert_called_once_with(app._bridge_turn_id)
        finally:
            probe.release.set()

    async def test_detener_durante_la_carga_del_motor_no_cancela_nada(self) -> None:

        started = threading.Event()
        release = threading.Event()
        engine = _fake_engine()

        def _factory():
            started.set()
            if not release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS):
                raise RuntimeError("el test no libero la factory")
            return engine

        app = _bridge_test_app(engine_factory=_factory)
        try:
            async with app.run_test() as pilot:
                await _wait_for_selector(app, pilot, "#prompt")
                self.assertTrue(await asyncio.to_thread(started.wait, 30))
                self.assertTrue(app._busy)  # cargando: _busy no implica turno en vuelo
                self.assertFalse(app._turn_in_flight())
                app.request_stop_turn()
                await pilot.press("escape")
                self.assertFalse(app._stop_requested)
                self.assertEqual(app._stop_armed_until, 0.0)
                self.assertTrue(app._busy)
                release.set()
                await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
        finally:
            release.set()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class TurnExclusivityTests(PilotTestCase):
    """El watchdog avisa pero no libera: nunca hay dos engine.process a la vez."""

    async def test_watchdog_avisa_y_no_libera_la_exclusividad(self) -> None:

        probe = _TurnProbe(honors_cancel=False)  # el turno colgado ignora la cancelacion
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: _ready(app))
                prompt = app.query_one("#prompt", Composer)
                prompt.focus()
                prompt.text = "colgado"
                await pilot.press("enter")
                await _wait_until(pilot, lambda: probe.started.is_set() and bool(app._bridge_turn_id))
                turn_id = app._bridge_turn_id
                # Vence el watchdog: el chequeo del tick solo avisa.
                app._turn_deadline = time.monotonic() - 1.0
                app._check_turn_watchdog()
                await pilot.pause(0.02)
                self.assertTrue(app._busy)  # la cara NO se libero
                self.assertEqual(app._bridge_turn_id, turn_id)  # el turno vigente sigue siendo ese
                self.assertTrue(app._watchdog_warned)
                # Un mensaje nuevo se encola: NO arranca un segundo engine.process.
                prompt.text = "segundo"
                await pilot.press("enter")
                await _wait_until(pilot, lambda: app._queued_turn == "segundo")
                self.assertEqual(probe.calls, ["colgado"])
                # Al terminar el primero, el encolado sale despues; nunca en paralelo.
                probe.release.set()
                await _wait_until(pilot, lambda: probe.calls == ["colgado", "segundo"] and not app._busy)
        finally:
            probe.release.set()
        self.assertEqual(probe.max_active, 1)

    async def test_watchdog_avisa_una_sola_vez(self) -> None:

        probe = _TurnProbe(honors_cancel=False)
        app = _bridge_test_app(_streaming_engine(probe.process))
        try:
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: _ready(app))
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "colgado"
                await pilot.press("enter")
                await _wait_until(pilot, lambda: probe.started.is_set())
                app._turn_deadline = time.monotonic() - 1.0
                with patch.object(app, "notify") as notify:
                    app._check_turn_watchdog()
                    app._check_turn_watchdog()
                self.assertEqual(notify.call_count, 1)
        finally:
            probe.release.set()


class TurnControlUnitTests(unittest.TestCase):
    """Piezas puras del mixin (sin Textual)."""

    def test_reconoce_los_comandos_de_detener(self) -> None:
        for text in ("/cancel", " /STOP ", "/detener"):
            with self.subTest(text=text):
                self.assertTrue(TurnControlMixin._is_stop_command(text))
        for text in ("cancel", "/cancelar-job", "/approve", ""):
            with self.subTest(text=text):
                self.assertFalse(TurnControlMixin._is_stop_command(text))
