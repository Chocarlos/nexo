from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nexo.app_factory import build_diagnostic_runtime
from nexo.commands.base import CommandContext
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.config import Settings
from nexo.doctor import DoctorRunner
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry


def _make_registry(
    root: Path, ledger: ToolEvidenceLedger
) -> tuple[ProjectContextManager, ProjectInventory, AgentToolRegistry]:
    context = ProjectContextManager(root, ".chatbot_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=2000)
    inventory.refresh()
    registry = AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
        tool_evidence_ledger=ledger,
    )
    return context, inventory, registry


class FilesystemDoctorTests(unittest.TestCase):
    def test_doctor_filesystem_tools_reflect_real_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("# sample\n", encoding="utf-8")
            (root / "models.yaml").write_text("local_default: {}\n", encoding="utf-8")
            ledger = ToolEvidenceLedger.for_data_dir(root / ".chatbot_data" / "project")
            context, _, registry = _make_registry(root, ledger)

            report = DoctorRunner(
                workspace=context.profile.root_path,
                data_dir=context.profile.data_dir,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
                tool_registry=registry,
                tool_evidence_ledger=ledger,
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["filesystem_tools"].status, "OK")
            self.assertEqual(checks["tool_registry"].status, "OK")
            self.assertIn("path_traversal=blocked", checks["filesystem_tools"].detail)
            self.assertGreaterEqual(len(ledger.recent()), 4)

    def test_doctor_permissions_probe_leaves_no_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            report = DoctorRunner(
                workspace=root,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["permissions"].status, "OK")
            self.assertFalse((root / ".chatbot_data" / ".doctor").exists())
            self.assertFalse((root / ".chatbot_data").exists())

    def test_doctor_permissions_probe_preserves_existing_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            data_dir = root / ".chatbot_data" / "project"
            data_dir.mkdir(parents=True)
            marker = data_dir / "memoria.jsonl"
            marker.write_text("{}\n", encoding="utf-8")

            report = DoctorRunner(
                workspace=root,
                data_dir=data_dir,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["permissions"].status, "OK")
            self.assertTrue(data_dir.exists())
            self.assertTrue(marker.exists())
            self.assertEqual(list(data_dir.glob("write_probe_*.tmp")), [])

    def test_doctor_filesystem_tools_do_not_refresh_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("# sample\n", encoding="utf-8")
            ledger = ToolEvidenceLedger.for_data_dir(root / ".chatbot_data" / "project")
            context, inventory, registry = _make_registry(root, ledger)
            refresh_calls: list[bool] = []
            original_refresh = inventory.refresh

            def counting_refresh(*args, **kwargs):
                refresh_calls.append(True)
                return original_refresh(*args, **kwargs)

            inventory.refresh = counting_refresh  # type: ignore[method-assign]

            report = DoctorRunner(
                workspace=context.profile.root_path,
                data_dir=context.profile.data_dir,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
                tool_registry=registry,
                tool_evidence_ledger=ledger,
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["filesystem_tools"].status, "OK")
            self.assertEqual(refresh_calls, [])

    def test_doctor_reports_graph_snapshot_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            report = DoctorRunner(
                workspace=root,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
                graph_snapshot={
                    "backend": "DictGraphBackend",
                    "ready": True,
                    "building": False,
                    "build_aborted": False,
                    "truncated": False,
                    "node_count": 12,
                    "edge_count": 20,
                    "files_tracked": 4,
                },
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["code_graph"].status, "OK")
            self.assertTrue(checks["code_graph"].optional)
            self.assertIn("DictGraphBackend", checks["code_graph"].message)
            self.assertIn("nodos=12", checks["code_graph"].detail)

    def test_doctor_reports_graph_fallback_as_optional_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            report = DoctorRunner(
                workspace=root,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["code_graph"].status, "WARN")
            self.assertTrue(checks["code_graph"].optional)
            self.assertEqual(report.blocking_warn_count, 0)

    def test_doctor_reports_effective_license_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            service = MagicMock()
            service.status.return_value = SimpleNamespace(
                to_dict=lambda: {
                    "status": "active",
                    "effective_edition": "professional",
                    "source": "stored",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "degraded_to_free": False,
                    "messages": [],
                }
            )
            with patch("nexo.licensing.default_license_service", return_value=service):
                report = DoctorRunner(
                    workspace=root,
                    requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                    which=lambda _: None,
                ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["license"].status, "OK")
            self.assertTrue(checks["license"].optional)
            self.assertIn("professional", checks["license"].message)
            self.assertIn("status=active", checks["license"].detail)

    def test_doctor_warns_when_license_degrades_to_free(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            service = MagicMock()
            service.status.return_value = SimpleNamespace(
                to_dict=lambda: {
                    "status": "free",
                    "effective_edition": "free",
                    "source": "stored_invalid",
                    "degraded_to_free": True,
                    "messages": ["firma invalida"],
                }
            )
            with patch("nexo.licensing.default_license_service", return_value=service):
                report = DoctorRunner(
                    workspace=root,
                    requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                    which=lambda _: None,
                ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["license"].status, "WARN")
            self.assertTrue(checks["license"].optional)
            self.assertIn("stored_invalid", checks["license"].detail)
            self.assertEqual(report.blocking_warn_count, 0)

    def test_cli_diagnostic_runtime_wires_tools_ledger_and_graph_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("# sample\n", encoding="utf-8")
            (root / "models.yaml").write_text(
                "\n".join(
                    [
                        "model_selection:",
                        "  mode: auto",
                        "  default_backend: local_default",
                        "local_default:",
                        "  provider: ollama",
                        "  model: llama3",
                        "  enabled: true",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            settings = Settings(workspace_path=root)

            runtime = build_diagnostic_runtime(settings)
            report = DoctorRunner(
                workspace=runtime.project_context.profile.root_path,
                data_dir=runtime.project_context.profile.data_dir,
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
                model_registry=runtime.model_registry,
                provider_registry=runtime.provider_registry,
                selection_snapshot=runtime.selection_snapshot,
                tool_registry=runtime.tool_registry,
                tool_evidence_ledger=runtime.tool_evidence_ledger,
                graph_snapshot=runtime.graph_snapshot,
            ).run()

            checks = {check.name: check for check in report.checks}
            self.assertEqual(checks["filesystem_tools"].status, "OK")
            self.assertEqual(checks["tool_registry"].status, "OK")
            self.assertEqual(checks["tool_evidence"].status, "OK")
            self.assertNotEqual(checks["code_graph"].status, "FAIL")

    def test_tool_status_command_shows_last_real_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("# sample\n", encoding="utf-8")
            ledger = ToolEvidenceLedger.for_data_dir(root / ".chatbot_data" / "project")
            context, inventory, registry = _make_registry(root, ledger)
            registry.execute("read_file", path="README.md", _source="command_context")
            command_context = CommandContext(
                project_context=context,
                inventory=inventory,
                activity_logger=SimpleNamespace(),
                shell_runner=SimpleNamespace(),
                patcher=RepoPatcher(context),
                current_mode="programacion",
                last_task_state=None,
                pending_action=None,
                pending_patch=None,
                max_file_read_chars=2000,
                max_command_output_chars=2000,
                tool_registry=registry,
                tool_evidence_ledger=ledger,
            )

            result = BuiltinCommandPlugin().handle("/tool status", command_context)

            self.assertTrue(result.handled)
            self.assertIn("Ultima tool OK: read_file", result.user_message or "")
            self.assertIn("README.md", result.user_message or "")


class CodeGraphDoctorTests(unittest.TestCase):
    """Sprint 4: /doctor reporta el estado del grafo y JAMAS rompe (siempre opcional)."""

    def _graph_check(self, snapshot):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            report = DoctorRunner(
                workspace=root,
                data_dir=root / ".chatbot_data",
                requests_get=lambda *_, **__: (_ for _ in ()).throw(RuntimeError("offline")),
                which=lambda _: None,
                graph_snapshot=snapshot,
            ).run()
        checks = {check.name: check for check in report.checks}
        self.assertIn("code_graph", checks)
        return checks["code_graph"]

    def test_ready_graph_reports_ok(self) -> None:
        check = self._graph_check({"backend": "DictGraphBackend", "ready": True, "node_count": 42, "edge_count": 10})
        self.assertEqual(check.status, "OK")
        self.assertTrue(check.optional)
        self.assertIn("42", check.detail)

    def test_missing_snapshot_warns_but_is_optional(self) -> None:
        check = self._graph_check(None)
        self.assertEqual(check.status, "WARN")
        self.assertTrue(check.optional)

    def test_build_aborted_reports_warn(self) -> None:
        check = self._graph_check({"backend": "x", "ready": False, "build_aborted": True})
        self.assertEqual(check.status, "WARN")
        self.assertTrue(check.optional)

    def test_building_in_background_is_ok(self) -> None:
        check = self._graph_check({"backend": "x", "ready": False, "building": True})
        self.assertEqual(check.status, "OK")

    def test_malformed_snapshot_never_fails(self) -> None:
        check = self._graph_check({"node_count": "no-soy-int"})
        self.assertNotEqual(check.status, "FAIL")
        self.assertTrue(check.optional)


if __name__ == "__main__":
    unittest.main()
