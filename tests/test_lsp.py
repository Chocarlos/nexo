from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from nexo.agent_runtime import AgentRuntime
from nexo.lsp import (
    LspCapabilityDetector,
    LspDiagnosticsProvider,
    LspManager,
    language_for_path,
    parse_pyright_json,
    parse_pyright_result,
)


class CapabilityDetectorTests(unittest.TestCase):
    def test_no_external_servers_still_has_native_json(self) -> None:
        # JSON is validated natively (stdlib), so capability is "available"
        # even with zero external language servers installed. Every other
        # language must report unavailable with a reason.
        detector = LspCapabilityDetector(which=lambda _: None)
        report = detector.report()
        self.assertTrue(report.available)
        self.assertEqual(tuple(report.languages), ("json",))
        non_json = [s for s in report.servers if s.language != "json"]
        self.assertTrue(all(not s.available for s in non_json))
        json_status = next(s for s in report.servers if s.language == "json")
        self.assertTrue(json_status.available)
        self.assertEqual(json_status.server, "json-native")

    def test_detects_installed_pyright(self) -> None:
        detector = LspCapabilityDetector(which=lambda name: "/usr/bin/pyright" if name == "pyright" else None)
        status = detector.server_for("python")
        self.assertTrue(status.available)
        self.assertEqual(status.server, "pyright")
        self.assertTrue(detector.is_available("python"))
        self.assertTrue(detector.is_available("chatbot/core.py"))

    def test_language_for_path(self) -> None:
        self.assertEqual(language_for_path("a/b.py"), "python")
        self.assertEqual(language_for_path("x.ts"), "typescript")
        self.assertEqual(language_for_path("src/lib.rs"), "rust")
        self.assertEqual(language_for_path("cmd/main.go"), "go")
        self.assertEqual(language_for_path("y.unknownext"), "")

    def test_unknown_language(self) -> None:
        detector = LspCapabilityDetector(which=lambda _: None)
        status = detector.server_for("cobol")
        self.assertFalse(status.available)


class PyrightParserTests(unittest.TestCase):
    def test_empty_and_garbage_tolerated(self) -> None:
        self.assertEqual(parse_pyright_json("", Path(".")), ())
        self.assertEqual(parse_pyright_json("not json", Path(".")), ())
        self.assertEqual(parse_pyright_json("[]", Path(".")), ())

    def test_parses_general_diagnostics_with_1based_positions(self) -> None:
        raw = (
            '{"generalDiagnostics":[{"file":"x.py","severity":"error",'
            '"message":"boom","rule":"reportUndefinedVariable",'
            '"range":{"start":{"line":4,"character":2}}}]}'
        )
        diags = parse_pyright_json(raw, Path("."))
        self.assertEqual(len(diags), 1)
        d = diags[0]
        self.assertEqual(d.line, 5)
        self.assertEqual(d.column, 3)
        self.assertEqual(d.severity, "error")
        self.assertEqual(d.code, "reportUndefinedVariable")
        self.assertEqual(d.source, "pyright")

    def test_parse_result_distinguishes_valid_empty_from_invalid_output(self) -> None:
        valid = parse_pyright_result('{"generalDiagnostics":[]}', Path("."))
        self.assertTrue(valid.parsed_ok)
        self.assertEqual(valid.diagnostics, ())

        for raw in ("", "{", "not json", "[]", '{"summary":{}}'):
            with self.subTest(raw=raw):
                invalid = parse_pyright_result(raw, Path("."))
                self.assertFalse(invalid.parsed_ok)
                self.assertTrue(invalid.failure_reason)


class LspManagerFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.detector = LspCapabilityDetector(which=lambda _: None)

    def test_capabilities_native_json_only_no_exception(self) -> None:
        manager = LspManager(Path("."), detector=self.detector)
        cap = manager.get_lsp_capabilities()
        # JSON native keeps capability available; python stays unavailable.
        self.assertTrue(cap.available)
        self.assertIn("json", cap.languages)
        self.assertFalse(manager.is_lsp_available("python"))

    def test_diagnostics_degrade_safely(self) -> None:
        manager = LspManager(Path("."), detector=self.detector)
        result = manager.get_diagnostics("chatbot/core.py")
        self.assertFalse(result.available)
        self.assertTrue(result.fallback_reason)
        self.assertEqual(result.payload, ())

    def test_navigation_degrades_safely(self) -> None:
        manager = LspManager(Path("."), detector=self.detector)
        for result in (
            manager.goto_definition("a.py", 1, 1),
            manager.find_references("symbol"),
            manager.workspace_symbols("q"),
            manager.document_symbols("a.py"),
            manager.hover("a.py", 1, 1),
        ):
            self.assertFalse(result.available)
            self.assertTrue(result.fallback_reason)

    def test_diagnostics_with_mocked_pyright(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "m.py").write_text("x = undefined\n", encoding="utf-8")
            detector = LspCapabilityDetector(which=lambda name: "pyright" if name == "pyright" else None)
            fake = MagicMock()
            fake.stdout = (
                '{"generalDiagnostics":[{"file":"'
                + str(root / "m.py").replace("\\", "\\\\")
                + '","severity":"error","message":"undefined","range":{"start":{"line":0,"character":4}}}]}'
            )
            provider = LspDiagnosticsProvider(root, detector=detector, runner=lambda *a, **k: fake)
            ok, diags, reason = provider.get_diagnostics("m.py")
            self.assertTrue(ok)
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0].severity, "error")

    def test_diagnostics_provider_handles_runner_failure(self) -> None:
        detector = LspCapabilityDetector(which=lambda name: "pyright" if name == "pyright" else None)

        def boom(*a, **k):
            raise OSError("pyright crashed")

        provider = LspDiagnosticsProvider(Path("."), detector=detector, runner=boom)
        ok, diags, reason = provider.get_workspace_diagnostics()
        self.assertFalse(ok)
        self.assertIn("pyright", reason)

    def test_pyright_nonzero_with_valid_json_keeps_diagnostics(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            detector = LspCapabilityDetector(which=lambda name: "pyright" if name == "pyright" else None)
            fake = MagicMock()
            fake.returncode = 1
            fake.stdout = (
                '{"generalDiagnostics":[{"file":"'
                + str(root / "m.py").replace("\\", "\\\\")
                + '","severity":"error","message":"undefined","range":{"start":{"line":0,"character":0}}}]}'
            )
            fake.stderr = "type errors"
            provider = LspDiagnosticsProvider(root, detector=detector, runner=lambda *a, **k: fake)

            ok, diags, reason = provider.get_workspace_diagnostics()

            self.assertTrue(ok)
            self.assertEqual(len(diags), 1)
            self.assertEqual(reason, "")

    def test_invalid_pyright_outputs_are_not_reported_as_clean_success(self) -> None:
        detector = LspCapabilityDetector(which=lambda name: "pyright" if name == "pyright" else None)
        for stdout in ("", "{", "not json", "[]", '{"summary":{}}'):
            with self.subTest(stdout=stdout):
                fake = MagicMock(returncode=0, stdout=stdout, stderr="")
                provider = LspDiagnosticsProvider(
                    Path("."), detector=detector, runner=lambda *a, _fake=fake, **k: _fake
                )
                ok, diags, reason = provider.get_workspace_diagnostics()
                self.assertFalse(ok)
                self.assertEqual(diags, ())
                self.assertTrue(reason)

    def test_pyright_timeout_and_process_error_are_observable_failures(self) -> None:
        detector = LspCapabilityDetector(which=lambda name: "pyright" if name == "pyright" else None)

        def timeout(*a, **k):
            raise subprocess.TimeoutExpired(cmd="pyright", timeout=1)

        timeout_provider = LspDiagnosticsProvider(Path("."), detector=detector, runner=timeout, timeout_seconds=1)
        ok, _, reason = timeout_provider.get_workspace_diagnostics()
        self.assertFalse(ok)
        self.assertIn("timeout", reason)

        def crashed(*a, **k):
            raise subprocess.SubprocessError("crash")

        crash_provider = LspDiagnosticsProvider(Path("."), detector=detector, runner=crashed)
        ok, _, reason = crash_provider.get_workspace_diagnostics()
        self.assertFalse(ok)
        self.assertIn("fallo", reason)


class LspRuntimeRootTests(unittest.TestCase):
    def test_agent_runtime_uses_project_root_not_data_dir_parent_for_lsp(self) -> None:
        with TemporaryDirectory(prefix="repo with spaces ") as tmp:
            project_root = Path(tmp)
            data_dir = project_root / ".chatbot_data" / "project 1"
            runtime = AgentRuntime.for_project(project_root=project_root, data_dir=data_dir)

            lsp_root = runtime.executor.validation_gate.lsp_manager.project_root

            self.assertEqual(lsp_root, project_root.resolve())
            self.assertNotEqual(lsp_root.name, ".chatbot_data")
            self.assertEqual(runtime.job_store.jobs_dir.resolve(), (data_dir / "jobs").resolve())


if __name__ == "__main__":
    unittest.main()
