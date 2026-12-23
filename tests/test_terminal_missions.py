from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import Button, OptionList, Static

from nexo.bridge.mission_projection import MissionTracker
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.missions import MissionReportModal, MissionsSection, age
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from tests.terminal_bridge_harness import EngineProbe, submit
from tests.terminal_contrast_utils import measure, visible_region
from tests.test_bridge_missions import INTENT
from tests.test_terminal_face_app import _wait_until
from tests.test_terminal_mission_conductor import CLOSE, OBJECTIVE, READ
from tests.textual_pilot_utils import PilotTestCase


def seed_mission(probe: EngineProbe, status: str = "blocked") -> tuple[Any, Any]:
    engine = probe.engines[-1]
    scope = engine.conversation_scope.conversation_id
    tracker = MissionTracker(engine, scope, "s11-seed", lambda _: None)
    mission = engine.mission_controller.create_mission("Revisar calc.py [bold]literal[/bold]", INTENT)
    mission = replace(
        mission, status=status, final_summary="## Resultado\n[enlace](https://example.invalid) [bold]literal[/bold]"
    )
    engine.mission_controller.save(mission)
    tracker.finish()
    runtime = engine.agent_runtime
    job = runtime.create_job(
        kind="task",
        objective=OBJECTIVE,
        input_query=OBJECTIVE,
        artifacts={
            "mission_id": mission.mission_id,
            "max_decision_steps": 12,
            "subagent_results": [
                {"task_id": "s11-review", "role": "review", "status": "completed", "summary": "Lectura acreditada"}
            ],
        },
    )
    job = replace(job, status=status)
    runtime.job_store.save(job)
    return mission, job


async def open_catalog(app: Any, pilot: Any, mission_id: str) -> MissionsSection:
    app.shell.select("missions")
    section = app.query_one(MissionsSection)
    await _wait_until(pilot, lambda: any(r["mission_id"] == mission_id for r in section.rows))
    listing = section.query_one("#mission-list", OptionList)
    listing.highlighted = next(i for i, r in enumerate(section.rows) if r["mission_id"] == mission_id)
    listing.focus()
    await pilot.press("enter")
    await _wait_until(pilot, lambda: bool(section.selected) and "current" not in section.pending)
    return section


def test_age_invalid_and_budget_is_not_percentage() -> None:
    assert age("bad") == "fecha no disponible"


class MissionsTests(PilotTestCase):
    async def test_real_catalog_detail_report_subagents_and_confirmed_cancel(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
            EngineProbe(Path(temporary) / "catalog") as probe,
        ):
            app = probe.app
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(
                    pilot, lambda: app.conversations.may_send and bool(app.query_one(MissionsSection).scope)
                )
                mission, job = seed_mission(probe)
                section = await open_catalog(app, pilot, mission.mission_id)
                await _wait_until(
                    pilot,
                    lambda: "Lectura acreditada" in str(section.query_one("#mission-subagents", Static).renderable),
                )
                text = str(section.query_one("#mission-detail", Static).renderable)
                self.assertIn("Pasos completados", text)
                self.assertIn("presupuesto 12", text)
                self.assertNotIn("%", text)
                await pilot.click("#mission-report")
                await _wait_until(pilot, lambda: isinstance(app.screen, MissionReportModal))
                self.assertIn("[bold]literal[/bold]", app.screen.query_one(MarkdownMessage).text)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                await pilot.click("#mission-cancel")
                await _wait_until(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
                self.assertEqual(probe.engines[-1].agent_runtime.get_job(job.job_id).status, "blocked")
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1)
                self.assertFalse(probe.events.of("mission.cancel.result"))
                await pilot.click("#mission-cancel")
                await _wait_until(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
                section.refresh_catalog()
                await _wait_until(pilot, lambda: not section.pending)
                await pilot.click("#confirm-accept")
                await _wait_until(pilot, lambda: bool(probe.events.of("mission.cancel.result")))
                self.assertEqual(probe.engines[-1].agent_runtime.get_job(job.job_id).status, "cancelled")
                await _wait_until(
                    pilot,
                    lambda: (
                        section.rows[0]["status"] == "cancelled"
                        and section.current is not None
                        and section.current["status"] == "cancelled"
                    ),
                )
                self.assertTrue(section.query_one("#mission-cancel", Button).disabled)
                self.assertTrue(section.query_one("#mission-resume", Button).disabled)

    async def test_resume_after_new_engine_and_storage_restart(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
        ):
            root = Path(temporary)
            with EngineProbe(root / "first", actions=[READ, CLOSE]) as first:
                async with first.app.run_test(size=(80, 24)) as pilot:
                    await _wait_until(
                        pilot,
                        lambda: (
                            bool(first.engines)
                            and first.app.conversations.may_send
                            and bool(first.app.query_one(MissionsSection).scope)
                        ),
                    )
                    mission, job = seed_mission(first)
                    old_engine = first.engines[-1]
                    old_data, old_project = first.data_root, first.project
            second = EngineProbe(root / "second", actions=[READ, CLOSE])
            # Resume de un job bloqueado entra por el decisor reactivo; el
            # planner inicial consume actions, el decisor consume next_actions.
            second.response_text = json.dumps(
                {"status": "CONTINUE", "next_actions": [READ, CLOSE], "summary": "Lectura de calc.py"}
            )
            second.data_root, second.project = old_data, old_project
            with second:
                app = second.app
                async with app.run_test(size=(80, 24)) as pilot:
                    await _wait_until(
                        pilot,
                        lambda: (
                            bool(second.engines)
                            and app.conversations.may_send
                            and bool(app.query_one(MissionsSection).scope)
                        ),
                    )
                    self.assertIsNot(second.engines[-1], old_engine)
                    await open_catalog(app, pilot, mission.mission_id)
                    await pilot.click("#mission-resume")
                    await _wait_until(pilot, lambda: bool(second.events.of("mission.resume.result")), timeout=15)
                    await _wait_until(
                        pilot,
                        lambda: (
                            second.engines[-1].agent_runtime.get_job(job.job_id).status
                            in {"completed", "blocked", "failed", "cancelled"}
                        ),
                        timeout=15,
                    )
                    result = second.engines[-1].agent_runtime.get_job(job.job_id)
                    self.assertEqual(result.status, "completed", repr(result))
                    self.assertTrue(second.calls)
                    await _wait_until(pilot, lambda: app.query_one(MissionsSection).rows[0]["status"] == "completed")

    async def test_terminal_states_unknown_scope_and_no_context_polling(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
            EngineProbe(Path(temporary) / "states") as probe,
        ):
            app = probe.app
            async with app.run_test(size=(80, 24)) as pilot:
                await _wait_until(pilot, lambda: bool(probe.engines) and bool(app.query_one(MissionsSection).scope))
                mission, _ = seed_mission(probe)
                section = await open_catalog(app, pilot, mission.mission_id)
                await _wait_until(pilot, lambda: not section.pending and not section.processes.list_pending)
                for state, resume, cancel in (
                    ("completed", False, False),
                    ("failed", False, False),
                    ("cancelled", False, False),
                    ("awaiting_approval", False, True),
                    ("blocked", True, True),
                    ("unrecognized", False, False),
                ):
                    section.selected = {**section.rows[0], "status": state}
                    section.paint_detail()
                    self.assertEqual(not section.query_one("#mission-resume", Button).disabled, resume, state)
                    self.assertEqual(not section.query_one("#mission-cancel", Button).disabled, cancel, state)
                self.assertIn("acciones deshabilitadas", str(section.query_one("#mission-detail", Static).renderable))
                previous = section.current
                section.on_bridge_event(
                    {"type": "mission.snapshot", "conversation_id": "foreign", "mission": {"mission_id": "foreign"}}
                )
                self.assertIs(section.current, previous)
                with patch.object(app._bridge, "send", wraps=app._bridge.send) as send:
                    for _ in range(4):
                        app._maintain_terminal()
                    self.assertFalse(send.call_args_list)

    async def test_background_cancel_card_and_stop_notice(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            EngineProbe(Path(temporary) / "background", actions=[READ, CLOSE], gate_first=True) as probe,
        ):
            app = probe.app
            try:
                async with app.run_test(size=(120, 36)) as pilot:
                    await _wait_until(pilot, lambda: app.conversations.may_send)
                    await submit(app, pilot, "/mission new " + OBJECTIVE)
                    await _wait_until(pilot, lambda: probe.entered.is_set() and not app._busy)
                    runtime = probe.engines[-1].agent_runtime
                    [job] = runtime.list_jobs()
                    await pilot.press("escape", "escape")
                    self.assertNotEqual(runtime.get_job(job.job_id).status, "cancelled")
                    notice = str(app.query_one("#mission-background-notice", Static).renderable)
                    self.assertIn("Esc/Ctrl+C", notice)
                    self.assertIn("/cancel", notice)
                    await pilot.click("#context-mission-cancel")
                    await _wait_until(pilot, lambda: isinstance(app.screen, ConfirmActionModal))
                    await pilot.press("ctrl+c")
                    self.assertIsInstance(app.screen, ConfirmActionModal)
                    self.assertNotEqual(runtime.get_job(job.job_id).status, "cancelled")
                    await pilot.click("#confirm-accept")
                    probe.release.set()
                    await _wait_until(pilot, lambda: runtime.get_job(job.job_id).status == "cancelled", timeout=15)
            finally:
                probe.release.set()

    async def test_ctrl_c_keeps_background_job_uncancelled(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            EngineProbe(Path(temporary) / "ctrl-c", actions=[READ, CLOSE], gate_first=True) as probe,
        ):
            app = probe.app
            assert probe.client is not None
            close = probe.client.close

            def release_at_shutdown(*args: Any, **kwargs: Any) -> None:
                # Liberar el proveedor al cerrar evita que el fixture retenga
                # un hilo mientras se prueba el cierre real por Ctrl+C.
                probe.release.set()
                close(*args, **kwargs)

            try:
                with patch.object(probe.client, "close", side_effect=release_at_shutdown):
                    async with app.run_test(size=(80, 24)) as pilot:
                        await _wait_until(
                            pilot, lambda: bool(probe.engines) and bool(app.query_one(MissionsSection).scope)
                        )
                        await submit(app, pilot, "/mission new " + OBJECTIVE)
                        await _wait_until(pilot, lambda: probe.entered.is_set() and not app._busy)
                        await _wait_until(pilot, lambda: bool(app.query_one(MissionsSection).background_jobs))
                        runtime = probe.engines[-1].agent_runtime
                        [job] = runtime.list_jobs()
                        self.assertIn(
                            "Fondo: /cancel", str(app.query_one("#mission-background-notice", Static).renderable)
                        )
                        await pilot.press("ctrl+c")
                        self.assertFalse(probe.client._closed.is_set())
                        self.assertNotEqual(runtime.get_job(job.job_id).status, "cancelled")
                        probe.release.set()
                        await _wait_until(pilot, lambda: runtime.get_job(job.job_id).status == "completed", timeout=15)
                self.assertNotEqual(runtime.get_job(job.job_id).status, "cancelled")
                self.assertFalse(any("/cancel" == str(e.get("text")) for e in probe.events.items))
            finally:
                probe.release.set()


class MissionsVisualProbe(PilotTestCase):
    __test__ = False

    async def test_sizes(self) -> None:
        from tests.test_terminal_processes import open_process, start_process

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"NEXO_BRIDGE_MISSION_CONDUCTOR": "off"}),
            EngineProbe(Path(temporary) / "visual") as probe,
        ):
            app = probe.app
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(
                    pilot,
                    lambda: (
                        bool(probe.engines)
                        and app.conversations.may_send
                        and bool(app.query_one(MissionsSection).scope)
                    ),
                )
                mission, _ = seed_mission(probe)
                section = await open_catalog(app, pilot, mission.mission_id)
                manager, proc, _ = start_process(probe)
                try:
                    pane = await open_process(app, pilot, proc.proc_id)
                    manager.output.append(proc.proc_id, "Salida real [bold]inerte[/bold]\x1b[31m\x9b2J")
                    await _wait_until(pilot, lambda: "Salida real" in "\n".join(pane.lines))
                    samples = []
                    for width, height in ((120, 36), (80, 24), (60, 20)):
                        await pilot.resize_terminal(width, height)
                        await _wait_until(pilot, lambda: bool(visible_region(section.query_one("#mission-cancel"))))
                        for control in (
                            "#mission-resume",
                            "#mission-report",
                            "#mission-cancel",
                            "#process-refresh",
                            "#process-close",
                            "#process-follow",
                        ):
                            widget = app.query_one(control)
                            self.assertEqual(visible_region(widget).width, widget.region.width, (width, control))
                        for selector in (
                            "#mission-detail",
                            "#mission-list",
                            "#mission-cancel",
                            "#process-list",
                            "#process-refresh",
                            "#process-status",
                            "#process-logs",
                            "#mission-background-notice",
                        ):
                            captured = measure(app.query_one(selector))
                            self.assertTrue(
                                captured,
                                (
                                    width,
                                    selector,
                                    app.query_one(selector).region,
                                    app.query_one(selector).content_region,
                                    visible_region(app.query_one(selector)),
                                ),
                            )
                            samples.extend(captured)
                        directory = os.environ.get("NEXO_S11_CAPTURE_DIR")
                        if directory:
                            target = Path(directory) / f"misiones-{os.environ.get('NEXO_THEME', 'dark')}-{width}.svg"
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_text(app.export_screenshot(), encoding="utf-8")
                    self.assertFalse([s for s in samples if s["ratio"] < s["threshold"]])
                    print(f"S11 AA minimo {min(s['ratio'] for s in samples):.2f}:1")
                finally:
                    section.processes.close_log()
                    manager.stop_all()


@pytest.mark.parametrize("theme", ("dark", "light"))
def test_missions_aa_three_widths(theme: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "NO_COLOR"}
    env.update(
        NEXO_THEME=theme, TERM="xterm-256color", COLORTERM="truecolor", FORCE_COLOR="1", PYTHONIOENCODING="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "tests.test_terminal_missions.MissionsVisualProbe"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
