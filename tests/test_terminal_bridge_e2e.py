"""Sondas de la TUI por el bridge con engine real."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from nexo.bridge import protocol
from nexo.llm_providers.base import ToolCall
from nexo.terminal.widgets.approval_inline import InlineApprovalCard
from nexo.terminal.widgets.completion_popup import CompletionPopup
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from tests.terminal_bridge_harness import (
    EngineProbe,
    assistant_texts,
    submit,
    wait_assistant,
    wait_ready,
)
from tests.test_headless_turn import DIFF, EDIT_OBJECTIVE
from tests.test_terminal_face_app import _rendered_text, _wait_until
from tests.textual_pilot_utils import PilotTestCase

READ = {"action_type": "read_file", "args": {"path": "calc.py"}}
CLOSE = {"action_type": "close_job", "args": {"final_result": "add devuelve a - b."}}
APPROVAL = {"action_type": "request_approval", "args": {"reason": "Decision de la sonda"}}
OBJECTIVE = "Explica la funcion add de calc.py"


class TerminalBridgeE2ETests(PilotTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()
        await super().asyncTearDown()

    def probe(self, label: str, **options: Any) -> EngineProbe:
        return EngineProbe(self.tmp_path / label, **options)

    async def test_ask_aprueba_desde_tarjeta_y_aplica_el_diff_una_vez(self) -> None:
        call = ToolCall(id="edit-1", name="apply_file_diff", arguments=json.dumps({"path": "calc.py", "diff": DIFF}))
        with self.probe("ask", scripts=((call,), ())) as probe:
            target = probe.project / "calc.py"
            original = target.read_text(encoding="utf-8")
            async with probe.app.run_test(size=(60, 20)) as pilot:
                await wait_ready(probe.app, pilot)
                self.assertEqual(probe.engine.conversation_scope.permission_mode.value, "ask")
                await submit(probe.app, pilot, EDIT_OBJECTIVE)
                await _wait_until(
                    pilot,
                    lambda: (
                        not probe.app._busy
                        and len(probe.app.query(InlineApprovalCard)) == 1
                        and bool(probe.turn_events(protocol.EVT_TURN_OUTCOME))
                    ),
                )
                self.assertEqual(target.read_text(encoding="utf-8"), original)
                [approval] = probe.turn_events(protocol.EVT_APPROVAL)
                job_id = approval["job_id"]
                self.assertEqual(probe.engine.agent_runtime.get_job(job_id).status, "awaiting_approval")
                self.assertEqual(probe.turn_events(protocol.EVT_TURN_END)[0]["status"], "awaiting_approval")
                self.assertEqual(probe.turn_events(protocol.EVT_TURN_OUTCOME)[0]["outcome"], "needs_input")
                calls_before = len(probe.calls)

                card = probe.app.query_one(InlineApprovalCard)
                card.focus()
                await pilot.press("a")
                await _wait_until(
                    pilot,
                    lambda: (
                        not probe.app._busy
                        and not list(probe.app.query(InlineApprovalCard))
                        and len(probe.turn_events(protocol.EVT_TURN_OUTCOME)) == 2
                    ),
                )
                self.assertEqual(target.read_text(encoding="utf-8"), "def add(a, b):\n    return a + b\n")
                self.assertEqual(probe.engine.agent_runtime.get_job(job_id).status, "completed")
                self.assertEqual(
                    [e["status"] for e in probe.turn_events(protocol.EVT_TURN_END)], ["awaiting_approval", "ok"]
                )
                self.assertEqual(probe.turn_events(protocol.EVT_TURN_OUTCOME)[-1]["outcome"], "ok")
                self.assertEqual(len(probe.calls), calls_before)

    async def test_chat_normal_sin_duplicados_y_prompt_libre(self) -> None:
        with self.probe("chat", response_text="respuesta unica") as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                await submit(probe.app, pilot, "hola")
                await wait_assistant(probe.app, pilot, "respuesta unica")
                self.assertEqual(assistant_texts(probe.app).count("respuesta unica"), 1)
                self.assertFalse(probe.app._busy)
                self.assertEqual(probe.app.focused.id, "prompt")
                self.assertEqual(len(probe.calls_containing("hola")), 2)  # paso del loop + llamada final con streaming
                self.assertEqual([event["status"] for event in probe.turn_events(protocol.EVT_TURN_END)], ["ok"])
                self.assertEqual(len(probe.turn_events(protocol.EVT_TURN_START)), 1)
                probe.report("chat")

    async def test_streaming_borrador_y_respuesta_autoritativa(self) -> None:
        # Respuesta directa: el loop de tools la re-pregunta sin tools con
        # streaming=True (llamada final del loop), asi que el borrador en vivo
        # aparece tambien en el camino natural del engine, sin seams.
        with self.probe(
            "stream",
            response_text="respuesta autoritativa",
            streaming=True,
            pause_stream=True,
        ) as probe:
            try:
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    await wait_ready(probe.app, pilot)
                    await submit(probe.app, pilot, "transmite")
                    try:
                        await _wait_until(
                            pilot,
                            lambda: (
                                probe.streamed.is_set()
                                and probe.app._draft_widget is not None
                                and probe.app._draft_text == "respuesta autoritativa"
                            ),
                        )
                    except AssertionError as error:
                        state = {
                            "calls": probe.calls,
                            "streamed": probe.streamed.is_set(),
                            "busy": probe.app._busy,
                            "draft": probe.app._draft_text,
                            "pending": list(probe.app._pending_tokens),
                            "messages": assistant_texts(probe.app),
                            "events": probe.events.items[-12:],
                        }
                        raise AssertionError(json.dumps(state, ensure_ascii=True, default=str)) from error
                    draft = probe.app.query_one(".draft", MarkdownMessage)
                    self.assertIn("draft", draft.classes)
                    probe.stream_release.set()
                    await wait_assistant(probe.app, pilot, "respuesta autoritativa")
                    self.assertIsNone(probe.app._draft_widget)
                    self.assertIs(probe.app.query_one(MarkdownMessage), draft)
                    self.assertEqual(probe.app._draft_text, "")
                    self.assertEqual(assistant_texts(probe.app).count("respuesta autoritativa"), 1)
                    self.assertEqual(
                        "".join(event["text"] for event in probe.turn_events(protocol.EVT_TOKEN)),
                        "respuesta autoritativa",
                    )
                    probe.report("stream")
            finally:
                probe.stream_release.set()

    async def test_cancelacion_esc_ctrl_c_y_comando_con_turno_posterior(self) -> None:
        for control in ("escape", "ctrl+c", "command"):
            label = control
            with self.probe(
                label,
                gate_first=True,
                responses={"segundo": "segundo ok"},
            ) as probe:
                try:
                    with patch("nexo.terminal.turn_control.ESCAPE_CONFIRM_SECONDS", 60.0):
                        async with probe.app.run_test(size=(120, 36)) as pilot:
                            await wait_ready(probe.app, pilot)
                            await submit(probe.app, pilot, "trabaja")
                            await _wait_until(
                                pilot,
                                lambda: probe.entered.is_set() and probe.app._busy and bool(probe.app._bridge_turn_id),
                            )
                            editor = probe.app.query_one(Composer)
                            if control == "escape":
                                popup = probe.app.query_one(CompletionPopup)
                                await pilot.press("at", "c")
                                await _wait_until(pilot, lambda popup=popup: popup.display)
                                await pilot.press("escape")
                                self.assertFalse(popup.display)
                                self.assertGreater(probe.app._stop_armed_until, 0)
                                self.assertTrue(probe.app._busy)
                                self.assertFalse(probe.app._stop_requested)
                                await pilot.press("escape")
                            elif control == "ctrl+c":
                                editor.text = "borrador"
                                editor.selection = type(editor.selection)((0, 0), (0, 8))
                                await pilot.press("ctrl+c")
                                self.assertEqual(probe.app.clipboard, "borrador")
                                self.assertFalse(probe.app._stop_requested)
                                editor.move_cursor((0, 8))
                                # Un solo Ctrl+C sin seleccion detiene. El flag _stop_requested
                                # puede resetearse antes de muestrearlo: al cancelar,
                                # el turno termina y _set_busy(False) lo limpia. Lo
                                # determinista es que NO salta el modal de salida y
                                # que el turno acaba detenido sin soltar el gate del
                                # provider (release solo ocurre en el finally).
                                await pilot.press("ctrl+c")
                                self.assertEqual(len(probe.app.screen_stack), 1, label)
                            else:
                                await submit(probe.app, pilot, "/cancel")
                            await wait_assistant(probe.app, pilot, "(turno detenido)")
                            self.assertTrue(probe.app.is_running)
                            self.assertIsNone(probe.app._queued_turn)
                            await submit(probe.app, pilot, "segundo")
                            try:
                                await wait_assistant(probe.app, pilot, "segundo ok")
                            except AssertionError as error:
                                state = {
                                    "case": label,
                                    "calls": probe.calls,
                                    "events": probe.events.items[-12:],
                                    "stop": probe.app._stop_requested,
                                }
                                raise AssertionError(json.dumps(state, ensure_ascii=True, default=str)) from error
                            # Turno cancelado: 1 llamada (la cancelada). Turno
                            # completado: 2 (paso del loop + final con streaming).
                            self.assertEqual(len(probe.calls_containing("trabaja")), 1)
                            self.assertEqual(len(probe.calls_containing("segundo")), 2)
                            self.assertEqual(
                                [event["status"] for event in probe.turn_events(protocol.EVT_TURN_END)],
                                ["cancelled", "ok"],
                            )
                            probe.report(label)
                finally:
                    probe.release.set()

    async def test_segundo_mensaje_usa_un_slot_sin_ejecucion_paralela(self) -> None:
        with self.probe(
            "queue",
            gate_first=True,
            responses={"uno": "respuesta uno", "dos": "respuesta dos"},
        ) as probe:
            try:
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    await wait_ready(probe.app, pilot)
                    await submit(probe.app, pilot, "uno")
                    await _wait_until(pilot, lambda: probe.entered.is_set() and probe.app._busy)
                    await submit(probe.app, pilot, "dos")
                    await _wait_until(pilot, lambda: probe.app._queued_turn == "dos")
                    prompt = probe.app.query_one("#prompt", Composer)
                    await submit(probe.app, pilot, "tres")
                    self.assertEqual(prompt.text, "tres")
                    self.assertEqual(probe.app._queued_turn, "dos")
                    self.assertEqual(len(probe.calls), 1)
                    probe.release.set()
                    await wait_assistant(probe.app, pilot, "respuesta dos")
                    # 4 llamadas: cada turno es paso del loop + final con streaming.
                    self.assertEqual(len(probe.calls), 4)
                    self.assertEqual(probe.calls[0], "uno")
                    self.assertEqual(probe.calls[2], "dos")
                    self.assertEqual(probe.max_active_calls, 1)
                    self.assertEqual(assistant_texts(probe.app)[-2:], ["respuesta uno", "respuesta dos"])
                    ends = probe.turn_events(protocol.EVT_TURN_END)
                    self.assertEqual([event["status"] for event in ends], ["ok", "ok"])
                    probe.report("queue")
            finally:
                probe.release.set()

    async def test_mission_new_completa_y_actualiza_jobs_en_bridge(self) -> None:
        with self.probe("mission", actions=[READ, CLOSE]) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                await submit(probe.app, pilot, f"/mission new {OBJECTIVE}")
                await wait_assistant(probe.app, pilot, "Mision creada:")
                self.assertEqual(len(probe.engine.agent_runtime.list_jobs()), 1)
                await _wait_until(
                    pilot,
                    lambda: probe.engine.agent_runtime.list_jobs()[0].status == "completed",
                )
                # /mission new crea un job de fondo; Actividad sustituye su tarjeta.
                probe.app.query_one("#nav-activity").focus()
                await pilot.press("enter")
                await _wait_until(pilot, lambda: bool(probe.app.query("#activity-rail-list")))
                rail = probe.app.query_one("#activity-rail-list")
                rail.focus()
                await pilot.press("home", "down", "enter")
                await _wait_until(
                    pilot,
                    lambda: (
                        OBJECTIVE in _rendered_text(probe.app.query_one("#activity-detail-body").renderable)
                        and "completed" in _rendered_text(probe.app.query_one("#activity-detail-body").renderable)
                    ),
                )
                assert probe.client is not None and probe.client._started is not None
                conductor = probe.client._started.multiplexer._sessions["cli-default"]._mission_conductor
                self.assertIsNotNone(conductor)
                probe.report("mission")

    async def test_chat_rico_catalogo_archivos_markdown_pasos_y_herramienta(self) -> None:
        from nexo.terminal.widgets.chip_bar import ChipBar
        from nexo.terminal.widgets.tool_row import ToolRow
        from nexo.terminal.widgets.turn_steps import TurnSteps
        from tests.terminal_contrast_utils import measure
        from tests.test_terminal_face_app import _rendered_text

        call = ToolCall(id="read-1", name="read_file", arguments=json.dumps({"path": "calc.py"}))
        answer = "**Resultado real**\n\n- Consulta completa."
        with self.probe("rich-chat", scripts=((call,), ()), response_text=answer) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                prompt = probe.app.query_one("#prompt", Composer)
                popup = probe.app.query_one(CompletionPopup)
                prompt.focus()
                await pilot.press("slash", "h", "e", "l")
                await _wait_until(
                    pilot,
                    lambda: popup.selected is not None and popup.selected.value == "/help",
                    timeout=10,
                )
                self.assertTrue(probe.events.of("commands.catalog"))
                await pilot.press("tab")
                await _wait_until(pilot, lambda: prompt.text == "/help " and not popup.display)
                self.assertFalse(probe.turn_events("turn.start"))

                prompt.text = ""
                await pilot.press("at", "c", "a", "l")
                await _wait_until(
                    pilot,
                    lambda: popup.selected is not None and popup.selected.value == "@calc.py",
                )
                await pilot.press("tab")
                await _wait_until(pilot, lambda: prompt.text == "@calc.py " and not popup.display)

                await submit(probe.app, pilot, OBJECTIVE)
                await wait_assistant(probe.app, pilot, answer)
                await _wait_until(pilot, lambda: not probe.app._busy)
                row = next(row for row in probe.app.query(ToolRow) if "read_file" in _rendered_text(row.renderable))
                self.assertTrue(any(event.get("name") == "read_file" for event in probe.turn_events("tool.result")))
                self.assertEqual(row.status, "ok")
                self.assertTrue(row.has_detail)
                self.assertTrue(probe.turn_events("phase"))
                steps = probe.app.query_one(TurnSteps)
                self.assertTrue(steps.steps)
                self.assertFalse(steps.expanded)
                steps.focus()
                await pilot.press("enter")
                self.assertTrue(steps.expanded)
                message = probe.app.query_one(MarkdownMessage)
                self.assertEqual(message.text, answer)
                self.assertEqual(assistant_texts(probe.app), [answer])

                import os

                evidence = os.environ.get("NEXO_CHAT_EVIDENCE")
                theme = os.environ.get("NEXO_THEME", "dark")
                chips = probe.app.query_one(ChipBar)
                for width, height in ((120, 36), (80, 24), (60, 20)):
                    await pilot.resize_terminal(width, height)
                    await _wait_until(pilot, lambda width=width: probe.app.size.width == width)
                    await pilot.pause()
                    self.assertGreaterEqual(prompt.region.y, 0)
                    self.assertLessEqual(prompt.region.bottom, height)
                    self.assertGreaterEqual(chips.region.height, 1)
                    self.assertEqual(steps.compact, width < 84)
                    if width < 84:
                        self.assertFalse(steps.expanded)
                    samples = measure(chips)
                    self.assertTrue(samples)
                    self.assertTrue(all(s["ratio"] >= s["threshold"] for s in samples), samples)
                    if evidence:
                        steps.set_expanded(False)
                        prompt.focus()
                        probe.app.query_one("#chat").scroll_end(animate=False, force=True)
                        await pilot.pause()
                        data = probe.app.export_screenshot()
                        path = Path(evidence) / f"chat-{theme}-{width}.svg"
                        path.write_text("\n".join(line.rstrip() for line in data.splitlines()) + "\n", encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
