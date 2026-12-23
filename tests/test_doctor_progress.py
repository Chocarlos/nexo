"""Progreso inmediato de `nexo doctor` (NEXO-76o): callback por check y stderr en la CLI."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.doctor import OK, DoctorCheck, DoctorReport, DoctorRunner


class _NoBackend:
    def __call__(self, *args, **kwargs):
        raise ConnectionError("sin backend en tests")


class DoctorProgressTests(unittest.TestCase):
    def test_ollama_and_model_probes_start_together_and_report_in_order(self) -> None:
        ollama_started, model_started, release = threading.Event(), threading.Event(), threading.Event()
        reports, errors, callbacks = [], [], []

        def probe(started, name):
            started.set()
            if not release.wait(10):
                raise AssertionError("probe was not released")
            return DoctorCheck(name, OK, name)

        with tempfile.TemporaryDirectory() as tmp:
            runner = DoctorRunner(workspace=Path(tmp), requests_get=_NoBackend(), which=lambda _: None)

            def run():
                try:
                    reports.append(runner.run(on_check=lambda check: callbacks.append(check.name)))
                except BaseException as exc:
                    errors.append(exc)

            with (
                patch.object(runner, "_check_ollama", side_effect=lambda: probe(ollama_started, "ollama")),
                patch.object(runner, "_check_model", side_effect=lambda: probe(model_started, "model")),
            ):
                worker = threading.Thread(target=run)
                worker.start()
                try:
                    self.assertTrue(ollama_started.wait(5))
                    self.assertTrue(model_started.wait(5), "model probe waited for Ollama to finish")
                finally:
                    release.set()
                    worker.join(5)
                self.assertFalse(worker.is_alive())

        self.assertEqual(errors, [])
        names = [check.name for check in reports[0].checks]
        self.assertEqual(callbacks, names)
        self.assertEqual(names[names.index("ollama") : names.index("ollama") + 2], ["ollama", "model"])

    def test_on_check_receives_every_check_in_report_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            runner = DoctorRunner(
                workspace=Path(temp),
                requests_get=_NoBackend(),
                which=lambda name: None,
            )
            seen: list[DoctorCheck] = []
            report = runner.run(on_check=seen.append)

        self.assertTrue(report.checks)
        self.assertEqual([check.name for check in seen], [check.name for check in report.checks])

    def test_run_without_callback_keeps_previous_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report = DoctorRunner(workspace=Path(temp), requests_get=_NoBackend(), which=lambda name: None).run()
        self.assertIsInstance(report, DoctorReport)


class _FakeRunner:
    def run(self, on_check=None):
        check = DoctorCheck("python", OK, "Python OK")
        if on_check is not None:
            on_check(check)
        return DoctorReport(checks=(check,))


class DoctorCliProgressTests(unittest.TestCase):
    def test_json_stdout_stays_clean_and_progress_goes_to_stderr(self) -> None:
        from nexo import cli as main

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(main, "_build_doctor_runner", return_value=_FakeRunner()),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit),
        ):
            main.main(["doctor", "--json"])

        payload = json.loads(stdout.getvalue())
        self.assertEqual([check["name"] for check in payload["checks"]], ["python"])
        self.assertIn("preparando diagnostico", stderr.getvalue())
        self.assertIn("[OK] python", stderr.getvalue())


class DiagnosticRuntimeSideEffectTests(unittest.TestCase):
    def test_diagnostic_runtime_keeps_real_tools_without_refreshing_inventory(self) -> None:
        from nexo.app_factory import build_diagnostic_runtime
        from nexo.config import Settings
        from nexo.inventory import ProjectInventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("# sample\n", encoding="utf-8")
            with patch.object(
                ProjectInventory, "refresh", side_effect=AssertionError("diagnostic must not index")
            ) as refresh:
                runtime = build_diagnostic_runtime(Settings(workspace_path=root))

            refresh.assert_not_called()
            self.assertIsNotNone(runtime.tool_registry)
            self.assertIsNotNone(runtime.tool_evidence_ledger)
            self.assertTrue(runtime.tool_registry.execute("detect_project_type").ok)
            self.assertTrue(runtime.tool_registry.execute("read_file", path="README.md").ok)
            self.assertFalse(runtime.project_context.profile.index_file.exists())

    def test_diagnostic_runtime_does_not_start_code_graph_build(self) -> None:
        # ProjectMem #0016: el doctor lanzaba el build completo del grafo en un
        # hilo daemon que competia con los checks y retrasaba la salida.
        import threading

        from nexo.app_factory import build_diagnostic_runtime
        from nexo.config import Settings

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
            runtime = build_diagnostic_runtime(Settings(workspace_path=root))

        names = {thread.name for thread in threading.enumerate()}
        self.assertNotIn("code-graph-build", names)
        if runtime.graph_snapshot is not None:
            self.assertFalse(runtime.graph_snapshot.get("building", False))


if __name__ == "__main__":
    unittest.main()
