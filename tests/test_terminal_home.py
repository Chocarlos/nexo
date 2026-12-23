from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.widgets import Button

from nexo import terminal_face
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.screens.conversations import ConversationList, ConversationsModal
from nexo.terminal.screens.home import HomeSection
from tests.terminal_bridge_harness import EngineProbe, submit, wait_assistant
from tests.terminal_contrast_utils import measure, visible_region
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


@pytest.mark.parametrize("conversation,new", (("existing", False), (None, True)))
def test_launch_forwards_s16_conversation_arguments(conversation: str | None, new: bool) -> None:
    with (
        patch.object(terminal_face, "should_auto_launch_terminal_face", return_value=True),
        patch.object(terminal_face, "run_textual_face", return_value=0) as launch,
    ):
        assert terminal_face.run_terminal_face(conversation=conversation, new=new) == 0
    launch.assert_called_once_with(conversation=conversation, new=new)


class HomeTests(PilotTestCase):
    async def test_first_message_from_home_opens_fresh_conversation(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            EngineProbe(Path(temporary) / "home", response_text="respuesta en nueva") as probe,
        ):
            app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
            async with app.run_test(size=(80, 24)) as pilot:
                state = app.conversations
                await _wait_until(pilot, lambda: state.may_send)
                original = state.active
                self.assertEqual(app.shell.active, "home")
                self.assertGreater(app.query_one("#home-recents", ConversationList).option_count, 0)
                await submit(app, pilot, "Hola desde Inicio")
                await wait_assistant(app, pilot, "respuesta en nueva")
                self.assertNotEqual(state.active, original)
                self.assertEqual(app.shell.active, "chat")
                self.assertEqual(
                    [event["conversation_id"] for event in probe.turn_events("turn.start")],
                    [state.active],
                )

    async def test_malformed_catalog_disables_lifecycle_actions_until_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "catalog") as probe:
            app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
            async with app.run_test(size=(60, 20)) as pilot:
                state = app.conversations
                await _wait_until(pilot, lambda: state.may_send)
                await pilot.press("ctrl+o")
                await _wait_until(pilot, lambda: isinstance(app.screen, ConversationsModal) and state.catalog_ready)
                active = state.active
                app._post_bridge_event(
                    {
                        "type": "conversation.catalog",
                        "active_conversation_id": active,
                        "conversations": [{"conversation_id": active, "title": "Corrupto"}],
                    }
                )
                await _wait_until(pilot, lambda: not state.catalog_ready and bool(state.error))
                self.assertEqual(app.screen.query_one(ConversationList).option_count, 0)
                for control in (
                    "#conversation-create",
                    "#conversation-open",
                    "#conversation-archive",
                    "#conversation-delete",
                ):
                    self.assertTrue(app.screen.query_one(control, Button).disabled)
                self.assertEqual(state.active, active)
                await pilot.click("#conversation-refresh")
                await _wait_until(pilot, lambda: state.catalog_ready and not state.pending)
                self.assertGreater(app.screen.query_one(ConversationList).option_count, 0)


class HomeVisualProbe(PilotTestCase):
    __test__ = False

    async def test_home_and_picker_at_three_sizes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "visual") as probe:
            catalog = ConversationCatalog(ConversationScopeStore(probe.data_root))
            catalog.create("docs-example", title="Actualizar la guia")
            catalog.create("chat-example", title="Revisar los cambios")
            archived = catalog.create("archived-example", title="Conversacion anterior")
            catalog.archive(archived.conversation_id)
            app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: app.conversations.may_send)
                samples = []
                home = app.query_one(HomeSection)
                for width, height in ((120, 36), (80, 24), (60, 20)):
                    await pilot.resize_terminal(width, height)
                    await _wait_until(pilot, lambda: bool(visible_region(home.query_one("#home-new"))))
                    for selector in (
                        ".section-title",
                        "#home-new",
                        "#home-sessions",
                        "#home-recents",
                        "#home-missions",
                    ):
                        captured = measure(home.query_one(selector))
                        self.assertTrue(captured, selector)
                        samples.extend(captured)
                    self.capture(app, "inicio", width)
                    await pilot.press("ctrl+o")
                    await _wait_until(
                        pilot, lambda: isinstance(app.screen, ConversationsModal) and app.conversations.catalog_ready
                    )
                    for selector in (
                        "#conversation-list",
                        "#conversation-search",
                        "#conversation-create",
                        "#conversation-details",
                    ):
                        captured = measure(app.screen.query_one(selector))
                        self.assertTrue(captured, selector)
                        samples.extend(captured)
                    self.capture(app, "conversaciones", width)
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: app.shell.active == "home" and len(app.screen_stack) == 1)
                self.assertTrue(samples)
                self.assertFalse([sample for sample in samples if sample["ratio"] < sample["threshold"]])
                print(f"S7 contraste minimo: {min(sample['ratio'] for sample in samples):.2f}:1")

    @staticmethod
    def capture(app: TerminalFaceApp, screen: str, width: int) -> None:
        output = os.environ.get("NEXO_S7_CAPTURE_DIR")
        if output:
            theme = os.environ["NEXO_THEME"]
            path = Path(output) / f"{screen}-{theme}-{width}.svg"
            # Textual includes blank indent-only lines, which git diff --check rejects.
            svg = "\n".join(line.rstrip() for line in app.export_screenshot(title=f"Nexo · {screen}").splitlines())
            path.write_text(svg + "\n", encoding="utf-8")


@pytest.mark.parametrize("theme", ("dark", "light"))
def test_s7_contrast(theme: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "tests.test_terminal_home.HomeVisualProbe"],
        env={
            **{key: value for key, value in os.environ.items() if key != "NO_COLOR"},
            "NEXO_THEME": theme,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    print(result.stdout.strip())
