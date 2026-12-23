"""Ramas defensivas de AgentToolRegistry que el gate de cobertura critica exige ejercitar."""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nexo import tools
from nexo.action_contracts import ActionKind
from nexo.conversation_scope import PermissionMode
from nexo.filesystem_scope import FilesystemLocation
from nexo.patcher import WorkspaceLockConflict
from nexo.tools import _coerce_path_list, _redacted_audit_path
from tests.py310_compat import enter_context
from tests.test_tools_extended import _extraction, _make_patch, _make_registry


class DefensiveBranchTests(unittest.TestCase):
    def test_handler_exception_becomes_a_failed_result(self) -> None:
        reg = _make_registry()

        def explode(_registry, **_kwargs):
            raise RuntimeError("boom")

        with patch.dict(tools.ACTION_REGISTRY, {ActionKind.READ_FILE: explode}):
            result = reg.execute_action_kind(ActionKind.READ_FILE, path="app.py")
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.ok)

    def test_list_dir_outside_the_project_requires_an_existing_path(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        resolver = MagicMock()
        resolver.resolve.return_value = SimpleNamespace(
            location=FilesystemLocation.EXTERNAL, canonical_path=root / "no-existe", link_kind=None
        )
        reg = _make_registry(filesystem_scope_resolver=resolver)
        with self.assertRaises(FileNotFoundError):
            reg.list_dir(str(root / "no-existe"))

    def test_read_file_rejects_non_boolean_workspace_only(self) -> None:
        with self.assertRaises(ValueError):
            _make_registry().read_file("app.py", workspace_only="si")  # type: ignore[arg-type]

    def test_workspace_read_blocks_a_file_that_moved_out_of_the_project(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        project = root / "proyecto"
        project.mkdir()
        ctx = MagicMock()
        ctx.profile.root_path = project
        resolver = MagicMock()
        resolver.resolve.return_value = SimpleNamespace(canonical_path=project / "app.py")
        extraction = MagicMock()
        extraction.extract.return_value = _extraction(str(root / "fuera.py"), "x = 1")
        reg = _make_registry(
            project_context=ctx, filesystem_scope_resolver=resolver, file_extraction_registry=extraction
        )
        result = reg.read_file("app.py", workspace_only=True)
        self.assertEqual(result.blocked_reason, "workspace_read_required")

    def test_working_directory_needs_a_conversation_scope(self) -> None:
        resolver = MagicMock()
        resolver.conversation_scope = None
        reg = _make_registry(filesystem_scope_resolver=resolver)
        self.assertEqual(reg.add_working_directory("/x").blocked_reason, "conversation_scope_required")
        self.assertEqual(reg.open_as_project("/x").name, "open_as_project")

    def test_apply_patch_reports_a_workspace_lock_conflict_without_writing(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        ctx = MagicMock()
        ctx.profile.root_path = root
        ctx.profile.data_dir.parent.name = ".chatbot_data"
        resolver = MagicMock()
        resolver.conversation_scope = SimpleNamespace(
            permission_mode=PermissionMode.AUTOMATIC, conversation_id="conv-1"
        )
        patcher = MagicMock()
        from nexo.risk_policy import RiskClass, RiskDecision

        patcher.assess.return_value = RiskDecision(
            risk_class=RiskClass.FILE_WRITE,
            confirmation_policy="confirm",
            confirmation_token="",
            reason="",
        )
        patcher.snapshot.return_value = SimpleNamespace()
        patcher.apply.side_effect = WorkspaceLockConflict("Workspace ocupado por otra escritura")
        reg = _make_registry(project_context=ctx, patcher=patcher, filesystem_scope_resolver=resolver)
        result = reg.apply_patch(_make_patch("x.py"))
        self.assertEqual(result.status, "blocked")
        self.assertIn("ocupado", result.output)
        self.assertEqual(result.artifacts["paths"], ["x.py"])

    def test_audit_path_outside_home_is_redacted_generically(self) -> None:
        outside = Path(Path.home().anchor) / "nexo-fuera-de-home" / "registro.log"
        self.assertEqual(_redacted_audit_path(outside), "<external>/**/registro.log")
        self.assertEqual(_redacted_audit_path(Path.home() / "a" / "b.log"), "~/**/b.log")

    def test_coerce_path_list_falls_back_on_invalid_or_non_string_json(self) -> None:
        self.assertEqual(_coerce_path_list("[bad"), ["[bad"])
        self.assertEqual(_coerce_path_list("[1, 2]"), ["[1", "2]"])
        self.assertEqual(_coerce_path_list('["a.py", "b.py"]'), ["a.py", "b.py"])

    def test_read_file_appends_line_range_unsupported_notice(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        project = root / "proyecto"
        project.mkdir()
        ctx = MagicMock()
        ctx.profile.root_path = project
        resolver = MagicMock()
        resolver.resolve.return_value = SimpleNamespace(
            location=FilesystemLocation.PROJECT, canonical_path=project / "app.bin", link_kind=None
        )
        extraction = MagicMock()
        extraction.extract.return_value = replace(
            _extraction(str(project / "app.bin"), "abc"), line_range_unsupported=True
        )
        reg = _make_registry(
            project_context=ctx, filesystem_scope_resolver=resolver, file_extraction_registry=extraction
        )
        result = reg.read_file("app.bin", start_line=1, end_line=2)
        self.assertIn("solo aplican a archivos de texto", result.output)

    def test_navigation_tools_and_workspace_only_before_extraction(self) -> None:
        from nexo.filesystem_scope import MutationPathChangedError
        from nexo.risk_policy import RiskClass, RiskDecision

        root = Path(enter_context(self, TemporaryDirectory())).resolve()
        project = root / "proyecto"
        project.mkdir()
        (project / "app.py").write_text("x = 1\n", encoding="utf-8")
        outside = root / "externo.py"
        outside.write_text("y = 2\n", encoding="utf-8")

        ctx = MagicMock()
        ctx.profile.root_path = project
        ctx.profile.data_dir.parent.name = ".chatbot_data"
        resolver = MagicMock()
        resolver.resolve.return_value = SimpleNamespace(
            location=FilesystemLocation.EXTERNAL, canonical_path=outside, link_kind=None
        )
        reg_no_graph = _make_registry(project_context=ctx, filesystem_scope_resolver=resolver, code_graph=None)
        for res in (
            reg_no_graph.goto_definition("app.py", 1, 1),
            reg_no_graph.find_references(symbol="x"),
            reg_no_graph.workspace_symbols("x"),
            reg_no_graph.document_symbols("app.py"),
        ):
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.blocked_reason, "graph_not_ready")

        self.assertEqual(
            reg_no_graph.read_file(str(outside), workspace_only=True).blocked_reason, "workspace_read_required"
        )

        ready_graph = MagicMock()
        ready_graph.is_ready.return_value = True
        fake_nav = MagicMock()
        fake_nav.goto_definition.return_value = ()
        fake_nav.find_references.return_value = ()
        fake_nav.workspace_symbols.return_value = ()
        fake_nav.document_symbols.return_value = ()
        reg_with_graph = _make_registry(project_context=ctx, code_graph=ready_graph)
        with patch("nexo.tools_read_search.GraphNavigator", return_value=fake_nav):
            self.assertTrue(reg_with_graph.goto_definition("app.py", 1, 1).ok)
            self.assertTrue(reg_with_graph.find_references(symbol="", path="app.py", line=1).ok)
            self.assertTrue(reg_with_graph.workspace_symbols("x").ok)
            self.assertTrue(reg_with_graph.document_symbols("app.py").ok)

        resolver.resolve.return_value = SimpleNamespace(
            location=FilesystemLocation.PROJECT, canonical_path=project / "app.py", link_kind=None
        )
        extraction = MagicMock()
        extraction.extract.return_value = _extraction(str(project / "app.py"), "x = 1\n")
        reg_no_snap = _make_registry(
            project_context=ctx, filesystem_scope_resolver=resolver, file_extraction_registry=extraction
        )
        with patch("nexo.tools_read_search.read_edit_snapshot", return_value=None):
            snap_res = reg_no_snap.read_file("app.py", anchors=True)
            self.assertNotIn("expected_sha256", snap_res.artifacts)

        resolver.conversation_scope = SimpleNamespace(
            permission_mode=PermissionMode.AUTOMATIC, conversation_id="conv-1"
        )
        patcher = MagicMock()
        patcher.assess.return_value = RiskDecision(
            risk_class=RiskClass.FILE_WRITE, confirmation_policy="auto", confirmation_token="", reason=""
        )
        patcher.snapshot.return_value = SimpleNamespace()
        patcher.apply.return_value = SimpleNamespace(applied_paths=("x.py",), post_hashes={"x.py": "abc"})
        patcher.restore.side_effect = WorkspaceLockConflict("Workspace ocupado")
        verifier = MagicMock()
        verifier.verify.return_value = SimpleNamespace(
            passed=False, semantic="FAIL", executed_commands=(), summary="fail", output="fail", issues=()
        )
        reg_mut = _make_registry(
            project_context=ctx, patcher=patcher, filesystem_scope_resolver=resolver, verifier=verifier
        )
        fail_res = reg_mut.apply_patch(_make_patch("x.py"))
        self.assertEqual(fail_res.blocked_reason, "verification_failed_workspace_changed")

        reg_mut._last_snapshot = SimpleNamespace(paths=("x.py",))
        patcher.restore.side_effect = MutationPathChangedError("x.py", "cambio")
        rb_res = reg_mut.rollback_patch(approved=True)
        self.assertEqual(rb_res.status, "blocked")

        patcher.snapshot_store = MagicMock()
        patcher.snapshot_store.get.return_value = None
        patcher.restore_patch_by_id.side_effect = MutationPathChangedError("x.py", "cambio")
        rp_res = reg_mut.restore_patch(patch_id="p-1", approved=True)
        self.assertEqual(rp_res.status, "blocked")

        from nexo.tools_write_patch import PROJECT_OPEN_REFUSED_PREFIX, _safe_auto_patch_allowed

        self.assertFalse(
            _safe_auto_patch_allowed(
                _make_patch("x.py"),
                RiskDecision(
                    risk_class=RiskClass.FILE_WRITE, confirmation_policy="deny", confirmation_token="", reason=""
                ),
            )
        )
        reg_mut.conversation_scope_store = MagicMock()
        reg_mut.open_as_project_callback = lambda _t: f"{PROJECT_OPEN_REFUSED_PREFIX}: max"
        open_blocked = reg_mut.open_as_project(str(project), approved=True)
        self.assertEqual(open_blocked.blocked_reason, "project_open_refused")

        with patch("nexo.tools_read_search.read_py_source", return_value=None):
            self.assertTrue(reg_no_snap.read_file("app.py", start_line=1, end_line=1).ok)
        with (
            patch("nexo.tools_read_search.read_edit_snapshot", return_value=SimpleNamespace(sha256="abc123")),
            patch("nexo.tools_read_search.render_anchored_read", return_value="1#ab|x = 1"),
        ):
            anchored_res = reg_no_snap.read_file("app.py", anchors=True)
            self.assertEqual(anchored_res.artifacts.get("expected_sha256"), "abc123")

        with patch.object(patcher, "apply", side_effect=MutationPathChangedError("x.py", "cambio")):
            self.assertEqual(reg_mut.apply_patch(_make_patch("x.py")).blocked_reason, "mutation_path_changed")


if __name__ == "__main__":
    unittest.main()
