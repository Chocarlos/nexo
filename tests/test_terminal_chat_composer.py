"""Comportamiento de usuario del compositor registrado (no solo del kit)."""

from textual import events

from nexo.terminal.widgets.completion_popup import CompletionPopup
from nexo.terminal.widgets.composer import Composer
from tests.test_terminal_face_app import _bridge_test_app, _fake_engine, _processed_texts, _wait_until
from tests.textual_pilot_utils import PilotTestCase


class ChatComposerTests(PilotTestCase):
    async def test_pegar_multilinea_no_envia_y_el_historial_conserva_saltos(self) -> None:
        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test(size=(60, 20)) as pilot:
            editor = app.query_one(Composer)
            await _wait_until(pilot, lambda: not app._busy and editor.has_focus)
            original = "primera\nsegunda\ntercera\ncuarta\nquinta\nsexta\nseptima"
            app.post_message(events.Paste(original))
            await _wait_until(pilot, lambda: editor.text == original and editor.size.height == 6)
            self.assertEqual(_processed_texts(engine), [])
            self.assertLessEqual(editor.region.bottom, 20)
            await pilot.press("alt+enter", "x")
            value = original + "\nx"
            await _wait_until(pilot, lambda: editor.text == value)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: _processed_texts(engine) == [value] and not app._busy)
            self.assertEqual(editor.text, "")
            await pilot.press("up")
            await _wait_until(pilot, lambda: editor.text == value)

    async def test_escape_cierra_popup_sin_borrar_borrador(self) -> None:
        app = _bridge_test_app(_fake_engine())
        async with app.run_test() as pilot:
            editor = app.query_one(Composer)
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: not app._busy and editor.has_focus)
            await pilot.press("at", "x")
            await _wait_until(pilot, lambda: popup.display)
            await pilot.press("escape")
            await _wait_until(pilot, lambda: not popup.display and editor.has_focus)
            self.assertEqual(editor.text, "@x")

    async def test_busqueda_lenta_cede_el_hilo_y_descarta_el_resultado_al_cerrar(self) -> None:
        import tempfile
        from threading import Event
        from unittest.mock import patch

        from nexo.terminal.bridge_mode import TerminalBridgeEvent

        started = Event()
        release = Event()
        finished = Event()

        def search(_root, _query, cancelled):
            started.set()
            release.wait(5)
            self.assertTrue(cancelled.is_set())
            finished.set()
            return ["atrasado.py"]

        app = _bridge_test_app(_fake_engine())
        with (
            tempfile.TemporaryDirectory() as root,
            patch("nexo.terminal.screens.chat._search_paths", side_effect=search),
        ):
            async with app.run_test() as pilot:
                editor = app.query_one(Composer)
                popup = app.query_one(CompletionPopup)
                await _wait_until(pilot, lambda: not app._busy and editor.has_focus)
                app.post_message(
                    TerminalBridgeEvent(
                        {
                            "type": "conversation.scope",
                            "conversation_id": app._bridge.active_conversation_id,
                            "scope": {"primary_working_directory": root},
                        }
                    )
                )
                try:
                    await pilot.press("at", "a")
                    await _wait_until(pilot, started.is_set)
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: not popup.display and editor.has_focus)
                    release.set()
                    await _wait_until(pilot, finished.is_set)
                    await pilot.pause()
                    self.assertIsNone(popup.selected)
                    self.assertFalse(popup.display)
                    self.assertEqual(editor.text, "@a")
                finally:
                    release.set()
