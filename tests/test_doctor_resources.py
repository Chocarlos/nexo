"""Tests for I10.2: observable RAM/VRAM and resource pressure reporting in nexo doctor."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.doctor import FAIL, OK, WARN, DoctorRunner


class DoctorHardwareResourcesTests(unittest.TestCase):
    def test_real_hardware_probe_runs_without_fabricating_vram(self) -> None:
        with TemporaryDirectory() as tmp:
            report = DoctorRunner(workspace=Path(tmp), requests_get=None, which=lambda _x: None).run()
        by_name = {check.name: check for check in report.checks}
        self.assertIn("hardware_resources", by_name)
        hw = by_name["hardware_resources"]
        self.assertIn(hw.status, {OK, WARN})
        self.assertNotEqual(hw.status, FAIL)
        self.assertIn("cpu_cores=", hw.detail)
        self.assertIn("pressure=", hw.detail)
        # Render text and JSON payload keep explicit resource fields.
        text = report.render(color=False)
        self.assertIn("Hardware local", text if "Hardware local" in text else hw.message)
        parsed = json.loads(json.dumps(report.to_dict()))
        self.assertTrue(any(c["name"] == "hardware_resources" for c in parsed["checks"]))

    def test_unknown_counters_never_invent_values_and_state_reason(self) -> None:
        with TemporaryDirectory() as tmp:
            runner = DoctorRunner(
                workspace=Path(tmp),
                which=lambda _x: None,
                hardware_probe=lambda: {
                    "platform": "linux",
                    "cpu_cores": 8,
                    "ram_total_mb": None,
                    "ram_available_mb": None,
                    "ram_status": "unknown",
                    "gpus": [],
                    "vram_status": "unknown",
                    "vram_reason": "sin nvidia-smi en el entorno",
                },
            )
            report = runner.run()
        hw = next(c for c in report.checks if c.name == "hardware_resources")
        self.assertEqual(hw.status, WARN)
        self.assertTrue(hw.optional)
        self.assertIn("RAM no observable", hw.message)
        self.assertIn("ram=unknown", hw.detail)
        self.assertIn("vram=unknown", hw.detail)
        self.assertIn("sin nvidia-smi", hw.detail)

    def test_high_ram_or_vram_pressure_emits_blocking_warning(self) -> None:
        with TemporaryDirectory() as tmp:
            runner = DoctorRunner(
                workspace=Path(tmp),
                which=lambda _x: None,
                hardware_probe=lambda: {
                    "platform": "win32",
                    "cpu_cores": 12,
                    "ram_total_mb": 16384,
                    "ram_available_mb": 512,
                    "ram_status": "measured",
                    "gpus": [{"name": "RTX Test", "vram_total_mb": 8192, "vram_free_mb": 400}],
                    "vram_status": "measured",
                },
            )
            report = runner.run()
        hw = next(c for c in report.checks if c.name == "hardware_resources")
        self.assertEqual(hw.status, WARN)
        self.assertFalse(hw.optional)
        self.assertIn("Presion de recursos alta", hw.message)
        self.assertIn("pressure=high", hw.detail)
        self.assertIn("RTX Test:400/8192 MB", hw.detail)

    def test_healthy_measured_ram_and_gpu_report_ok_with_low_pressure(self) -> None:
        with TemporaryDirectory() as tmp:
            runner = DoctorRunner(
                workspace=Path(tmp),
                which=lambda _x: None,
                hardware_probe=lambda: {
                    "platform": "win32",
                    "cpu_cores": 16,
                    "ram_total_mb": 32768,
                    "ram_available_mb": 20480,
                    "ram_status": "measured",
                    "gpus": [{"name": "RTX 4090", "vram_total_mb": 24576, "vram_free_mb": 20000}],
                    "vram_status": "measured",
                },
            )
            report = runner.run()
        hw = next(c for c in report.checks if c.name == "hardware_resources")
        self.assertEqual(hw.status, OK)
        self.assertIn("20480/32768 MB", hw.message)
        self.assertIn("pressure=low", hw.detail)


if __name__ == "__main__":
    unittest.main()
