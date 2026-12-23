"""Sondas del chat ante generaciones caducadas y resultados terminales."""

from unittest.mock import MagicMock

from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.bridge_client import TerminalBridgeClient
from nexo.terminal.bridge_mode import TerminalBridgeEvent
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from nexo.terminal.widgets.turn_steps import TurnSteps
from tests.test_terminal_face_app import _fake_engine, _wait_until
from tests.textual_pilot_utils import PilotTestCase


class ChatWidgetTests(PilotTestCase):
    async def test_proyecta_estados_del_turno_y_descarta_generaciones_tardias(self) -> None:
        bridge = MagicMock(spec=TerminalBridgeClient)
        bridge.active_conversation_id = "cli-default"
        app = TerminalFaceApp(_fake_engine(), bridge=bridge)
        async with app.run_test(size=(80, 24)) as pilot:
            for index, (end, outcome, tone) in enumerate(
                (
                    ("ok", "completed", "ok"),
                    ("error", "failed", "bad"),
                    ("ok", "blocked", "bad"),
                    ("awaiting_approval", "awaiting_approval", "pending"),
                ),
                1,
            ):
                app.submit_chat_text("objetivo")
                turn = f"test-{index}"

                def post(kind: str, *, turn_id: str = turn, **payload: object) -> None:
                    app.post_message(
                        TerminalBridgeEvent(
                            {
                                "type": kind,
                                "turn_id": turn_id,
                                "conversation_id": "cli-default",
                                **payload,
                            }
                        )
                    )

                post("turn.start")
                post("phase", stage="model", message="Generando respuesta", iteration=1)
                post("token", text="**parcial", draft_seq=0)
                post("draft.reset", draft_seq=1)
                post("token", text="tarde", draft_seq=0)
                post("token", text="**vigente", draft_seq=1)
                await _wait_until(pilot, lambda: app._draft_text == "**vigente")
                draft = app.query_one(".draft", MarkdownMessage)
                post("token", turn_id="ajeno", text="otro turno", draft_seq=2)
                post("turn.outcome", outcome=outcome, recovery_actions=[])
                post("message", text=f"**{outcome}**")
                post("token", text="tarde tras mensaje", draft_seq=1)
                post("turn.end", status=end)
                await _wait_until(pilot, lambda: not app._busy and not app.query(".draft"))
                self.assertEqual(draft.text, f"**{outcome}**")
                self.assertEqual(list(app.query(TurnSteps))[-1].steps[-1].status, tone)
                self.assertTrue(app.query("#approval-dock"))

    async def test_error_sin_id_del_catalogo_no_cierra_chat_pendiente(self) -> None:
        bridge = MagicMock(spec=TerminalBridgeClient)
        bridge.active_conversation_id = "cli-default"
        app = TerminalFaceApp(_fake_engine(), bridge=bridge)
        async with app.run_test() as pilot:
            app.post_message(TerminalBridgeEvent({"type": "ready"}))
            await pilot.press("slash", "h")
            await _wait_until(
                pilot,
                lambda: any(call.args[0] == "commands.list" for call in bridge.send.call_args_list),
            )
            app.submit_chat_text("consulta")
            self.assertTrue(app._bridge_chat_pending)
            app.post_message(
                TerminalBridgeEvent(
                    {
                        "type": "error",
                        "conversation_id": "cli-default",
                        "message": "Servicio de comandos no disponible",
                    }
                )
            )
            await pilot.pause()
            self.assertTrue(app._busy)
            self.assertTrue(app._bridge_chat_pending)
            for kind, fields in (
                ("turn.start", {}),
                ("message", {"text": "respuesta"}),
                ("turn.end", {"status": "ok"}),
            ):
                app.post_message(
                    TerminalBridgeEvent(
                        {
                            "type": kind,
                            "turn_id": "t1",
                            "conversation_id": "cli-default",
                            **fields,
                        }
                    )
                )
            await _wait_until(pilot, lambda: not app._busy)
