from __future__ import annotations

import tempfile
from pathlib import Path

from textual.widgets import Button, ListView, Static

from nexo.terminal.screens.library import PlanReviewModal
from nexo.terminal.screens.memory import MemorySection
from tests.terminal_bridge_harness import EngineProbe
from tests.test_terminal_face_app import _wait_until
from tests.test_terminal_library import plan_to_token, type_token
from tests.textual_pilot_utils import PilotTestCase


class MemoryPilotTests(PilotTestCase):
    async def test_forget_confirmation_changed_pattern_reprepare_and_dream(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "mem") as probe:
            client = probe.client
            assert client is not None
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: probe.app._engine is not None and bool(client.active_conversation_id))
                memory = probe.engine.agent_runtime.operational_memory
                memory.record_failure(module_path="app.py", error_signature="[bold]TypeError[/bold]")
                memory.set_preferred_effort("high")
                probe.app.query_one("#nav-chat").focus()
                await pilot.press("7")
                section = probe.app.shell.sections["memory"]
                self.assertIsInstance(section, MemorySection)
                await _wait_until(
                    pilot, lambda: not section.busy and not section.query_one("#memory-forget", Button).disabled
                )
                self.assertIn("[bold]TypeError[/bold]", str(section.query_one(".catalog-detail", Static).renderable))
                await pilot.click("#memory-forget")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, PlanReviewModal))
                self.assertIn("Se perdera", probe.app.screen.plan_text)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1)
                self.assertTrue(memory.snapshot().failure_patterns)
                await pilot.click("#memory-forget")
                plan = await plan_to_token(probe.app, pilot)
                memory.record_failure(module_path="app.py", error_signature="[bold]TypeError[/bold]")
                await type_token(probe.app, pilot, plan["confirmation_token"])
                await _wait_until(pilot, lambda: not section.busy)
                self.assertEqual(memory.snapshot().failure_patterns[0].observed_count, 2)
                self.assertIn("prepara de nuevo", str(section.query_one(".catalog-state", Static).renderable))
                await pilot.click("#memory-refresh")
                await _wait_until(
                    pilot, lambda: not section.busy and not section.query_one("#memory-forget", Button).disabled
                )
                await pilot.click("#memory-forget")
                plan = await plan_to_token(probe.app, pilot)
                await type_token(probe.app, pilot, plan["confirmation_token"])
                await _wait_until(pilot, lambda: not section.busy and not memory.snapshot().failure_patterns)
                self.assertEqual(memory.snapshot().preferences.preferred_effort, "high")
                rail = section.query_one("#memory-rail", ListView)
                for index, category in enumerate(("failures", "repairs", "preferences", "risk", "dream", "index")):
                    rail.index = index
                    await _wait_until(pilot, lambda category=category: section.category == category)
                    self.assertTrue(section.query_one("#memory-forget", Button).disabled)
                self.assertFalse(section.query_one("#memory-dream", Button).disabled)
                await pilot.click("#memory-dream")
                plan = await plan_to_token(probe.app, pilot)
                await type_token(probe.app, pilot, plan["confirmation_token"])
                await _wait_until(pilot, lambda: not section.busy)
                results = probe.events.of("memory.action.result")
                self.assertTrue(
                    any(e["result"].get("operation") == "dream" and e["result"].get("status") == "ok" for e in results)
                )
            thread = client._thread
            assert thread is not None
            self.assertFalse(thread.is_alive())
