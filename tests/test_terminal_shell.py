"""Flujos del shell, extensiones y matriz visual sobre estilos resueltos."""

from __future__ import annotations

import json
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Button, Static

from nexo.terminal import palette
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.screens import extensions, registry
from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.widgets.composer import Composer
from tests.terminal_contrast_utils import measure
from tests.test_terminal_bridge_approvals import _event, _FakeBridge
from tests.test_terminal_face_app import _bridge_test_app, _fake_engine, _wait_until
from tests.textual_pilot_utils import PilotTestCase, chat_texts


class ShellTests(PilotTestCase):
    async def test_prompt_and_help_reveal_chat_from_other_sections(self):
        app = _bridge_test_app(_fake_engine())
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            await pilot.press("f3")
            self.assertEqual(app.shell.active, "inbox")
            prompt = app.query_one("#prompt", Composer)
            prompt.focus()
            prompt.text = "prueba de auditoria"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: any("hecho" in row for row in chat_texts(app)))
            self.assertTrue(app.query_one("#section-chat").display)
            app.shell.select("settings")
            await pilot.press("f1")
            await _wait_until(pilot, lambda: any("/help" in row for row in chat_texts(app)))
            self.assertTrue(app.query_one("#section-chat").display)

    async def test_start_failure_ends_loading_state(self):
        def unavailable():
            raise RuntimeError("arranque de prueba")

        app = TerminalFaceApp(engine_factory=unavailable)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app.query_one("#prompt", Composer).disabled)
            self.assertEqual(app.shell.runtime, "no disponible")
            self.assertIn("No se pudo conectar", str(app.query_one("#context-mission", Static).renderable))
            self.assertIn("No se pudo conectar", str(app.query_one("#context-processes", Static).renderable))

    async def test_demo_legacy_settings_uses_only_fixture_data(self):
        with patch.dict(os.environ, {"NEXO_TUI_DEMO": "1"}):
            app = TerminalFaceApp()
        with patch("nexo.credentials.default_credential_store") as credential_store:
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: not app._busy)
                app.shell.select("settings")
                app.query_one("#st-nav-credentials", Button).press()
                await _wait_until(
                    pilot, lambda: "OPENAI_API_KEY" in str(app.query_one("#st-cred-detail", Static).renderable)
                )
                credential_store.assert_not_called()
                app._open_credential_editor("demo")
                self.assertEqual(len(app.screen_stack), 1)

    async def test_palette_composer_timeout_and_cleanup(self):
        calls = []
        with (
            patch.dict(extensions._COMPOSER_ACTIONS, {}, clear=True),
            patch.dict(palette._REGISTERED_COMMANDS, {}, clear=True),
        ):
            extensions.registrar_accion_compositor(
                extensions.ComposerAction(
                    "example",
                    lambda app: "Ejemplo",
                    lambda app: calls.append("chip"),
                    enabled=lambda app: not app._busy,
                )
            )
            palette.registrar_comando("example", "Ejemplo S4", "Prueba", lambda app: calls.append("palette"))
            bridge = _FakeBridge()
            app = TerminalFaceApp(bridge=bridge)
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: not app._busy)
                bridge.emit(
                    {"type": "runtime.status", "conversation_id": bridge.active_conversation_id, "status": "idle"}
                )
                button = app.query_one("#composer-example", Button)
                await _wait_until(pilot, lambda: not button.disabled)
                button.press()
                await _wait_until(pilot, lambda: calls == ["chip"])
                await pilot.press("ctrl+k")
                await pilot.press(*"Ejemplo S4")
                await pilot.press("enter")
                await _wait_until(pilot, lambda: "palette" in calls)
                results = []
                request_id = app.shell.requests.submit(
                    lambda: bridge.send("mission.get", conversation_id=bridge.active_conversation_id),
                    results.append,
                    responses=("mission.snapshot",),
                    timeout=0.05,
                )
                await _wait_until(pilot, lambda: bool(results))
                self.assertEqual(results[0]["type"], "error")
                app._busy = True
                app._bridge_chat_pending = True
                bridge.emit({"type": "error", "id": request_id, "message": "respuesta tardia"})
                await pilot.pause()
                self.assertTrue(app._busy)
                self.assertEqual(len(results), 1)
                app._busy = False
                app.shell.requests.close()
                self.assertFalse(app.shell.requests.pending)

    async def test_navigation_typing_overlay_and_dock(self):
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            self.assertEqual(app.query_one("#sidebar").region.width, 34)
            self.assertEqual(app.query_one("#topbar").region.y, 0)
            self.assertEqual(app.query_one("#navigation").region.y, 1)
            await pilot.press("1", "9")
            self.assertEqual(app.query_one("#prompt", Composer).text, "19")
            self.assertEqual(app.shell.active, "chat")
            app.query_one("#nav-chat").focus()
            for number, section in enumerate(app.shell.sections.values(), 1):
                await pilot.press(str(number))
                self.assertEqual(app.shell.active, section.section_id)
            bridge.emit(_event())
            await _wait_until(pilot, lambda: app.query_one("#approval-dock").display)
            for size in ((119, 30), (100, 30), (84, 24), (80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                self.assertFalse(app.query_one("#sidebar").display)
                if size[0] >= 84:
                    self.assertLessEqual(app.query_one("#nav-settings").region.right, size[0])
                self.assertIn("Ajust", app.query_one("#nav-settings").render_line(0).text)
                await pilot.press("ctrl+b")
                await _wait_until(pilot, lambda: app.query_one("#sidebar").display)
                self.assertLessEqual(app.query_one("#sidebar").region.bottom, app.query_one("#approval-dock").region.y)
                self.assertGreater(app.query_one("#prompt").region.y, app.query_one("#approval-dock").region.y)
                await pilot.press("ctrl+b")

    async def test_events_dynamic_and_correlated_errors_do_not_end_chat(self):
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: bool(app.shell.requests.pending))
            bridge.emit(
                {
                    "type": "conversation.catalog",
                    "conversations": [
                        {
                            "conversation_id": bridge.active_conversation_id,
                            "title": "Sesion activa",
                            "runtime_status": "idle",
                        }
                    ],
                }
            )
            await _wait_until(pilot, lambda: "idle" in str(app.query_one("#runtime-state", Static).renderable))
            self.assertIn("Sesion activa", str(app.query_one("#conversation-title", Static).renderable))
            request = next(row for row in bridge.requests if row["type"] == "mission.get")
            app._busy = True
            app._bridge_chat_pending = True
            bridge.emit(
                {
                    "type": "error",
                    "id": request["id"],
                    "message": "fallo",
                    "conversation_id": bridge.active_conversation_id,
                }
            )
            await _wait_until(pilot, lambda: "consultar" in str(app.query_one("#context-mission", Static).renderable))
            self.assertTrue(app._busy)
            for state in ("running", "completed", "failed", "blocked", "awaiting_approval"):
                bridge.emit(
                    {
                        "type": "mission.snapshot",
                        "conversation_id": bridge.active_conversation_id,
                        "mission": {"goal": "[bold]x\x1b[2J", "phase": "revision", "status": state, "steps_done": 3},
                    }
                )
                await _wait_until(
                    pilot, lambda state=state: state in str(app.query_one("#context-mission", Static).renderable)
                )
                text = str(app.query_one("#context-mission", Static).renderable)
                self.assertIn("3", text)
                self.assertNotIn("\x1b", text)
            bridge.emit({"type": "mission.snapshot", "conversation_id": "other", "mission": {"goal": "FOREIGN"}})
            await pilot.pause()
            self.assertNotIn("FOREIGN", str(app.query_one("#context-mission", Static).renderable))
            bridge.emit({"type": "mission.snapshot", "conversation_id": bridge.active_conversation_id, "mission": None})
            await _wait_until(pilot, lambda: "Sin mision" in str(app.query_one("#context-mission", Static).renderable))
            app._busy = False

    async def test_registered_section_receives_events_and_lifecycle(self):
        registry.registered_sections()
        with patch.dict(registry._SECTIONS, registry._SECTIONS.copy(), clear=True):
            registry._SECTIONS.pop("library", None)

            @registry.registrar_pantalla
            class Example(TerminalSection):
                section_id = "library"
                title = "Ejemplo"
                navigation_number = 6
                event_types = ("runtime.*",)
                shown = False
                hidden = False
                received = False

                def on_show(self):
                    self.shown = True

                def on_hide(self):
                    self.hidden = True

                def on_bridge_event(self, event):
                    self.received = True
                    self.set_state("empty", event["status"])

            bridge = _FakeBridge()
            app = TerminalFaceApp(bridge=bridge)
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: not app._busy)
                app.shell.select("library")
                example = app.query_one(Example)
                await _wait_until(pilot, lambda: example.shown)
                bridge.emit(
                    {"type": "runtime.status", "conversation_id": bridge.active_conversation_id, "status": "idle"}
                )
                await _wait_until(pilot, lambda: example.received)
                app.shell.select("chat")
                await _wait_until(pilot, lambda: example.hidden)

    async def test_real_client_callback_and_confirmation(self):
        app = _bridge_test_app(_fake_engine())
        results = []
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            ui_thread = threading.get_ident()
            app.shell.requests.submit(
                lambda: app._bridge.send("mission.get", conversation_id=app._bridge.active_conversation_id),
                lambda event: results.append((event, threading.get_ident())),
                responses=("mission.snapshot",),
            )
            await _wait_until(pilot, lambda: bool(results))
            self.assertEqual(results[0][0]["type"], "mission.snapshot")
            self.assertEqual(results[0][1], ui_thread)
            processes = []
            app.shell.requests.submit(
                lambda: app._bridge.send("proc.list", conversation_id=app._bridge.active_conversation_id),
                processes.append,
                responses=("mission.extras.snapshot",),
            )
            await _wait_until(pilot, lambda: bool(processes))
            self.assertEqual(processes[0]["extras"]["kind"], "processes")
            self.assertTrue(app.query_one("#context-processes").display)
            answers = []
            app.push_screen(ConfirmActionModal("Eliminar", "Se perdera el registro seleccionado"), answers.append)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: bool(answers))
            self.assertEqual(answers, [False])


class ShellContrastProbe(PilotTestCase):
    async def test_matrix(self):
        report = {}
        evidence = os.environ.get("NEXO_SHELL_EVIDENCE")
        destination = Path(evidence) if evidence else None
        if destination is not None:
            destination.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {"NEXO_TUI_DEMO": "1"}):
            app = TerminalFaceApp()
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(
                pilot, lambda: not app._busy and "Arreglar" in str(app.query_one("#context-mission", Static).renderable)
            )
            await _wait_until(pilot, lambda: app.query_one("#approval-dock").display)
            for size in ((120, 36), (100, 30), (80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                for section_id in app.shell.sections:
                    app.shell.select(section_id)
                    await pilot.pause()
                    samples = []
                    for widget in app.screen.walk_children():
                        samples.extend(measure(widget))
                    self.assertTrue(samples)
                    report[f"{section_id}-{size[0]}"] = samples
                app.shell.select("chat")
                prompt = app.query_one("#prompt", Composer)
                prompt.text = "Texto seleccionado"

                def _prompt_has_focus(prompt=prompt) -> bool:
                    if not prompt.has_focus:
                        prompt.focus()
                    return bool(prompt.has_focus)

                await _wait_until(pilot, _prompt_has_focus)
                prompt.selection = type(prompt.selection)((0, 0), (0, 5))
                self.assertEqual(prompt.selected_text, "Texto")
                await pilot.pause()
                report[f"selection-{size[0]}"] = measure(prompt)
                self.assertTrue(report[f"selection-{size[0]}"])
                prompt.text = ""
                app.query_one("#nav-chat").focus()
                await pilot.pause()
                if destination is not None:
                    (destination / f"shell-{os.environ.get('NEXO_THEME', 'dark')}-{size[0]}.svg").write_text(
                        app.export_screenshot(), encoding="utf-8"
                    )
                if size[0] < 120:
                    panel = app.query_one("#sidebar")
                    await pilot.press("ctrl+b")
                    await _wait_until(pilot, lambda panel=panel: bool(measure(panel.query_one("#context-mission"))))
                    report[f"panel-{size[0]}"] = [
                        sample for widget in panel.walk_children() for sample in measure(widget)
                    ]
                    if destination is not None:
                        (destination / f"shell-{os.environ.get('NEXO_THEME', 'dark')}-{size[0]}-panel.svg").write_text(
                            app.export_screenshot(), encoding="utf-8"
                        )
                    await pilot.press("ctrl+b")
            app.shell.select("settings")
            app.query_one("#st-nav-appearance", Button).press()
            await _wait_until(pilot, lambda: "Tema activo:" in str(app.query_one("#st-theme-state", Static).renderable))
            report["config"] = [sample for widget in app.screen.walk_children() for sample in measure(widget)]
        print("CONTRAST_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


if __name__ == "__main__":
    unittest.main(defaultTest="ShellContrastProbe")
