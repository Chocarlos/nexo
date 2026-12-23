from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from textual.widgets import OptionList, Static

from nexo.commands.proc_commands import background_process_manager
from nexo.terminal.screens.missions import MissionsSection
from nexo.terminal.screens.processes import MAX_LINE_CHARS, MAX_LOG_LINES, ProcessesPane
from tests.terminal_bridge_harness import EngineProbe
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


def start_process(probe: EngineProbe) -> tuple[Any, Any, Path]:
    engine = probe.engines[-1]
    gate = probe.project / "finish-s11"
    (probe.project / "s11_process.py").write_text(
        "from pathlib import Path\nimport time,sys\nsys.stdout.reconfigure(encoding='utf-8')\n"
        "print('[bold]literal[/bold]\\x1b[31m ANSI \\x9b2J',flush=True)\n"
        "while not Path('finish-s11').exists(): time.sleep(.01)\n"
        "print('fin acreditado',flush=True)\n",
        encoding="utf-8",
    )
    manager = background_process_manager(engine.shell_runner, engine.project_context.profile.data_dir)
    proc = manager.start("python s11_process.py")
    return manager, proc, gate


async def open_process(app: Any, pilot: Any, proc_id: str) -> ProcessesPane:
    app.shell.select("missions")
    pane = app.query_one(ProcessesPane)
    await pilot.click("#process-refresh")
    await _wait_until(pilot, lambda: any(r["id"] == proc_id for r in pane.rows))
    listing = pane.query_one("#process-list", OptionList)
    listing.highlighted = next(i for i, r in enumerate(pane.rows) if r["id"] == proc_id)
    assert pane.rows[listing.highlighted]["state"] == "running", pane.rows
    listing.focus()
    await pilot.press("enter")
    await _wait_until(pilot, lambda: bool(pane.stream_id))
    return pane


class ProcessesTests(PilotTestCase):
    async def test_real_logs_navigation_terminal_state_and_close_leave_no_listener(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "process") as probe:
            app = probe.app
            manager = None
            try:
                async with app.run_test(size=(120, 36)) as pilot:
                    await _wait_until(
                        pilot, lambda: app.conversations.may_send and bool(app.query_one(MissionsSection).scope)
                    )
                    manager, proc, gate = start_process(probe)
                    pane = await open_process(app, pilot, proc.proc_id)
                    await _wait_until(pilot, lambda: bool(manager.output._listeners))
                    manager.output.append(
                        proc.proc_id, "[red]en vivo[/red]\x1b]8;;https://example.invalid\x07link\x1b]8;;\x07\x9b2J"
                    )
                    await _wait_until(pilot, lambda: "en vivo" in "\n".join(pane.lines))
                    rendered = str(pane.query_one("#process-logs", Static).renderable)
                    self.assertIn("[red]en vivo[/red]", rendered)
                    self.assertNotIn("\x1b", rendered)
                    self.assertNotIn("\x9b", rendered)
                    # Salir y reentrar: ninguna suscripcion retenida ni recreada sola.
                    app.shell.select("chat")
                    await _wait_until(pilot, lambda: not manager.output._listeners and manager.output._worker is None)
                    self.assertFalse(pane.stream_id)
                    pane = await open_process(app, pilot, proc.proc_id)
                    await _wait_until(pilot, lambda: bool(manager.output._listeners))
                    gate.touch()
                    await _wait_until(pilot, lambda: proc.popen.poll() is not None and not pane.stream_id)
                    await _wait_until(pilot, lambda: not manager.output._listeners and manager.output._worker is None)
                    self.assertIn("fin acreditado", "\n".join(pane.lines))
                self.assertFalse(manager.output._listeners)
            finally:
                if manager:
                    manager.stop_all()

    async def test_close_before_ack_scope_change_and_tui_close(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "scope") as probe:
            app = probe.app
            manager = None
            try:
                async with app.run_test(size=(80, 24)) as pilot:
                    await _wait_until(
                        pilot, lambda: app.conversations.may_send and bool(app.query_one(MissionsSection).scope)
                    )
                    manager, proc, _ = start_process(probe)
                    pane = await open_process(app, pilot, proc.proc_id)
                    old = pane.scope
                    # Cerrar aunque el ACK siga en vuelo; la reserva del bridge es ordenada.
                    pane.close_log()
                    await _wait_until(pilot, lambda: not manager.output._listeners and manager.output._worker is None)
                    pane = await open_process(app, pilot, proc.proc_id)
                    await _wait_until(pilot, lambda: bool(manager.output._listeners))
                    app.conversations.create()
                    await _wait_until(
                        pilot,
                        lambda: pane.scope != old and not manager.output._listeners and not app.conversations.pending,
                    )
                    self.assertFalse(pane.stream_id)
                    app.conversations.open(old)
                    await _wait_until(pilot, lambda: app.conversations.may_send and pane.scope == old)
                    pane = await open_process(app, pilot, proc.proc_id)
                    await _wait_until(pilot, lambda: bool(manager.output._listeners))
                self.assertFalse(manager.output._listeners)
                self.assertIsNone(manager.output._worker)
            finally:
                if manager:
                    manager.stop_all()

    async def test_bounded_tail_replay_and_foreign_stream_are_inert(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "bound") as probe:
            app = probe.app
            async with app.run_test(size=(60, 20)) as pilot:
                await _wait_until(
                    pilot, lambda: app.conversations.may_send and bool(app.query_one(MissionsSection).scope)
                )
                pane = app.query_one(ProcessesPane)
                pane.stream_id = "s11"
                pane.stream_scope = pane.scope
                pane.selected = "proc-test"
                event = {
                    "type": "proc.output",
                    "conversation_id": pane.scope,
                    "stream_id": "s11",
                    "proc_id": "proc-test",
                    "sequence": 10,
                    "lines": ["x" * 5000] * 800,
                    "dropped": 3,
                    "state": "running",
                    "exit_code": None,
                }
                pane.receive_output(event)
                self.assertEqual(len(pane.lines), MAX_LOG_LINES)
                self.assertLessEqual(sum(map(len, pane.lines)), MAX_LOG_LINES * MAX_LINE_CHARS)
                before = list(pane.lines)
                pane.receive_output({**event, "sequence": 9, "lines": ["REPLAY"]})
                pane.receive_output({**event, "sequence": 11, "conversation_id": "foreign", "lines": ["FOREIGN"]})
                self.assertEqual(list(pane.lines), before)
                pane.receive_output({**event, "sequence": 12, "state": "unknown", "lines": []})
                self.assertFalse(pane.stream_id)
