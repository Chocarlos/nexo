from __future__ import annotations

import tempfile
from pathlib import Path

from textual.widgets import Button, Input, OptionList

from nexo.bridge import build_production_bridge
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.conversation_catalog import ConversationCatalog, ConversationNotFoundError
from nexo.conversation_scope import ConversationScopeStore
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory
from nexo.terminal.screens.conversations import (
    ConversationInput,
    ConversationList,
    ConversationModeModal,
    ConversationsModal,
)
from nexo.terminal.widgets.chip_bar import ChipBar
from tests.terminal_bridge_harness import EngineProbe, submit, wait_assistant
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase, chat_texts


class ConversationTests(PilotTestCase):
    async def select(self, app, pilot, conversation_id: str) -> None:
        picker = app.screen.query_one(ConversationList)
        picker.highlighted = picker.get_option_index(conversation_id)
        picker.focus()
        await pilot.press("enter")

    async def open_picker(self, app, pilot) -> None:
        await pilot.press("ctrl+o")
        await _wait_until(pilot, lambda: isinstance(app.screen, ConversationsModal) and app.conversations.catalog_ready)

    async def type_confirmation(self, app, pilot, text: str) -> None:
        await _wait_until(pilot, lambda: isinstance(app.screen, ConversationInput))
        app.screen.query_one(Input).value = text
        await pilot.press("enter")

    async def test_lifecycle_with_two_production_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "sessions") as probe:
            catalog = ConversationCatalog(ConversationScopeStore(probe.data_root))
            foreign = catalog.create("desktop-owned", title="Abierta en Desktop", activate=True)
            desktop = build_production_bridge(data_root=probe.data_root, conversation_id=foreign.conversation_id)
            desktop_mux = BridgeMultiplexer(
                desktop.engine_factory,
                lambda _event: None,
                initial_conversation_id=desktop.initial_conversation_id,
                **desktop.ports,
            )
            try:
                desktop_mux.handle({"type": "hello"})
                app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
                async with app.run_test(size=(120, 36)) as pilot:
                    state = app.conversations
                    await _wait_until(pilot, lambda: state.may_send)
                    original = state.active
                    self.assertEqual(app.shell.active, "home")
                    await self.open_picker(app, pilot)
                    await self.select(app, pilot, foreign.conversation_id)
                    await _wait_until(pilot, lambda: foreign.conversation_id in state.locked)
                    self.assertEqual(state.active, original)
                    self.assertIn("otra instancia", state.locked[foreign.conversation_id])
                    self.assertTrue(app.screen.query_one("#conversation-delete", Button).disabled)
                    self.assertEqual(desktop_mux.active_conversation_id, foreign.conversation_id)
                    await pilot.press("escape")

                    await submit(app, pilot, "/new")
                    await _wait_until(pilot, lambda: state.may_send and state.active != original)
                    created = state.active
                    await submit(app, pilot, "/sessions")
                    await _wait_until(pilot, lambda: isinstance(app.screen, ConversationsModal) and state.catalog_ready)
                    rows = app.screen.query_one(ConversationList)
                    rows.highlighted = rows.get_option_index(created)
                    await pilot.press("f2")
                    await self.type_confirmation(app, pilot, "Titulo [literal]")
                    await _wait_until(pilot, lambda: state.catalog_ready and not state.pending)
                    self.assertEqual(catalog.get(created).title, "Titulo [literal]")

                    await self.select(app, pilot, original)
                    await _wait_until(pilot, lambda: state.may_send and state.active == original)
                    await self.open_picker(app, pilot)
                    rows = app.screen.query_one(ConversationList)
                    rows.highlighted = rows.get_option_index(created)
                    await pilot.click("#conversation-archive")
                    await self.type_confirmation(app, pilot, "archivar otra")
                    self.assertIsInstance(app.screen, ConversationInput)
                    self.assertIsNone(catalog.get(created).archived_at)
                    await self.type_confirmation(app, pilot, f"archivar {created}")
                    await _wait_until(pilot, lambda: state.rows[created].archived and not state.pending)
                    await pilot.click("#conversation-archived")
                    await pilot.click("#conversation-archive")
                    await self.type_confirmation(app, pilot, f"restaurar {created}")
                    await _wait_until(pilot, lambda: not state.rows[created].archived and not state.pending)

                    await pilot.click("#conversation-active")
                    rows.highlighted = rows.get_option_index(created)
                    await pilot.press("shift+delete")
                    await self.type_confirmation(app, pilot, f"borrar {created}")
                    await _wait_until(pilot, lambda: state.catalog_ready and created not in state.rows)
                    with self.assertRaises(ConversationNotFoundError):
                        catalog.get(created)
                    self.assertEqual(desktop_mux.active_conversation_id, foreign.conversation_id)
                    desktop_mux.close()
                    desktop_mux.wait()
                    await self.select(app, pilot, foreign.conversation_id)
                    await _wait_until(pilot, lambda: state.may_send and state.active == foreign.conversation_id)
                    self.assertNotIn(foreign.conversation_id, state.locked)
            finally:
                desktop_mux.close()
                desktop_mux.wait()

    async def test_reopen_pages_markdown_and_scopes_effort_and_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "history") as probe:
            catalog = ConversationCatalog(ConversationScopeStore(probe.data_root))
            catalog.create("older", title="Historial")
            # Seed the same private transcript that production writes during a turn.
            seeded = probe.make_engine("older")
            transcript = seeded.session.transcript
            assert transcript is not None
            transcript.append_many({"role": "assistant", "content": f"**mensaje {index}**"} for index in range(35))
            seeded.close()
            app = TerminalFaceApp(bridge=probe.client, conversation_startup=True, conversation="older")
            async with app.run_test(size=(100, 28)) as pilot:
                state = app.conversations
                await _wait_until(pilot, lambda: state.may_send and state.active == "older" and state.mode == "auto")
                self.assertEqual(len(chat_texts(app)), 30)
                self.assertIn("**mensaje 5**", chat_texts(app))
                await pilot.click("#history-older")
                await _wait_until(pilot, lambda: state.may_send and state.before is None)
                self.assertEqual(chat_texts(app), [f"**mensaje {index}**" for index in range(35)])

                await pilot.press("ctrl+e")
                await _wait_until(pilot, lambda: state.effort == "high")
                chips = app.query_one(ChipBar)
                self.assertIn("esfuerzo high", [chip.label for chip in chips.chips])
                chips.focus()
                await _wait_until(pilot, lambda: chips.has_focus)
                await pilot.press("home", "right", "right", "enter")
                await _wait_until(pilot, lambda: isinstance(app.screen, ConversationModeModal))
                options = app.screen.query_one(OptionList)
                options.highlighted = options.get_option_index("revision")
                options.focus()
                await pilot.press("enter")
                await _wait_until(pilot, lambda: state.mode == "revision")
                self.assertIn("modo revision", [chip.label for chip in chips.chips])

                await submit(app, pilot, "/new")
                await _wait_until(pilot, lambda: state.may_send and state.active != "older")
                self.assertEqual((state.mode, state.effort), ("auto", "medium"))
                self.assertEqual(chat_texts(app), [])
                await self.open_picker(app, pilot)
                await self.select(app, pilot, "older")
                await _wait_until(pilot, lambda: state.may_send and state.active == "older")
                self.assertEqual((state.mode, state.effort), ("revision", "high"))
            client = TerminalBridgeClient(production_multiplexer_factory(data_root=probe.data_root))
            reopened = TerminalFaceApp(bridge=client, conversation_startup=True)
            async with reopened.run_test(size=(80, 24)) as pilot:
                state = reopened.conversations
                await _wait_until(pilot, lambda: state.may_send)
                self.assertEqual((state.active, state.mode, state.effort), ("older", "revision", "high"))
                reopened.shell.select("chat")
                self.assertIn("**mensaje 34**", chat_texts(reopened))

    async def test_switch_during_turn_leaves_turn_and_queue_in_original(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            EngineProbe(Path(temporary) / "busy", gate_first=True, response_text="respuesta del original") as probe,
        ):
            catalog = ConversationCatalog(ConversationScopeStore(probe.data_root))
            catalog.create("other", title="Otra conversacion")
            app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
            async with app.run_test(size=(80, 24)) as pilot:
                state = app.conversations
                await _wait_until(pilot, lambda: state.may_send)
                original = state.active
                try:
                    app.shell.select("chat")
                    await submit(app, pilot, "Hola original")
                    await _wait_until(pilot, probe.entered.is_set)
                    await self.open_picker(app, pilot)
                    await self.select(app, pilot, "other")
                    self.assertEqual(state.active, original)
                    self.assertTrue(app._busy)
                    await pilot.press("escape")
                    await submit(app, pilot, "Hola en cola")
                    self.assertEqual(app._queued_turn, "Hola en cola")
                finally:
                    probe.release.set()
                await wait_assistant(app, pilot, "respuesta del original", count=2)
                await self.open_picker(app, pilot)
                await self.select(app, pilot, "other")
                await _wait_until(pilot, lambda: state.may_send and state.active == "other")
                self.assertEqual(chat_texts(app), [])
