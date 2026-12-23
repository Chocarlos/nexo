"""Alcance de Ctrl+K sobre pantallas, controles y catalogo con bridge real."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from rich.text import Text
from textual.command import CommandList, CommandPalette, Hit
from textual.widgets import Button

from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.palette import _REGISTERED_COMMANDS, _NexoCommandProvider, command_entries
from nexo.terminal.screens.conversations import ConversationModeModal, ConversationsModal
from nexo.terminal.screens.diagnostics import DiagnosticsScreen
from nexo.terminal.screens.graph import GraphScreen
from nexo.terminal.screens.models import ModelsScreen
from tests.terminal_bridge_harness import EngineProbe, wait_ready
from tests.terminal_contrast_utils import measure
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


async def choose(app, pilot, title: str) -> None:
    await pilot.press("ctrl+k")
    await _wait_until(pilot, lambda: isinstance(app.screen, CommandPalette))
    await pilot.press(*title)

    def found() -> bool:
        listing = app.screen.query_one(CommandList)
        return any(listing.get_option_at_index(i).hit.text == title for i in range(listing.option_count))

    await _wait_until(pilot, found)
    listing = app.screen.query_one(CommandList)
    if listing.highlighted is None:
        await pilot.press("down")
    for _ in range(listing.option_count + 1):
        target = next(i for i in range(listing.option_count) if listing.get_option_at_index(i).hit.text == title)
        current = listing.highlighted or 0
        if current == target:
            break
        await pilot.press("down" if current < target else "up")
    await pilot.press("enter")
    await _wait_until(pilot, lambda: not isinstance(app.screen, CommandPalette))


class PalettePilotTests(PilotTestCase):
    async def test_nueve_destinos_y_botones_alcanzables_por_teclado(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            assert probe.client is not None
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                await _wait_until(pilot, lambda: bool(probe.app.shell.chat.controls.command_catalog))
                expected = {f"catalog:{row['name']}" for row in probe.app.shell.chat.controls.command_catalog}
                actual = {entry.id for entry in command_entries(probe.app) if entry.id.startswith("catalog:")}
                self.assertEqual(actual, expected)
                visited = set()
                for section in probe.app.shell.sections.values():
                    await choose(probe.app, pilot, f"{section.title} ({section.navigation_number})")
                    await _wait_until(pilot, lambda section=section: probe.app.shell.active == section.section_id)
                    self.assertTrue(section.display)
                    visited.add(section.section_id)
                    entries = command_entries(probe.app)
                    ids = {entry.id for entry in entries}
                    for button in section.query(Button):
                        if button.visible and button.display and button.region.width and button.region.height:
                            self.assertIn(f"button:{button.id or id(button)}", ids)
                self.assertEqual(len(visited), 9)
                await choose(probe.app, pilot, "Misiones (5)")
                missions = probe.app.shell.sections["missions"]
                refresh = probe.app.query_one("#mission-refresh", Button)
                with patch.object(refresh, "press", wraps=refresh.press) as pressed:
                    await choose(probe.app, pilot, "Misiones: Actualizar")
                    await _wait_until(pilot, lambda: pressed.call_count == 1 and not missions.pending)
                self.assertTrue(probe.events.of("mission.catalog"))

    async def test_acciones_globales_y_destinos_auxiliares_con_cliente_real(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: app.conversations.may_send)
                original = app.conversations.active
                await choose(app, pilot, "Nueva conversacion")
                await _wait_until(pilot, lambda: app.conversations.may_send and app.conversations.active != original)
                await choose(app, pilot, "Conversaciones")
                await _wait_until(pilot, lambda: isinstance(app.screen, ConversationsModal))
                await pilot.press("escape")
                for command_id, screen_type in (
                    ("abrir-modelos", ModelsScreen),
                    ("abrir-diagnostico", DiagnosticsScreen),
                    ("abrir-grafo", GraphScreen),
                ):
                    await choose(app, pilot, _REGISTERED_COMMANDS[command_id].title)
                    await _wait_until(pilot, lambda screen_type=screen_type: isinstance(app.screen, screen_type))
                    screen = app.screen
                    if isinstance(screen, GraphScreen):
                        await _wait_until(pilot, lambda screen=screen: not screen._pending)
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                before = app.conversations.effort
                await choose(app, pilot, "Esfuerzo")
                await _wait_until(pilot, lambda: app.conversations.effort != before)
                await choose(app, pilot, "Modo de respuesta")
                await _wait_until(pilot, lambda: isinstance(app.screen, ConversationModeModal))
                await pilot.press("escape")

    async def test_catalogo_metadatos_inertes_y_contexto_revalidado(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            app = probe.app
            assert probe.client is not None
            async with app.run_test(size=(120, 36)) as pilot:
                await wait_ready(app, pilot)
                controls = app.shell.chat.controls
                await _wait_until(pilot, lambda: bool(controls.command_catalog))
                controls.bridge_event(
                    {
                        "type": "commands.catalog",
                        "commands": [
                            {
                                "name": "/prueba",
                                "description": "[link=https://invalid.test]literal[/link]",
                                "usage": "/prueba <ruta>",
                                "keywords": ["palabraunica"],
                                "available": True,
                            },
                            {"name": "/no_disponible", "available": False},
                            {"name": "/prueba;ejecutar", "available": True},
                        ],
                    }
                )
                entries = command_entries(app)
                self.assertEqual(
                    [entry.id for entry in entries if entry.id.startswith("catalog:")], ["catalog:/prueba"]
                )
                provider = _NexoCommandProvider(app.screen)
                hits = [hit async for hit in provider.search("palabraunica")]
                self.assertEqual(len(hits), 1)
                assert isinstance(hits[0], Hit)
                self.assertIsInstance(hits[0].match_display, Text)
                self.assertIn("\\[link=", hits[0].help or "")
                with patch.object(probe.client, "send", wraps=probe.client.send) as sent:
                    await choose(app, pilot, "Comando /prueba")
                    self.assertEqual(controls.editor.text, "/prueba ")
                    self.assertFalse(any(call.args[0] == "chat" for call in sent.call_args_list))
                stale = next(entry for entry in entries if entry.id == "catalog:/prueba")
                controls.editor.text = "borrador conservado"
                stale.invoke(app)
                self.assertEqual(controls.editor.text, "borrador conservado")
                original_scope = app.shell.scope
                app.shell.scope = "otra-conversacion"
                try:
                    with patch("nexo.terminal.palette._prepare_command") as prepare:
                        stale.invoke(app)
                        prepare.assert_not_called()
                finally:
                    app.shell.scope = original_scope

    async def test_boton_deshabilitado_no_se_ejecuta_desde_paleta(self) -> None:
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                await choose(probe.app, pilot, "Misiones (5)")
                button = probe.app.query_one("#mission-cancel", Button)
                entry = next(entry for entry in command_entries(probe.app) if entry.id == "button:mission-cancel")
                self.assertTrue(button.disabled)
                with patch.object(button, "press") as press:
                    entry.invoke(probe.app)
                    press.assert_not_called()
                refresh = probe.app.query_one("#mission-refresh", Button)
                stale = next(entry for entry in command_entries(probe.app) if entry.id == "button:mission-refresh")
                probe.app.shell.select("chat")
                with patch.object(refresh, "press") as press:
                    stale.invoke(probe.app)
                    press.assert_not_called()
                stop = next(entry for entry in command_entries(probe.app) if entry.id == "global:Detener turno")
                with patch.object(probe.app, "exit") as exit_app:
                    stop.invoke(probe.app)
                    exit_app.assert_not_called()
                self.assertEqual(probe.app.COMMANDS, {_NexoCommandProvider})
                with patch.object(probe.app, "action_quit") as quit_app:
                    await choose(probe.app, pilot, "Salir")
                    quit_app.assert_called_once_with()

    async def test_paleta_aa_y_capturas_dos_temas_tres_anchos(self) -> None:
        folder = Path(__file__).resolve().parents[1] / "internal/informes/evidencias/20261117-tui-s17"
        folder.mkdir(parents=True, exist_ok=True)
        report = {}
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                for theme in ("dark", "light"):
                    probe.app.apply_terminal_theme(theme)
                    for width, height in ((120, 36), (80, 24), (60, 20)):
                        await pilot.resize_terminal(width, height)
                        await pilot.press("ctrl+k")
                        await _wait_until(
                            pilot,
                            lambda: (
                                isinstance(probe.app.screen, CommandPalette)
                                and probe.app.screen.query_one(CommandList).option_count > 0
                            ),
                        )
                        for control in (
                            probe.app.screen.query_one(CommandList),
                            probe.app.screen.query_one("CommandInput"),
                        ):
                            samples = measure(control)
                            self.assertTrue(samples)
                            for sample in samples:
                                self.assertGreaterEqual(sample["ratio"], sample["threshold"], sample)
                            report[f"{theme}-{width}-{type(control).__name__}"] = {
                                "samples": len(samples),
                                "minimum_ratio": min(sample["ratio"] for sample in samples),
                            }
                        (folder / f"paleta-{theme}-{width}.svg").write_text(
                            "\n".join(line.rstrip() for line in probe.app.export_screenshot().splitlines()) + "\n",
                            encoding="utf-8",
                        )
                        await pilot.press("escape")
        (folder / "contraste-paleta.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
