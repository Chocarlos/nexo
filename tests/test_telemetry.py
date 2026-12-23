from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nexo.telemetry import TechnicalTelemetry


class TechnicalTelemetryTests(unittest.TestCase):
    def test_disabled_by_default_and_no_file_is_created(self) -> None:
        with TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            telemetry = TechnicalTelemetry(Path(temp))
            self.assertFalse(telemetry.record("diagnostics_built", {"status": "ok"}))
            self.assertFalse(telemetry.path.exists())

    def test_opt_in_writes_allowlisted_technical_fields_only(self) -> None:
        with TemporaryDirectory() as temp, patch.dict(os.environ, {"NEXO_DIAGNOSTICS_ENABLED": "1"}, clear=True):
            telemetry = TechnicalTelemetry(Path(temp))
            self.assertTrue(
                telemetry.record(
                    "diagnostics_built",
                    {
                        "status": "ok",
                        "lsp_count": 3,
                        "prompt": "must not be exported",
                        "path": str(Path(temp) / "secret.py"),
                    },
                )
            )
            payload = json.loads(telemetry.path.read_text(encoding="utf-8"))
            self.assertEqual(payload["event"], "diagnostics_built")
            self.assertEqual(payload["fields"], {"status": "ok", "lsp_count": 3})
            self.assertNotIn("prompt", telemetry.path.read_text(encoding="utf-8"))

    def test_unwritable_local_folder_drops_the_event_instead_of_raising(self) -> None:
        # docs/diagnostics-telemetry: sin carpeta local escribible el evento se descarta y el diagnostico sigue.
        with TemporaryDirectory() as temp, patch.dict(os.environ, {"NEXO_DIAGNOSTICS_ENABLED": "1"}, clear=True):
            telemetry = TechnicalTelemetry(Path(temp))
            telemetry.path = Path(temp) / "blocked" / "diagnostics" / "events.jsonl"
            (Path(temp) / "blocked").write_text("un archivo donde deberia haber una carpeta", encoding="utf-8")
            self.assertFalse(telemetry.record("diagnostics_built", {"status": "ok"}))
            self.assertFalse(telemetry.path.exists())

    def test_write_failure_after_the_folder_exists_also_drops_the_event(self) -> None:
        with TemporaryDirectory() as temp, patch.dict(os.environ, {"NEXO_DIAGNOSTICS_ENABLED": "1"}, clear=True):
            telemetry = TechnicalTelemetry(Path(temp))
            with patch("nexo.telemetry.os.replace", side_effect=PermissionError("denegado")):
                self.assertFalse(telemetry.record("diagnostics_built", {"status": "ok"}))
            self.assertEqual(list(telemetry.path.parent.glob("telemetry-*.jsonl")), [])

    def test_unknown_event_is_rejected(self) -> None:
        with TemporaryDirectory() as temp, patch.dict(os.environ, {"NEXO_DIAGNOSTICS_ENABLED": "1"}, clear=True):
            self.assertFalse(TechnicalTelemetry(Path(temp)).record("raw_logs", {"count": 1}))


if __name__ == "__main__":
    unittest.main()
