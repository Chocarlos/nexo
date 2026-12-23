from __future__ import annotations

import re
import unittest
from pathlib import Path

import nexo


class VersionSingleSourceTests(unittest.TestCase):
    def test_pyproject_version_matches_package_version(self) -> None:
        # nexo.__version__ es la fuente unica de verdad; pyproject debe coincidir
        # para que el paquete instalado, el CLI (nexo --version) y el build no
        # divergan. Antes la version estaba hardcodeada por duplicado (pyproject +
        # main.CLI_VERSION) y un bump podia dejarlas desincronizadas sin que el gate
        # lo notara.
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
        self.assertIsNotNone(match, "no se encontro 'version = \"...\"' en pyproject.toml")
        assert match is not None  # estrechar el tipo para los type-checkers
        self.assertEqual(match.group(1), nexo.__version__)

    def test_cli_version_uses_package_version(self) -> None:
        from nexo import cli as main

        self.assertEqual(main.CLI_VERSION, nexo.__version__)

    def test_desktop_package_version_matches_package_version(self) -> None:
        import json

        desktop_pkg = Path(__file__).resolve().parents[1] / "desktop" / "package.json"
        if desktop_pkg.is_file():
            payload = json.loads(desktop_pkg.read_text(encoding="utf-8"))
            self.assertEqual(payload.get("version"), nexo.__version__)


if __name__ == "__main__":
    unittest.main()
