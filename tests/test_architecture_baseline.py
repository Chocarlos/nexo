from __future__ import annotations

import unittest
from pathlib import Path


class ArchitectureBaselineContractTests(unittest.TestCase):
    def test_architecture_baseline_is_linked_and_actionable(self) -> None:
        root = Path(__file__).resolve().parents[1]
        baseline = (root / "docs" / "contracts" / "architecture-baseline.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")

        self.assertIn("architecture-baseline.md", readme)
        self.assertIn("nexo/http_handlers/payloads.py", baseline)
        self.assertIn("nexo/runtime/lifecycle.py", baseline)
        self.assertIn("Ciclos tolerados como baseline", baseline)
        self.assertIn("No introducir ciclos nuevos", baseline)

    def test_editor_mcp_docs_show_explicit_tool_opt_in(self) -> None:
        root = Path(__file__).resolve().parents[1]
        editors = root / "integrations" / "editors"
        # README.md es la version en espanol (principal); README.en.md su par en ingles.
        opt_in = {
            "README.md": "deben pasar `--enable` de forma explícita",
            "README.en.md": "must pass `--enable` explicitly",
        }
        for name, phrase in opt_in.items():
            with self.subTest(readme=name):
                docs = (editors / name).read_text(encoding="utf-8")
                self.assertIn(phrase, docs)
                self.assertIn("python -m nexo.mcp_server --workspace . --enable", docs)
                self.assertIn('"--workspace", ".", "--enable"', docs)


if __name__ == "__main__":
    unittest.main()
