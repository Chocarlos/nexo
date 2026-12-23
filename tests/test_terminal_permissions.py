"""Pilot ejercita dialogos de S9 con el multiplexer y el engine reales."""

from __future__ import annotations

import tempfile
from pathlib import Path

from textual.widgets import Button, Input, Select, Static

from nexo.bridge import protocol
from nexo.terminal.palette import palette_commands
from nexo.terminal.screens.permissions import PatchListDialog, PermissionDialog, ToolDialog
from tests.terminal_bridge_harness import EngineProbe, wait_ready
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


def _command(title: str, app: object) -> None:
    action = next(callback for label, _, callback in palette_commands() if label == title)
    action(app)


class PermissionTests(PilotTestCase):
    async def test_modo_confirmado_y_chip_refleja_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            app = probe.app
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_ready(app, pilot)
                chips = app.shell.chat.controls.chips
                chips.select(next(index for index, chip in enumerate(chips.chips) if chip.kind == "permission"))
                chips.focus()
                await pilot.press("enter")
                await _wait_until(
                    pilot, lambda: isinstance(app.screen, PermissionDialog) and bool(app.screen.query(Select))
                )
                app.screen.query_one(Select).value = "accept_edits"
                await _wait_until(pilot, lambda: not app.screen.query_one("#s9-apply", Button).disabled)
                self.assertEqual(probe.engine.conversation_scope.permission_mode.value, "ask")
                await pilot.click("#s9-apply")
                await _wait_until(
                    pilot, lambda: "Permiso aplicado" in str(app.screen.query_one("#s9-status", Static).renderable)
                )
                self.assertEqual(probe.engine.conversation_scope.permission_mode.value, "accept_edits")
                self.assertIn(
                    "accept_edits",
                    next(chip.label for chip in app.shell.chat.controls.chips.chips if chip.kind == "permission"),
                )

    async def test_carpetas_requieren_confirmar_y_herramienta_usa_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory).resolve()) as probe:
            app = probe.app
            root = Path(directory).resolve()
            async with app.run_test(size=(120, 36)) as pilot:
                await wait_ready(app, pilot)
                for title, name in (
                    ("Anadir carpeta", "add_working_directory"),
                    ("Abrir como proyecto", "open_as_project"),
                ):
                    folder = root / name
                    folder.mkdir()
                    _command(title, app)
                    await _wait_until(
                        pilot, lambda: isinstance(app.screen, ToolDialog) and bool(app.screen.query("#s9-path"))
                    )
                    app.screen.query_one("#s9-path", Input).value = str(folder)
                    await _wait_until(
                        pilot,
                        lambda: not app.screen.waiting and not app.screen.query_one("#s9-tool-send", Button).disabled,
                    )
                    app.screen.query_one("#s9-tool-send", Button).scroll_visible(animate=False, force=True)
                    await pilot.click("#s9-tool-send")
                    await _wait_until(pilot, lambda: bool(app.screen._grant) and not app.screen.waiting)
                    self.assertNotIn(folder, probe.engine.conversation_scope.active_working_directories)
                    await _wait_until(
                        pilot,
                        lambda: any(
                            event["status"] == "awaiting_approval"
                            and event["operation_id"] == app.screen._grant.operation
                            for event in probe.events.of(protocol.EVT_RUNTIME_STATUS)
                        ),
                    )
                    await _wait_until(pilot, lambda: not app.screen.query_one("#s9-tool-send", Button).disabled)
                    app.screen.query_one("#s9-tool-send", Button).scroll_visible(animate=False, force=True)
                    await pilot.click("#s9-tool-send")
                    await _wait_until(pilot, lambda: app.screen._complete)
                    event = probe.events.of(protocol.EVT_TOOL_RESULT)[-1]
                    self.assertEqual((event["name"], event["result"]["status"]), (name, "ok"))
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: len(app.screen_stack) == 1)

                _command("Ejecutar herramienta", app)
                await _wait_until(pilot, lambda: isinstance(app.screen, ToolDialog) and bool(app.screen.query(Select)))
                app.screen.query_one(Select).value = "list_roots"
                await _wait_until(pilot, lambda: not app.screen.query_one("#s9-tool-send", Button).disabled)
                app.screen.query_one("#s9-tool-send", Button).scroll_visible(animate=False, force=True)
                await pilot.click("#s9-tool-send")
                await _wait_until(pilot, lambda: app.screen._complete)
                event = probe.events.of(protocol.EVT_TOOL_RESULT)[-1]
                self.assertEqual((event["name"], event["result"]["status"]), ("list_roots", "ok"))
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)

                _command("Parches de la conversacion", app)
                await _wait_until(
                    pilot, lambda: isinstance(app.screen, PatchListDialog) and bool(app.screen.query("#s9-status"))
                )
                await _wait_until(
                    pilot, lambda: "Sin parches" in str(app.screen.query_one("#s9-status", Static).renderable)
                )
                snapshots = probe.events.of("mission.extras.snapshot")
                self.assertTrue(any(event["extras"]["kind"] == "patches" for event in snapshots))

    async def test_tool_run_solicita_aprobacion_y_puede_revocarse(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            (probe.project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
            path = probe.project / "test_local.py"
            path.write_text("def test_example():\n    assert True\n", encoding="utf-8")
            app = probe.app
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_ready(app, pilot)
                _command("Ejecutar herramienta", app)
                await _wait_until(pilot, lambda: isinstance(app.screen, ToolDialog) and bool(app.screen.query(Select)))
                app.screen.query_one(Select).value = "run_tests"
                app.screen.query_one("#s9-path", Input).value = path.name
                await _wait_until(pilot, lambda: not app.screen.query_one("#s9-tool-send", Button).disabled)
                await pilot.click("#s9-tool-send")
                await _wait_until(
                    pilot,
                    lambda: any(event["name"] == "run_tests" for event in probe.events.of(protocol.EVT_TOOL_RESULT)),
                )
                [prepared] = [
                    event for event in probe.events.of(protocol.EVT_TOOL_RESULT) if event["name"] == "run_tests"
                ]
                self.assertTrue(prepared["result"]["requires_approval"], prepared["result"])
                await _wait_until(pilot, lambda: bool(app.screen._grant))
                grant = app.screen._grant
                await _wait_until(
                    pilot,
                    lambda: any(
                        event["status"] == "awaiting_approval" and event["operation_id"] == grant.operation
                        for event in probe.events.of(protocol.EVT_RUNTIME_STATUS)
                    ),
                )
                await pilot.press("escape")
                await _wait_until(
                    pilot,
                    lambda: any(
                        event.get("kind") == "cancel" and event.get("payload", {}).get("status") == "approval_revoked"
                        for event in probe.events.of("activity")
                    ),
                )
                self.assertFalse(
                    any(
                        event["name"] == "run_tests" and event["result"]["status"] == "ok"
                        for event in probe.events.of(protocol.EVT_TOOL_RESULT)
                    )
                )

    async def test_carpeta_invalida_muestra_el_rechazo_real_del_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            app = probe.app
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_ready(app, pilot)
                before = probe.engine.conversation_scope.active_working_directories
                _command("Anadir carpeta", app)
                await _wait_until(
                    pilot, lambda: isinstance(app.screen, ToolDialog) and bool(app.screen.query("#s9-path"))
                )
                app.screen.query_one("#s9-path", Input).value = "relativa"
                await pilot.click("#s9-tool-send")
                await _wait_until(pilot, lambda: app.screen._complete)
                self.assertIn("absoluta", str(app.screen.query_one("#s9-status", Static).renderable))
                self.assertEqual(probe.engine.conversation_scope.active_working_directories, before)
                self.assertIsNone(app.screen._grant)
