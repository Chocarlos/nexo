"""Aislamiento de eventos y foco en TUI Textual para malla P8 entre conversaciones."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nexo.bridge import protocol
from nexo.terminal.bridge_mode import BridgeTurnsMixin, TerminalBridgeEvent
from nexo.terminal.palette import command_entries
from nexo.terminal.widgets.composer import Composer
from tests.terminal_bridge_harness import EngineProbe, assistant_texts, submit, wait_assistant, wait_ready
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


class _DirectBridgeTurnsHarness(BridgeTurnsMixin):
    def __init__(self, active_id: str) -> None:
        self._bridge = SimpleNamespace(active_conversation_id=active_id)
        self._bridge_turn_id = "t-active"
        self._bridge_draft_seq = 0
        self._bridge_final_text = ""
        self._bridge_chat_pending = False
        self._attachment_send = None
        self.shell = SimpleNamespace(chat=MagicMock())
        self.errors: list[tuple[str, str]] = []
        self.notifications: list[str] = []

    def _handle_bridge_approval_event(self, _event: dict) -> bool:
        return False

    def _bridge_error(self, turn_id: str, message: str) -> None:
        self.errors.append((turn_id, message))

    def notify(self, message: str, **_kwargs) -> None:
        self.notifications.append(message)


def test_bridge_turns_mixin_filtra_eventos_de_otra_conversacion() -> None:
    harness = _DirectBridgeTurnsHarness("conv-principal")
    for etype in (protocol.EVT_TURN_START, protocol.EVT_TOKEN, protocol.EVT_ERROR, protocol.EVT_TURN_END):
        harness.on_terminal_bridge_event(
            TerminalBridgeEvent(
                {
                    "type": etype,
                    "conversation_id": "conv-secundaria",
                    "turn_id": "t99",
                    "text": "leak",
                    "message": "err-leak",
                }
            )
        )
    assert harness._bridge_turn_id == "t-active"
    assert harness.errors == []
    harness.shell.chat.begin_trace.assert_not_called()


class TerminalIntercomIsolationPilotTests(PilotTestCase):
    async def test_hilo_secundario_no_roba_foco_ni_contamina_scrollback_principal(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("nexo.skills.execution.select_builtin_skills", return_value=()),
            EngineProbe(
                Path(directory),
                response_text="RESPUESTA_PRINCIPAL",
                responses={"SECUNDARIO_OBJETIVO": "RESPUESTA_HILO_SECUNDARIO_AISLADO"},
                streaming=True,
            ) as probe,
        ):
            assert probe.client is not None
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                await _wait_until(pilot, lambda: bool(probe.app.shell.chat.controls.command_catalog))
                ids = {entry.id for entry in command_entries(probe.app)}
                assert "catalog:/thread" in ids

                started = probe.client._started
                assert started is not None
                mux = started.multiplexer
                root_id = mux.active_conversation_id

                await _wait_until(pilot, lambda: probe.app.conversations.catalog_ready)
                probe.app.conversations.open(root_id, navigate=True)
                await _wait_until(pilot, lambda: probe.app.conversations.active == root_id)

                editor = probe.app.query_one("#prompt", Composer)
                editor.text = '/thread spawn --title "Fondo P8" --effort high SECUNDARIO_OBJETIVO'
                editor.focus()
                editor.move_cursor((0, len(editor.text)))
                await pilot.pause()
                await pilot.press("enter")
                try:
                    await _wait_until(
                        pilot, lambda: any(row.title == "Fondo P8" for row in probe.app.conversations.rows.values())
                    )
                except AssertionError as exc:
                    raise AssertionError(
                        f"Filas: {probe.app.conversations.rows}; chat: {assistant_texts(probe.app)}"
                    ) from exc
                child = next(row for row in probe.app.conversations.rows.values() if row.title == "Fondo P8")
                child_id = child.id
                assert child.effort == "high"
                assert probe.app.conversations.active == root_id
                assert mux.active_conversation_id == root_id

                try:
                    await _wait_until(
                        pilot,
                        lambda: any(
                            "RESPUESTA_HILO_SECUNDARIO_AISLADO" in item.payload.get("text", "")
                            for item in mux.intercom.bus.read_inbox(root_id)
                        ),
                    )
                except AssertionError as exc:
                    inbox = mux.intercom.bus.read_inbox(child_id, include_processed=True)
                    raise AssertionError(
                        f"Encargos del hijo: {[(item.kind, item.dispatch_claimed, item.processed) for item in inbox]}. "
                        f"Llamadas al proveedor: {len(probe.calls)}. Turnos: {probe.turn_events(protocol.EVT_TURN_END)}"
                    ) from exc
                assert mux.active_conversation_id == root_id
                assert probe.app.conversations.active == root_id

                # Enviar un turno real en la conversacion principal y comprobar scrollback aislado.
                await submit(probe.app, pilot, "Hola principal")
                await wait_assistant(probe.app, pilot, "RESPUESTA_PRINCIPAL", timeout=20.0)
                rendered_all = "\n".join(assistant_texts(probe.app))
                assert "RESPUESTA_PRINCIPAL" in rendered_all
                assert "RESPUESTA_HILO_SECUNDARIO_AISLADO" not in rendered_all

                probe.app.conversations.open(child_id, navigate=True)
                await _wait_until(pilot, lambda: probe.app.conversations.active == child_id)
                await wait_assistant(probe.app, pilot, "RESPUESTA_HILO_SECUNDARIO_AISLADO", timeout=20.0)
