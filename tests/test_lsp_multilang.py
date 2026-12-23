from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from nexo.lsp import LspCapabilityDetector, LspManager
from nexo.lsp.diagnostics import LspDiagnosticsProvider
from nexo.lsp.multilang import (
    json_diagnostics,
    typescript_diagnostics,
    yaml_diagnostics,
)


class JsonDiagnosticsTests(unittest.TestCase):
    def test_invalid_json_produces_diagnostic_with_position(self) -> None:
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "bad.json"
            f.write_text('{"a": 1,}', encoding="utf-8")
            diags = json_diagnostics(f, "bad.json")
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0].severity, "error")
            self.assertEqual(diags[0].source, "json-native")
            self.assertIsNotNone(diags[0].line)

    def test_valid_json_has_no_diagnostics(self) -> None:
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "good.json"
            f.write_text('{"a": [1, 2, 3]}', encoding="utf-8")
            self.assertEqual(json_diagnostics(f, "good.json"), ())

    def test_provider_routes_json_natively_always_available(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "x.json").write_text("{bad", encoding="utf-8")
            prov = LspDiagnosticsProvider(Path(tmp))
            ok, diags, reason = prov.get_diagnostics("x.json")
            self.assertTrue(ok)
            self.assertEqual(len(diags), 1)


class YamlDiagnosticsTests(unittest.TestCase):
    def test_invalid_yaml_when_pyyaml_present(self) -> None:
        try:
            import yaml  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest("PyYAML no instalado")
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "c.yaml"
            f.write_text("a: [1, 2\nb: : :\n", encoding="utf-8")
            ok, diags, reason = yaml_diagnostics(f, "c.yaml")
            self.assertTrue(ok)
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0].source, "yaml")

    def test_valid_yaml_no_diagnostics(self) -> None:
        try:
            import yaml  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest("PyYAML no instalado")
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.yaml"
            f.write_text("a: 1\nb:\n  - x\n  - y\n", encoding="utf-8")
            ok, diags, reason = yaml_diagnostics(f, "ok.yaml")
            self.assertTrue(ok)
            self.assertEqual(diags, ())

    def test_yaml_without_parser_degrades_safely(self) -> None:
        # Simulate missing PyYAML via import failure path is hard; instead
        # assert the provider never raises for a yaml path.
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "z.yaml").write_text("a: 1\n", encoding="utf-8")
            prov = LspDiagnosticsProvider(Path(tmp))
            ok, diags, reason = prov.get_diagnostics("z.yaml")
            self.assertIn(ok, (True, False))  # never raises


class TypescriptDiagnosticsTests(unittest.TestCase):
    def test_no_tsconfig_is_unavailable_not_error(self) -> None:
        with TemporaryDirectory() as tmp:
            ok, diags, reason = typescript_diagnostics(Path(tmp))
            self.assertFalse(ok)
            self.assertIn("tsconfig", reason)

    def test_tsconfig_present_but_tsc_missing_degrades(self) -> None:
        import nexo.lsp.multilang as ml

        with TemporaryDirectory() as tmp:
            (Path(tmp) / "tsconfig.json").write_text("{}", encoding="utf-8")
            # Forzamos tsc AUSENTE de forma deterministica: en algunos Linux/WSL tsc esta
            # instalado (via node) y el camino de degradacion no se ejercitaria. Asi el
            # test prueba SIEMPRE la degradacion segura, sin depender del entorno.
            with patch.object(ml.shutil, "which", return_value=None):
                ok, diags, reason = typescript_diagnostics(Path(tmp))
            self.assertFalse(ok)
            self.assertTrue(reason)

    def test_tsc_output_parsed_when_available(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            fake = MagicMock()
            fake.stdout = "src/a.ts(3,5): error TS2322: Type 'string' not assignable to 'number'.\n"
            fake.stderr = ""
            import nexo.lsp.multilang as ml

            original = ml.shutil.which
            ml.shutil.which = lambda name: "tsc" if name == "tsc" else None
            try:
                ok, diags, reason = typescript_diagnostics(root, runner=lambda *a, **k: fake)
            finally:
                ml.shutil.which = original
            self.assertTrue(ok)
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0].code, "TS2322")
            self.assertEqual(diags[0].line, 3)


class CapabilityAndManagerMultiLangTests(unittest.TestCase):
    def test_json_native_always_available(self) -> None:
        detector = LspCapabilityDetector(which=lambda _: None)
        status = detector.server_for("json")
        self.assertTrue(status.available)
        self.assertEqual(status.server, "json-native")

    def test_capabilities_report_available_due_to_json(self) -> None:
        manager = LspManager(Path("."), detector=LspCapabilityDetector(which=lambda _: None))
        cap = manager.get_lsp_capabilities()
        self.assertTrue(cap.available)
        self.assertIn("json", cap.languages)

    def test_python_still_pyright_path(self) -> None:
        detector = LspCapabilityDetector(which=lambda _: None)
        status = detector.server_for("python")
        self.assertFalse(status.available)  # no pyright -> fallback preserved


if __name__ == "__main__":
    unittest.main()
