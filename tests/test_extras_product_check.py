from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo import __version__
from nexo.beta_readiness import PASS, _extras_check
from nexo.extras import ExtraManager


class ExtrasProductCheckTests(unittest.TestCase):
    def test_product_check_reports_optional_empty_state(self) -> None:
        with TemporaryDirectory() as temp:
            check = _extras_check(Path(temp))
            self.assertEqual(check.status, PASS)
            self.assertTrue(check.optional)

    def test_product_check_fails_tampered_installed_extra(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "demo.zip"
            import zipfile

            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps({"id": "demo", "version": "1", "core_version": __version__, "description": "demo"}),
                )
                bundle.writestr("payload.txt", "ok")
            record = ExtraManager(root).install(archive)
            (record.root / "payload.txt").write_text("tampered", encoding="utf-8")
            check = _extras_check(root)
            self.assertEqual(check.status, "FAIL")


if __name__ == "__main__":
    unittest.main()
