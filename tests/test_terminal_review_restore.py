"""Pruebas P9.2: tecla R, PatchRestoreModal estricto, drifted_paths (I6) y restore real."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from textual.widgets import Button, Input, Static

from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScope, ConversationScopeStore, PermissionMode
from nexo.event_bus import EventBus
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.patch_record import PatchRecordStore
from nexo.patch_snapshot_store import PatchSnapshotStore
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.bridge_client import TerminalBridgeClient, _Started
from nexo.terminal.review_client import (
    ReviewData,
    restore_outcome_text,
    restore_plan_from_event,
)
from nexo.terminal.screens.review import PatchRestoreModal
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry
from tests.terminal_bridge_harness import submit
from tests.test_terminal_face_app import _wait_until
from tests.test_terminal_review_screen import _rendered_text, _rows_text
from tests.textual_pilot_utils import PilotTestCase


class _RealPatchEngine:
    """Engine sincrono minimo con RepoPatcher/PatchRecordStore/ToolRegistry reales."""

    pending_patch = None
    pending_plan = None
    pending_action = None
    agent_runtime = None
    turn_count = 0
    settings = None
    reasoning_effort_override = "none"

    def __init__(self, root: Path, store: ConversationScopeStore, scope: ConversationScope) -> None:
        self.project_context = ProjectContextManager(root, ".nexo_data")
        self.event_bus = EventBus()
        self.conversation_scope = scope
        self.conversation_scope_store = store
        self.patcher = RepoPatcher(
            self.project_context,
            record_store=PatchRecordStore.for_data_dir(self.project_context.profile.data_dir),
            snapshot_store=PatchSnapshotStore.for_data_dir(self.project_context.profile.data_dir),
        )
        inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        inventory.refresh()
        resolver = FilesystemScopeResolver(self.project_context, conversation_scope=scope)
        self.tool_registry = AgentToolRegistry(
            project_context=self.project_context,
            inventory=inventory,
            patcher=self.patcher,
            shell_runner=SafeShellRunner(root, timeout_seconds=10),
            filesystem_scope_resolver=resolver,
        )
        self.ledger = ToolEvidenceLedger.for_data_dir(self.project_context.profile.data_dir, event_bus=self.event_bus)
        self.last_pipeline_run = None
        self.response_cycle = SimpleNamespace(current_job_id="")
        self.mode = "programacion"
        self.model_caller = SimpleNamespace(
            runtime_snapshot=lambda: {
                "active": {"alias": "local_default", "provider": "ollama"},
                "providers": [{"provider": "ollama", "available": True}],
                "selection": {"mode": "auto"},
            }
        )
        self.model_registry = SimpleNamespace(aliases=lambda: ("local_default",))

    def process(self, text: str, progress_callback=None, stream_callback=None, *, mission_mode=None) -> str:
        del progress_callback, stream_callback, mission_mode
        self.turn_count += 1
        if "aplicar_parche_real" in text:
            patch = PendingPatch(
                changes=(
                    ProposedFileChange(
                        path="calc.py",
                        content="def add(a, b):\n    return a + b\n",
                        language="python",
                        operation="replace",
                    ),
                )
            )
            pre = self.patcher.pre_hashes_for(patch)
            result = self.patcher.apply(patch)
            self.patcher.record_apply(patch, result, pre_hashes=pre)
            return "Parche aplicado."
        return "Listo."


def _build_real_review_app(base: Path) -> tuple[Path, Path, _RealPatchEngine, TerminalFaceApp]:
    repo = base / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    data_root = base / "datos"
    store = ConversationScopeStore(data_root)
    catalog = ConversationCatalog(store)
    if not any(item.conversation_id == CLI_CONVERSATION_ID for item in catalog.list(include_archived=True)):
        catalog.create(CLI_CONVERSATION_ID, title="Revision P9.2")
    scope = (
        store.load(CLI_CONVERSATION_ID)
        .open_as_project(repo, data_root=data_root)
        .with_permission_mode(PermissionMode.ACCEPT_EDITS)
    )
    store.save(scope)
    engine = _RealPatchEngine(repo, store, scope)

    def factory(emit: Any) -> _Started:
        mux = BridgeMultiplexer(lambda _cid: engine, emit, initial_conversation_id=CLI_CONVERSATION_ID)
        return _Started(mux, engine)

    app = TerminalFaceApp(engine, bridge=TerminalBridgeClient(factory))
    return repo, data_root, engine, app


def test_review_client_normaliza_drift_y_planes_restore_fail_closed() -> None:
    snap = ReviewData.from_event(
        {
            "type": "review.snapshot",
            "conversation_id": CLI_CONVERSATION_ID,
            "review": {
                "project_root": "/repo",
                "git_available": False,
                "restore_points": [
                    {
                        "patch_id": "p-1",
                        "turn_id": "t-1",
                        "created_at": "2026-12-08T10:00:00Z",
                        "risk_class": "FILE_WRITE",
                        "changed_paths": ["calc.py"],
                        "rollback_available": False,
                        "rollback_status": "available",
                        "drifted_paths": ["calc.py"],
                        "subsequent_writer": "unknown",
                        "diff": "@@ -1 +1 @@\n-a\n+b",
                    }
                ],
            },
        }
    )
    point = snap.restore_points[0]
    assert point.modified_externally_after_patch is True
    assert point.drifted_paths == ("calc.py",)
    assert point.subsequent_writer == "unknown"

    assert (
        restore_plan_from_event(
            {"type": "tool.result", "turn_id": "op-1", "result": {"requires_approval": True}}, patch_id="p-1"
        )
        is None
    )
    assert (
        restore_plan_from_event(
            {
                "type": "tool.result",
                "turn_id": "op-1",
                "result": {
                    "requires_approval": True,
                    "approval_id": "a1",
                    "confirm_strict": True,
                    "confirmation_token": "",
                },
            },
            patch_id="p-1",
        )
        is None
    )
    plan = restore_plan_from_event(
        {
            "type": "tool.result",
            "turn_id": "op-1",
            "result": {
                "requires_approval": True,
                "approval_id": "a1",
                "confirm_strict": True,
                "confirmation_token": "restore p-1",
            },
        },
        patch_id="p-1",
    )
    assert plan is not None and plan.confirmation_token == "restore p-1"

    ok, msg_ok = restore_outcome_text({"status": "ok", "restored_paths": ["calc.py"]}, patch_id="p-1")
    assert ok is True and "p-1 restaurado" in msg_ok
    bad, msg_bad = restore_outcome_text(
        {"status": "blocked", "blocked_reason": "hash_mismatch_world_moved"},
        patch_id="p-1",
    )
    assert bad is False and "modified_externally_after_patch" in msg_bad


class ReviewRestorePilotTests(PilotTestCase):
    async def test_tecla_r_valida_token_y_restaura_en_bridge_real(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, _, _, app = _build_real_review_app(Path(tmp) / "ok")
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: not app._busy)
                await submit(app, pilot, "aplicar_parche_real")
                await _wait_until(
                    pilot,
                    lambda: not app._busy and "a + b" in (repo / "calc.py").read_text(encoding="utf-8"),
                    timeout=15.0,
                )

                app.shell.select("review", focus=False)
                await _wait_until(
                    pilot,
                    lambda: (
                        bool(app.shell.sections["review"]._data)
                        and bool(app.shell.sections["review"]._data.restore_points)
                    ),
                    timeout=15.0,
                )
                assert app.shell.sections["review"]._data is not None
                patch_id = app.shell.sections["review"]._data.restore_points[0].patch_id
                await _wait_until(pilot, lambda: patch_id in _rows_text(app, "review-points"))

                await pilot.press("tab")
                await _wait_until(pilot, lambda: app.query_one("#review-restore-btn", Button).display is True)

                # Token incorrecto bloquea dentro del modal sin enviar tool.run; Escape cancela limpio.
                await pilot.press("R")
                await _wait_until(pilot, lambda: isinstance(app.screen, PatchRestoreModal), timeout=15.0)
                modal = app.screen
                inp = modal.query_one("#review-restore-input", Input)
                assert inp.value == ""
                inp.value = "restore TOKEN_INCORRECTO"
                await pilot.press("enter")
                await _wait_until(
                    pilot,
                    lambda: "no coincide" in _rendered_text(modal.query_one("#review-restore-error", Static)),
                )
                assert isinstance(app.screen, PatchRestoreModal)
                await pilot.press("escape")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1, timeout=15.0)
                assert "a + b" in (repo / "calc.py").read_text(encoding="utf-8")

                # Reintentar con 'R' tras liberar la aprobacion cancelada y confirmar con token exacto.
                await _wait_until(
                    pilot,
                    lambda: (
                        app.shell.runtime in {"idle", "listo", "interrupted"}
                        and app.shell.sections["review"]._active_list().has_focus
                    ),
                    timeout=15.0,
                )
                await pilot.press("R")
                await _wait_until(pilot, lambda: isinstance(app.screen, PatchRestoreModal), timeout=15.0)
                modal2 = app.screen
                token_line = _rendered_text(modal2.query_one("#review-restore-token", Static))
                token = token_line.split(":", 1)[-1].strip()
                assert token == f"restore {patch_id}"
                inp2 = modal2.query_one("#review-restore-input", Input)
                assert inp2.value == ""
                inp2.value = token
                await pilot.press("enter")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1, timeout=15.0)
                await _wait_until(
                    pilot,
                    lambda: "restaurado" in _rendered_text(app.query_one("#review-status", Static)).lower(),
                    timeout=15.0,
                )
                assert "a - b" in (repo / "calc.py").read_text(encoding="utf-8")

    async def test_drift_externo_muestra_advertencia_i6_y_bloquea_clobber(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, _, _, app = _build_real_review_app(Path(tmp) / "drift")
            async with app.run_test(size=(120, 36)) as pilot:
                await _wait_until(pilot, lambda: not app._busy)
                await submit(app, pilot, "aplicar_parche_real")
                await _wait_until(
                    pilot,
                    lambda: not app._busy and "a + b" in (repo / "calc.py").read_text(encoding="utf-8"),
                    timeout=15.0,
                )

                # Modificacion externa posterior al parche (I6): modified_externally_after_patch.
                calc_path = repo / "calc.py"
                calc_path.write_text("def add(a, b):\n    return a + b + 99\n", encoding="utf-8")

                app.shell.select("review", focus=False)
                await _wait_until(
                    pilot,
                    lambda: (
                        bool(app.shell.sections["review"]._data)
                        and bool(app.shell.sections["review"]._data.restore_points)
                    ),
                    timeout=15.0,
                )
                await pilot.press("tab")
                await _wait_until(
                    pilot,
                    lambda: (
                        "modified_externally_after_patch"
                        in _rendered_text(app.query_one("#review-detail-meta", Static))
                    ),
                )

                await pilot.press("R")
                await _wait_until(pilot, lambda: isinstance(app.screen, PatchRestoreModal), timeout=15.0)
                modal = app.screen
                drift_txt = _rendered_text(modal.query_one("#review-restore-drift", Static))
                assert "modified_externally_after_patch" in drift_txt and "calc.py" in drift_txt
                token_line = _rendered_text(modal.query_one("#review-restore-token", Static))
                token = token_line.split(":", 1)[-1].strip()
                modal.query_one("#review-restore-input", Input).value = token
                await pilot.press("enter")
                await _wait_until(pilot, lambda: len(app.screen_stack) == 1, timeout=15.0)
                await _wait_until(
                    pilot,
                    lambda: (
                        "modified_externally_after_patch" in _rendered_text(app.query_one("#review-status", Static))
                    ),
                    timeout=15.0,
                )
                # Fail-closed: conserva las ediciones externas posteriores.
                assert "a + b + 99" in calc_path.read_text(encoding="utf-8")
