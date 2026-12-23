"""S14 Pilot con host, multiplexer y motor reales; paquetes sinteticos inertes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.widgets import Input, ListView, Static

from nexo.skills import SkillInstaller, SkillStateStore
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.library import LibrarySection, PackageSourceModal, PlanReviewModal
from nexo.terminal.screens.modals import ApprovalStrictModal
from tests.terminal_bridge_harness import EngineProbe
from tests.terminal_contrast_utils import visible_region
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase


def package(folder: Path, name: str = "s14-skill", *, tools: int = 31) -> Path:
    archive = folder / f"{name}.zip"
    manifest = {
        "id": name,
        "name": "[bold]Skill inerte[/bold]",
        "version": "1.0.0",
        "description": "https://invalid.example no se abre",
        "api_version": "1",
        "tools": [f"tool_{i:02d}" for i in range(tools)],
        "tool_scopes": {f"tool_{tools - 1:02d}": "network"},
    }
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        bundle.writestr("SKILL.md", "Instrucciones inertes de prueba")
    return archive


async def open_library(probe, pilot) -> LibrarySection:
    await _wait_until(pilot, lambda: probe.app._engine is not None and bool(probe.client.active_conversation_id))
    probe.app.query_one("#nav-chat").focus()
    await pilot.press("6")
    section = probe.app.shell.sections["library"]
    assert isinstance(section, LibrarySection)
    await _wait_until(pilot, lambda section=section: bool(section.snapshot) and not section.busy)
    return section


async def choose_skill(section, pilot, skill_id: str) -> None:
    await _wait_until(pilot, lambda: any(row.get("id") == skill_id for row in section.rows))
    view = section.query_one("#library-items", ListView)
    view.index = next(i for i, row in enumerate(section.rows) if row.get("id") == skill_id)
    await _wait_until(pilot, lambda: section.selected() is not None and section.selected().get("id") == skill_id)
    view.focus()


async def plan_to_token(app, pilot) -> dict:
    await _wait_until(
        pilot,
        lambda: (
            isinstance(app.screen, PlanReviewModal)
            and any(visible_region(button) for button in app.screen.query("#plan-continue"))
        ),
    )
    plan = json.loads(app.screen.plan_text)
    await pilot.click("#plan-continue")
    await _wait_until(
        pilot, lambda: isinstance(app.screen, ApprovalStrictModal) and bool(app.screen.query("#strict-input"))
    )
    assert app.screen.query_one("#strict-input", Input).value == ""
    return plan


async def type_token(app, pilot, token: str) -> None:
    app.screen.query_one("#strict-input", Input).focus()
    await pilot.press(*list(token), "enter")
    await _wait_until(pilot, lambda: len(app.screen_stack) == 1)


class LibraryPilotTests(PilotTestCase):
    async def test_navigation_during_cold_start_waits_for_scope(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "boot") as probe:
            client = probe.client
            assert client is not None
            factory = client._factory
            release = threading.Event()
            entered = threading.Event()

            def delayed(emit):
                entered.set()
                if not release.wait(15):
                    raise TimeoutError("Sonda de arranque retenido")
                return factory(emit)

            client._factory = delayed
            async with probe.app.run_test(size=(120, 36)) as pilot:
                try:
                    await _wait_until(pilot, entered.is_set)
                    await pilot.click("#nav-library")
                    section = probe.app.shell.sections["library"]
                    self.assertEqual(probe.app.shell.active, "library")
                    self.assertFalse(section.scope)
                    self.assertTrue(section.query_one("#library-install").disabled)
                    await pilot.click("#nav-memory")
                    release.set()
                    section = probe.app.shell.sections["memory"]
                    await _wait_until(pilot, lambda: bool(section.snapshot) and not section.busy)
                finally:
                    release.set()

    async def test_confirmation_is_inert_after_conversation_changes(self):
        from nexo.conversation_catalog import ConversationCatalog
        from nexo.conversation_scope import ConversationScopeStore

        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "scope") as probe:
            client = probe.client
            assert client is not None
            SkillInstaller(probe.project).install(package(Path(temporary)))
            ConversationCatalog(ConversationScopeStore(probe.data_root)).create("other-s14")
            with patch.object(client, "send", wraps=client.send) as send:
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    section = await open_library(probe, pilot)
                    await choose_skill(section, pilot, "s14-skill")
                    await pilot.click("#library-remove")
                    await _wait_until(pilot, lambda: isinstance(probe.app.screen, PlanReviewModal))
                    client.send("conversation.activate", conversation_id="other-s14")
                    await _wait_until(pilot, lambda: client.active_conversation_id == "other-s14")
                    await pilot.click("#plan-continue")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1)
                    self.assertFalse(any(call.args[0] == "library.action.commit" for call in send.call_args_list))
                    self.assertTrue((probe.project / "skills/s14-skill").exists())

    async def test_skill_toggle_is_confirmed_and_text_stays_inert(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "lib") as probe:
            client = probe.client
            assert client is not None
            SkillInstaller(probe.project).install(package(Path(temporary)))
            state = SkillStateStore(probe.project)
            before = state.enabled("s14-skill", source="workspace")
            async with probe.app.run_test(size=(120, 36)) as pilot:
                section = await open_library(probe, pilot)
                await choose_skill(section, pilot, "s14-skill")
                self.assertIn("[bold]Skill inerte[/bold]", str(section.query_one(".catalog-detail", Static).renderable))
                await pilot.press("space")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                self.assertEqual(state.enabled("s14-skill", source="workspace"), before)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1)
                self.assertEqual(state.enabled("s14-skill", source="workspace"), before)
                await pilot.click("#library-toggle")
                await _wait_until(pilot, lambda: bool(probe.app.screen.query("#confirm-accept")))
                await pilot.click("#confirm-accept")
                await _wait_until(pilot, lambda: state.enabled("s14-skill", source="workspace") != before)
                await _wait_until(pilot, lambda: not section.busy and section.selected() is not None)
                selected = section.selected()
                assert selected is not None
                selected["status"] = "unknown_future_state"
                section.update_actions()
                self.assertTrue(section.query_one("#library-toggle").disabled)
                self.assertTrue(section.query_one("#library-remove").disabled)
                self.assertTrue(section.query_one("#library-plugin").disabled)
                rail = section.query_one("#library-rail", ListView)
                for index, category in enumerate(("skills", "plugins", "mcp", "extras", "commands")):
                    rail.index = index
                    await _wait_until(pilot, lambda category=category: section.category == category)
                await _wait_until(pilot, lambda: section.commands_loaded)
            thread = client._thread
            assert thread is not None
            self.assertFalse(thread.is_alive())

    async def test_hooks_view_reads_governed_state_from_real_bridge(self):
        from nexo.hooks import HookRegistry, HookRunner

        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "lib") as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                section = await open_library(probe, pilot)
                project = probe.engine.project_context
                registry = HookRegistry(project)
                script = project.profile.root_path / "read_check.py"
                script.write_text("print('registro verificado')\n", encoding="utf-8")
                pending = registry.request_registration("PreToolUse", script.name, hook_id="read-check")
                approved = registry.approve_registration("read-check", confirmation_token=pending.confirmation_token)
                self.assertEqual(approved.status, "approved")
                self.assertFalse(HookRunner(project).run_event("PreToolUse", tool_name="read_file").blocked)

                await pilot.click("#library-refresh")
                rail = section.query_one("#library-rail", ListView)
                rail.index = next(index for index, item in enumerate(section.categories) if item[0] == "hooks")
                await _wait_until(pilot, lambda: section.category == "hooks" and bool(section.rows))
                await _wait_until(pilot, lambda: section.selected() is not None)
                detail = str(section.query_one(".catalog-detail", Static).renderable)
                self.assertIn("confirm_strict", detail)
                self.assertIn("registro verificado", detail)
                self.assertNotIn(pending.confirmation_token, detail)

    async def test_install_complete_plan_wrong_token_then_exact_commit(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "lib") as probe:
            client = probe.client
            assert client is not None
            archive = package(Path(temporary))
            with patch.object(client, "send", wraps=client.send) as send:
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    section = await open_library(probe, pilot)
                    await pilot.click("#library-install")
                    await _wait_until(
                        pilot,
                        lambda: (
                            isinstance(probe.app.screen, PackageSourceModal)
                            and bool(probe.app.screen.query("#package-path"))
                        ),
                    )
                    probe.app.screen.query_one("#package-path", Input).value = str(archive)
                    await pilot.click("#package-prepare")
                    plan = await plan_to_token(probe.app, pilot)
                    self.assertEqual(len(plan["tools"]), 31)
                    self.assertEqual(plan["review"]["permissions"]["tool_scopes"], {"tool_30": "network"})
                    self.assertEqual(plan["review"]["files"], ["SKILL.md", "manifest.json"])
                    await pilot.press("n", "o", "enter")
                    self.assertIsInstance(probe.app.screen, ApprovalStrictModal)
                    self.assertFalse(any(call.args[0] == "library.action.commit" for call in send.call_args_list))
                    probe.app.screen.query_one("#strict-input", Input).value = ""
                    archive.write_bytes(b"changed outside the immutable snapshot")
                    await type_token(probe.app, pilot, plan["confirmation_token"])
                    await _wait_until(
                        pilot, lambda: (probe.project / "skills/s14-skill/SKILL.md").is_file() and not section.busy
                    )
                    installed = json.loads((probe.project / "skills/s14-skill/manifest.json").read_text())
                    self.assertEqual(len(installed["tools"]), 31)
                    commit = next(call for call in send.call_args_list if call.args[0] == "library.action.commit")
                    self.assertEqual(
                        set(commit.kwargs), {"conversation_id", "approval_id", "confirmation_token", "approved"}
                    )
                    self.assertEqual(commit.kwargs["approval_id"], plan["approval_id"])
                    self.assertIn("installed", str(section.query_one(".catalog-state", Static).renderable))

    async def test_remove_rejects_changed_state_then_reprepare_and_cancel_or_commit(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "lib") as probe:
            client = probe.client
            assert client is not None
            SkillInstaller(probe.project).install(package(Path(temporary)))
            target = probe.project / "skills/s14-skill"
            async with probe.app.run_test(size=(80, 24)) as pilot:
                section = await open_library(probe, pilot)
                await choose_skill(section, pilot, "s14-skill")
                await pilot.click("#library-remove")
                plan = await plan_to_token(probe.app, pilot)
                (target / "new-file.txt").write_text("Unreviewed concurrent file")
                await type_token(probe.app, pilot, plan["confirmation_token"])
                await _wait_until(pilot, lambda: not section.busy)
                self.assertTrue(target.exists())
                self.assertIn("prepara de nuevo", str(section.query_one(".catalog-state", Static).renderable))
                await pilot.click("#library-remove")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, PlanReviewModal))
                self.assertIn("new-file.txt", probe.app.screen.plan_text)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1)
                self.assertTrue(target.exists())
                await pilot.click("#library-remove")
                plan = await plan_to_token(probe.app, pilot)
                await type_token(probe.app, pilot, plan["confirmation_token"])
                await _wait_until(pilot, lambda: not target.exists() and not section.busy)
                self.assertIn("removed", str(section.query_one(".catalog-state", Static).renderable))


@pytest.mark.parametrize("theme", ("dark", "light"))
def test_library_memory_aa_matrix(theme):
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_library"],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **{key: value for key, value in os.environ.items() if key != "NO_COLOR"},
            "NEXO_THEME": theme,
            "PYTHONIOENCODING": "utf-8",
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=150,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "S14_AA=" in result.stdout


if __name__ == "__main__":
    from tests.terminal_contrast_utils import measure, visible_region

    class CatalogAAProbe(PilotTestCase):
        async def test_matrix(self):
            report = []
            with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary) / "aa") as probe:
                SkillInstaller(probe.project).install(package(Path(temporary)))
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    await open_library(probe, pilot)
                    memory = probe.engine.agent_runtime.operational_memory
                    memory.record_failure(module_path="app.py", error_signature="TypeError")
                    for section_id, number in (("library", "6"), ("memory", "7")):
                        probe.app.query_one("#nav-chat").focus()
                        await pilot.press(number)
                        section = probe.app.shell.sections[section_id]
                        await _wait_until(pilot, lambda section=section: bool(section.snapshot) and not section.busy)
                        if section_id == "library":
                            await choose_skill(section, pilot, "s14-skill")
                        for width, height in ((120, 36), (80, 24), (60, 20)):
                            await pilot.resize_terminal(width, height)
                            await _wait_until(pilot, lambda width=width: probe.app.size.width == width)
                            section.query_one(".catalog-items", ListView).focus()
                            await _wait_until(
                                pilot,
                                lambda section=section: bool(measure(section.query_one(".catalog-detail", Static))),
                            )
                            samples = [
                                sample for widget in (section, *section.walk_children()) for sample in measure(widget)
                            ]
                            self.assertTrue(samples)
                            self.assertFalse([s for s in samples if s["ratio"] < s["threshold"]])
                            selected = section.query_one(".catalog-items", ListView).highlighted_child
                            if section.rows:
                                self.assertIsNotNone(selected)
                                self.assertTrue(visible_region(selected), (width, section_id))
                            for button in section.query(".catalog-actions Button"):
                                self.assertTrue(visible_region(button), (width, button.id, button.region))
                            report.append(
                                {"section": section_id, "width": width, "minimum": min(s["ratio"] for s in samples)}
                            )
                            directory = os.getenv("NEXO_S14_EVIDENCE_DIR")
                            if directory:
                                path = Path(directory) / f"{section_id}-{os.environ['NEXO_THEME']}-{width}.svg"
                                path.parent.mkdir(parents=True, exist_ok=True)
                                path.write_text(probe.app.export_screenshot(), encoding="utf-8")
                    probe.app.query_one("#nav-memory").focus()
                    await pilot.press("6")
                    library = probe.app.shell.sections["library"]
                    await _wait_until(pilot, lambda: bool(library.snapshot) and not library.busy)
                    await choose_skill(library, pilot, "s14-skill")
                    await pilot.click("#library-remove")
                    await _wait_until(
                        pilot,
                        lambda: (
                            isinstance(probe.app.screen, PlanReviewModal)
                            and bool(probe.app.screen.query("#plan-content"))
                        ),
                    )

                    async def capture_modal(label, controls):
                        await _wait_until(
                            pilot,
                            lambda: any(
                                measure(widget)
                                for widget in (
                                    probe.app.screen.query_one(controls[0]),
                                    *probe.app.screen.query_one(controls[0]).walk_children(),
                                )
                            ),
                        )
                        root = probe.app.screen
                        samples = [sample for widget in (root, *root.walk_children()) for sample in measure(widget)]
                        self.assertTrue(samples)
                        self.assertFalse([s for s in samples if s["ratio"] < s["threshold"]])
                        for selector in controls:
                            self.assertTrue(visible_region(root.query_one(selector)))
                        report.append({"section": label, "width": 60, "minimum": min(s["ratio"] for s in samples)})
                        directory = os.getenv("NEXO_S14_EVIDENCE_DIR")
                        if directory:
                            (Path(directory) / f"{label}-{os.environ['NEXO_THEME']}-60.svg").write_text(
                                probe.app.export_screenshot(), encoding="utf-8"
                            )

                    await capture_modal("plan", ("#plan-content", "#plan-cancel", "#plan-continue"))
                    await pilot.click("#plan-continue")
                    await _wait_until(
                        pilot,
                        lambda: (
                            isinstance(probe.app.screen, ApprovalStrictModal)
                            and bool(probe.app.screen.query("#strict-input"))
                        ),
                    )
                    await capture_modal("strict", ("#strict-input", "#strict-token"))
                    self.assertEqual(probe.app.screen.query_one("#strict-input", Input).value, "")
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: len(probe.app.screen_stack) == 1)
                    await pilot.click("#library-install")
                    await _wait_until(
                        pilot,
                        lambda: (
                            isinstance(probe.app.screen, PackageSourceModal)
                            and bool(probe.app.screen.query("#package-path"))
                        ),
                    )
                    await capture_modal("source", ("#package-kind", "#package-path", "#package-prepare"))
                    await pilot.press("escape")
            print("S14_AA=" + json.dumps(report))

    unittest.main(defaultTest="CatalogAAProbe", verbosity=1)
