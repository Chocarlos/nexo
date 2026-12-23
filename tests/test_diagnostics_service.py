from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from nexo.diagnostics import DiagnosticsService
from nexo.lsp import LspCapabilityDetector, LspManager
from nexo.patch_record import PatchRecord, PatchRecordStore


class DiagnosticsServiceTests(unittest.TestCase):
    def test_builds_full_report_with_safe_degradation(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            service = DiagnosticsService(project_root=root)
            report = service.build()
            data = report.to_dict()
            self.assertEqual(
                sorted(data.keys()),
                ["lsp", "patches", "security", "tests", "validation", "workspace"],
            )
            # JSON native keeps LSP capability available; diagnostics are
            # simply not executed by default (run_lsp=False).
            self.assertTrue(data["lsp"]["available"])
            self.assertIn("no ejecutados", data["lsp"]["fallback_reason"])
            self.assertIn("python", data["workspace"]["detected_stack"])
            self.assertFalse(data["tests"]["available"])
            self.assertEqual(data["patches"]["rolled_back_count"], 0)

    def test_patches_section_reads_patch_record_store(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PatchRecordStore.for_data_dir(root)
            store.record(
                PatchRecord.create(
                    mission_id="m1",
                    affected_paths=("a.py",),
                    pre_patch_hash={},
                    post_patch_hash={},
                    risk_class="FILE_WRITE",
                ).with_rollback(status="rolled_back", reason="tests failed")
            )
            service = DiagnosticsService(project_root=root, patch_record_store=store)
            report = service.build().to_dict()
            self.assertEqual(report["patches"]["rolled_back_count"], 1)
            self.assertEqual(len(report["patches"]["recent_patch_records"]), 1)

    def test_validation_and_tests_from_latest_job(self) -> None:
        job = MagicMock()
        job.job_id = "job_x"
        job.updated_at = "2026-05-18T00:00:00Z"
        job.artifacts = {
            "validation_level": {
                "required_level": 3,
                "satisfied": False,
                "missing": ["tests relevantes en verde"],
            },
            "test_failure_classification": {
                "passed": 10,
                "introduced": ["t_new"],
                "preexisting": ["t_old"],
            },
        }
        runtime = MagicMock()
        runtime.list_jobs.return_value = [job]
        runtime.pending_approvals.return_value = []
        with TemporaryDirectory() as tmp:
            service = DiagnosticsService(project_root=Path(tmp), runtime=runtime)
            report = service.build().to_dict()
            self.assertEqual(report["validation"]["required_level"], 3)
            self.assertFalse(report["validation"]["passed"])
            self.assertEqual(report["tests"]["introduced_failures"], ["t_new"])
            self.assertEqual(report["tests"]["preexisting_failures"], ["t_old"])

    def test_lsp_section_runs_when_requested_and_available(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            detector = LspCapabilityDetector(which=lambda name: "pyright" if name == "pyright" else None)
            manager = LspManager(root, detector=detector)
            manager.get_workspace_diagnostics = MagicMock(  # type: ignore[method-assign]
                return_value=type("R", (), {"available": True, "payload": (), "fallback_reason": ""})()
            )
            service = DiagnosticsService(project_root=root, lsp_manager=manager)
            report = service.build(run_lsp=True).to_dict()
            self.assertTrue(report["lsp"]["available"])

    def test_no_secret_leakage_in_report(self) -> None:
        runtime = MagicMock()
        job = MagicMock()
        job.job_id = "j"
        job.updated_at = ""
        job.artifacts = {"git_status_summary": "token=ghp_aaaaaaaaaaaaaaaaaaaa"}
        runtime.list_jobs.return_value = [job]
        runtime.pending_approvals.return_value = []
        with TemporaryDirectory() as tmp:
            service = DiagnosticsService(project_root=Path(tmp), runtime=runtime)
            text = str(service.build().to_dict())
            self.assertNotIn("ghp_aaaaaaaaaaaaaaaaaaaa", text)


if __name__ == "__main__":
    unittest.main()
