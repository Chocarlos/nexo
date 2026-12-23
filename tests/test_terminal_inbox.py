"""Flujos de Bandeja con Pilot y el bridge real."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from textual.widgets import Button, Input, OptionList, Static

from nexo.bridge import protocol
from nexo.llm_providers.base import ToolCall
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory
from nexo.terminal.screens.inbox import InboxSection, InboxStrictModal
from nexo.terminal.screens.permissions import PermissionDialog, ToolDialog
from nexo.terminal.widgets.diff_view import DiffView
from tests.terminal_bridge_harness import EngineProbe, submit, wait_ready
from tests.terminal_contrast_utils import measure, visible_region
from tests.test_headless_turn import DIFF, EDIT_OBJECTIVE
from tests.test_terminal_bridge_approvals import CONV, _event, _FakeBridge, _requests, _row
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


class InboxTests(PilotTestCase):
    async def test_pilot_aprueba_job_desde_bandeja_con_bridge_real(self) -> None:
        call = ToolCall(id="s9-edit", name="apply_file_diff", arguments=json.dumps({"path": "calc.py", "diff": DIFF}))
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory), scripts=((call,), ())) as probe:
            app = probe.app
            target = probe.project / "calc.py"
            original = target.read_text(encoding="utf-8")
            async with app.run_test(size=(120, 36)) as pilot:
                await wait_ready(app, pilot)
                await submit(app, pilot, EDIT_OBJECTIVE)
                await _wait_until(pilot, lambda: bool(probe.turn_events(protocol.EVT_APPROVAL)) and not app._busy)
                await pilot.press("f3")
                await _wait_until(pilot, lambda: bool(probe.events.of(protocol.EVT_APPROVAL_GET)))
                inbox = app.query_one(InboxSection)
                await _wait_until(pilot, lambda: not inbox.query_one("#inbox-approve", Button).disabled)
                self.assertEqual(target.read_text(encoding="utf-8"), original)
                await pilot.click("#inbox-approve")
                await _wait_until(
                    pilot, lambda: any(visible_region(button) for button in app.screen.query("#confirm-accept"))
                )
                self.assertEqual(getattr(app.screen.focused, "id", None), "confirm-cancel")
                await pilot.click("#confirm-accept")
                await _wait_until(pilot, lambda: target.read_text(encoding="utf-8") != original)
                await _wait_until(pilot, lambda: inbox.query_one(OptionList).option_count == 0 and not app._busy)
                self.assertEqual(target.read_text(encoding="utf-8"), "def add(a, b):\n    return a + b\n")

    async def test_detalle_tardio_token_y_decision_doble(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        rows = [_row(), _row(id="jobs:other", job_id="job-2", created_at="2026-11-05T12:00:00+00:00")]
        async with app.run_test(size=(80, 24)) as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            await pilot.press("f3")
            for job_id, token, turn in (("job-1", "review A", "t3"), ("job-2", "review B", "t4")):
                bridge.emit(_event(job_id=job_id, turn_id=turn, confirm_strict=True, confirmation_token=token))
            request = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {"type": protocol.EVT_APPROVAL_LIST, "id": request["id"], "conversation_id": CONV, "items": rows}
            )
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approval.get")))
            first = _requests(bridge, "approval.get")[-1]
            inbox = app.query_one(InboxSection)
            await _wait_until(pilot, lambda: inbox.query_one(OptionList).option_count == 2)
            inbox.query_one(OptionList).focus()
            await pilot.press("down")
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.get")) >= 2)
            second = _requests(bridge, "approval.get")[-1]
            bridge.emit(
                {"type": protocol.EVT_APPROVAL_GET, "id": first["id"], "conversation_id": CONV, "item": rows[0]}
            )
            await pilot.pause()
            self.assertTrue(inbox.query_one("#inbox-approve", Button).disabled)
            bridge.emit(
                {"type": protocol.EVT_APPROVAL_GET, "id": second["id"], "conversation_id": CONV, "item": rows[1]}
            )
            await _wait_until(pilot, lambda: not inbox.query_one("#inbox-approve", Button).disabled)
            self.assertTrue(inbox.query_one(DiffView).diff)
            await pilot.press("a")
            await _wait_until(pilot, lambda: isinstance(app.screen, InboxStrictModal))
            field = app.screen.query_one("#strict-input", Input)
            field.value = "review A"
            await pilot.press("enter")
            self.assertIn("no coincide", str(app.screen.query_one("#strict-error", Static).renderable))
            self.assertEqual(_requests(bridge, "approve"), [])
            field.value = "review B"
            await pilot.press("enter")
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approve")))
            bridge.emit(_event(job_id="job-2", turn_id="t4", confirm_strict=True, confirmation_token="review B"))
            await pilot.press("a", "a")
            [approved] = _requests(bridge, "approve")
            self.assertEqual((approved["job_id"], approved["turn_id"], approved["token"]), ("job-2", "t4", "review B"))
            self.assertEqual(inbox.query_one(OptionList).option_count, 2)

            count = len(_requests(bridge, "approval.list"))
            bridge.emit({"type": protocol.EVT_RUNTIME_STATUS, "conversation_id": CONV, "status": "awaiting_approval"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.list")) > count)
            interim = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": protocol.EVT_APPROVAL_LIST,
                    "id": interim["id"],
                    "conversation_id": CONV,
                    "items": rows[:1],
                }
            )
            await pilot.pause()
            self.assertEqual(inbox.query_one(OptionList).option_count, 2)

            count = len(_requests(bridge, "approval.list"))
            bridge.emit({"type": protocol.EVT_TURN_START, "conversation_id": CONV, "turn_id": "t5"})
            bridge.emit({"type": protocol.EVT_TURN_END, "conversation_id": CONV, "turn_id": "t5", "status": "ok"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.list")) > count)
            confirmed = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": protocol.EVT_APPROVAL_LIST,
                    "id": confirmed["id"],
                    "conversation_id": CONV,
                    "items": rows[:1],
                }
            )
            await _wait_until(pilot, lambda: inbox.query_one(OptionList).option_count == 1)
            bridge.emit(_event(job_id="job-2", turn_id="t4", confirm_strict=True, confirmation_token="review B"))
            await pilot.pause()
            self.assertEqual(inbox.query_one(OptionList).option_count, 1)

    async def test_pendiente_durable_reaparece_tras_cerrar_y_abrir(self) -> None:
        call = ToolCall(
            id="s9-durable", name="apply_file_diff", arguments=json.dumps({"path": "calc.py", "diff": DIFF})
        )
        with tempfile.TemporaryDirectory() as directory, EngineProbe(Path(directory), scripts=((call,), ())) as probe:
            original = (probe.project / "calc.py").read_text(encoding="utf-8")
            async with probe.app.run_test() as pilot:
                await wait_ready(probe.app, pilot)
                await submit(probe.app, pilot, EDIT_OBJECTIVE)
                await _wait_until(pilot, lambda: bool(probe.turn_events(protocol.EVT_APPROVAL)) and not probe.app._busy)
                [pending] = probe.turn_events(protocol.EVT_APPROVAL)
            self.assertIsNotNone(probe.client)
            assert probe.client is not None
            probe.client.close()

            client = TerminalBridgeClient(production_multiplexer_factory(data_root=probe.data_root))
            app = TerminalFaceApp(bridge=client)
            try:
                async with app.run_test(size=(60, 20)) as pilot:
                    await wait_ready(app, pilot)
                    await pilot.press("f3")
                    inbox = app.query_one(InboxSection)
                    await _wait_until(pilot, lambda: not inbox.query_one("#inbox-reject", Button).disabled)
                    self.assertEqual(inbox.query_one(OptionList).option_count, 1)
                    self.assertTrue(any(row.job_id == pending["job_id"] for row in app._approval_tracker.pending()))
                    self.assertEqual((probe.project / "calc.py").read_text(encoding="utf-8"), original)
                    inbox.query_one(OptionList).focus()
                    await pilot.press("r")
                    await _wait_until(pilot, lambda: bool(app.screen.query("#confirm-accept")))
                    await _wait_until(pilot, lambda: app.screen.query_one("#confirm-cancel", Button).has_focus)
                    app.screen.query_one("#confirm-accept", Button).focus()
                    await _wait_until(pilot, lambda: app.screen.query_one("#confirm-accept", Button).has_focus)
                    await pilot.press("enter")
                    await _wait_until(pilot, lambda: inbox.query_one(OptionList).option_count == 0)
                    self.assertEqual((probe.project / "calc.py").read_text(encoding="utf-8"), original)
            finally:
                client.close()

    async def test_origen_tools_y_tipo_desconocido_no_son_accionables(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        rows = [
            _row(id="tools:other", source="tools", kind="tool", job_id=""),
            _row(id="jobs:unknown", kind="unknown", job_id="job-2", created_at="2026-11-05T12:00:00+00:00"),
        ]
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            await pilot.press("f3")
            request = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {"type": protocol.EVT_APPROVAL_LIST, "id": request["id"], "conversation_id": CONV, "items": rows}
            )
            inbox = app.query_one(InboxSection)
            for index, reason in enumerate(("superficie", "desconocido")):
                await _wait_until(pilot, lambda count=index + 1: len(_requests(bridge, "approval.get")) == count)
                request = _requests(bridge, "approval.get")[-1]
                bridge.emit(
                    {
                        "type": protocol.EVT_APPROVAL_GET,
                        "id": request["id"],
                        "conversation_id": CONV,
                        "item": rows[index],
                    }
                )
                await _wait_until(
                    pilot, lambda expected=reason: expected in str(inbox.query_one("#inbox-state", Static).renderable)
                )
                self.assertTrue(inbox.query_one("#inbox-approve", Button).disabled)
                self.assertTrue(inbox.query_one("#inbox-reject", Button).disabled)
                self.assertTrue(inbox.query_one("#inbox-open", Button).disabled)
                await pilot.press("a", "r", "down")
            self.assertEqual(_requests(bridge, "approve") + _requests(bridge, "reject"), [])

    async def test_bandeja_bloquea_decision_si_el_bridge_rechaza_el_lease(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            await submit(app, pilot, "/inbox")
            await _wait_until(pilot, lambda: app.shell.active == "inbox")
            self.assertEqual(_requests(bridge, "chat"), [])
            bridge.emit(_event())
            request = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": protocol.EVT_APPROVAL_LIST,
                    "id": request["id"],
                    "conversation_id": CONV,
                    "items": [_row()],
                }
            )
            await _wait_until(pilot, lambda: bool(_requests(bridge, "approval.get")))
            request = _requests(bridge, "approval.get")[-1]
            bridge.emit(
                {
                    "type": "error",
                    "id": request["id"],
                    "conversation_id": CONV,
                    "message": "La conversacion perdio el lease",
                }
            )
            inbox = app.query_one(InboxSection)
            await _wait_until(pilot, lambda: "lease" in str(inbox.query_one("#inbox-state", Static).renderable))
            await pilot.press("a", "r")
            self.assertTrue(inbox.query_one("#inbox-approve", Button).disabled)
            self.assertEqual(_requests(bridge, "approve") + _requests(bridge, "reject"), [])

    async def test_enriquecer_fila_durante_confirmacion_no_aborta_pero_si_cambia_diff_si(self) -> None:
        bridge = _FakeBridge()
        app = TerminalFaceApp(bridge=bridge)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            bridge.emit(_event())
            await pilot.press("f3")
            inbox = app.query_one(InboxSection)
            await _wait_until(pilot, lambda: not inbox.query_one("#inbox-reject", Button).disabled)

            inbox.query_one(OptionList).focus()
            await pilot.press("r")
            await _wait_until(pilot, lambda: bool(app.screen.query("#confirm-accept")))
            # Llega approval.list.result enriqueciendo la misma aprobacion con inbox_id/created_at.
            list_req = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": protocol.EVT_APPROVAL_LIST,
                    "id": list_req["id"],
                    "conversation_id": CONV,
                    "items": [_row()],
                }
            )
            await _wait_until(pilot, lambda: bool(inbox._rows.get("jobs:abc")))
            app.screen.query_one("#confirm-accept", Button).press()
            await _wait_until(pilot, lambda: bool(_requests(bridge, "reject")))
            self.assertEqual(len(_requests(bridge, "reject")), 1)

            count = len(_requests(bridge, "approval.list"))
            bridge.emit({"type": protocol.EVT_TURN_START, "conversation_id": CONV, "turn_id": "t3-done"})
            bridge.emit({"type": protocol.EVT_TURN_END, "conversation_id": CONV, "turn_id": "t3-done", "status": "ok"})
            await _wait_until(pilot, lambda: len(_requests(bridge, "approval.list")) > count)
            cleared = _requests(bridge, "approval.list")[-1]
            bridge.emit(
                {
                    "type": protocol.EVT_APPROVAL_LIST,
                    "id": cleared["id"],
                    "conversation_id": CONV,
                    "items": [],
                }
            )
            await _wait_until(pilot, lambda: not app._busy and inbox.query_one(OptionList).option_count == 0)

            # Si cambia el diff/turno mientras el modal esta abierto, debe abortar sin decidir.
            bridge.emit(_event(turn_id="t4", diff="@@ -1 +1 @@\n-a\n+c"))
            await _wait_until(pilot, lambda: not inbox.query_one("#inbox-reject", Button).disabled)
            inbox.query_one(OptionList).focus()
            await pilot.press("r")
            await _wait_until(pilot, lambda: bool(app.screen.query("#confirm-accept")))
            bridge.emit(_event(turn_id="t5", diff="@@ -1 +1 @@\n-a\n+PELIGRO"))
            await _wait_until(
                pilot,
                lambda: getattr(app._approval_tracker.get("jobs:cli-default:job-1"), "turn_id", "") == "t5",
            )
            app.screen.query_one("#confirm-accept", Button).press()
            await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
            self.assertEqual(len(_requests(bridge, "reject")), 1)

    async def test_matriz_visual(self) -> None:
        destination = os.getenv("NEXO_TUI_S9_EVIDENCE")
        theme = os.getenv("NEXO_THEME", "dark")

        def capture(app, label, width, selectors):
            for selector in selectors:
                widget = app.screen.query_one(selector)
                self.assertTrue(visible_region(widget), (label, width, selector, widget.region))
                samples = measure(widget)
                self.assertTrue(samples, (label, width, selector))
                self.assertTrue(
                    all(sample["ratio"] >= sample["threshold"] for sample in samples), (label, width, selector, samples)
                )
            if destination:
                path = Path(destination) / f"{label}-{theme}-{width}.svg"
                svg = app.export_screenshot(title=f"Nexo TUI - {label}")
                path.write_text("\n".join(line.rstrip() for line in svg.splitlines()) + "\n", encoding="utf-8")

        async def run_size(width: int, height: int) -> None:
            bridge = _FakeBridge()
            app = TerminalFaceApp(bridge=bridge)
            async with app.run_test(size=(width, height)) as pilot:
                await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
                await pilot.press("f3")
                bridge.emit(_event())
                row = _row()
                request = _requests(bridge, "approval.list")[-1]
                bridge.emit(
                    {
                        "type": protocol.EVT_APPROVAL_LIST,
                        "id": request["id"],
                        "conversation_id": CONV,
                        "items": [row],
                    }
                )
                await _wait_until(pilot, lambda: bool(_requests(bridge, "approval.get")))
                request = _requests(bridge, "approval.get")[-1]
                bridge.emit(
                    {
                        "type": protocol.EVT_APPROVAL_GET,
                        "id": request["id"],
                        "conversation_id": CONV,
                        "item": row,
                    }
                )
                inbox = app.query_one(InboxSection)
                await _wait_until(pilot, lambda: not inbox.query_one("#inbox-approve", Button).disabled)
                await pilot.pause()
                capture(app, "bandeja", width, ("#inbox-title", "#inbox-list", "#inbox-summary", "#inbox-approve"))

                app.push_screen(PermissionDialog(CONV, "ask"))
                await _wait_until(pilot, lambda: bool(app.screen.query("#s9-mode")))
                await pilot.pause()
                capture(app, "permisos", width, (".s9-dialog-title", "#s9-consequences", "#s9-close"))
                await pilot.press("escape")

                app.push_screen(ToolDialog(CONV, protocol.REQ_WORKING_DIRECTORY_ADD))
                await _wait_until(pilot, lambda: bool(app.screen.query("#s9-path")))
                await pilot.pause()
                capture(app, "carpeta", width, (".s9-dialog-title", "#s9-status", "#s9-close"))
                await pilot.press("escape")

        for width, height in ((120, 36), (80, 24), (60, 20)):
            with self.subTest(width=width, theme=theme):
                await run_size(width, height)
