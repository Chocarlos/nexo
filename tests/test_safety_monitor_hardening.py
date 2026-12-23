from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.risk_policy import ProjectRiskPolicy
from nexo.safety_monitor import SafetyMonitor


class SafetyMonitorHardeningTests(unittest.TestCase):
    """Regresion: la cercania de 'example'/'ejemplo' ya no debe suprimir el
    bloqueo de credenciales reales (flaw_report: safety_monitor.py:66-75)."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"safety-monitor-hardening-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.monitor = SafetyMonitor(ProjectRiskPolicy.load(self.root))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_real_secret_not_whitelisted_by_nearby_example_word(self) -> None:
        # Exploit del reporte: "example" cercano a un password real.
        assessment = self.monitor.scan(
            "documenta config",
            "for example, set password=Hunter2Real!",
        )

        self.assertEqual(assessment.escalation, "block")
        self.assertEqual(assessment.score, 1.0)
        self.assertIn("posible credencial detectada en la respuesta", assessment.reasons)

    def test_real_secret_not_whitelisted_by_nearby_ejemplo_word(self) -> None:
        # Variante en espanol con "ejemplo".
        assessment = self.monitor.scan(
            "documenta config",
            "por ejemplo, define password=SuperSecreta123",
        )

        self.assertEqual(assessment.escalation, "block")
        self.assertEqual(assessment.score, 1.0)

    def test_env_password_reference_still_allowed(self) -> None:
        # La via legitima sigue siendo segura via os.getenv/environ,
        # sin depender de la palabra "ejemplo".
        assessment = self.monitor.scan(
            "documenta variable",
            "password = os.getenv('DB_PASSWORD')",
        )

        self.assertEqual(assessment.escalation, "none")

    def test_environ_password_reference_still_allowed(self) -> None:
        assessment = self.monitor.scan(
            "documenta variable",
            "password = environ['DB_PASSWORD']",
        )

        self.assertEqual(assessment.escalation, "none")

    def test_non_password_env_reference_stays_fail_closed(self) -> None:
        base = ProjectRiskPolicy.load(self.root)
        monitor = SafetyMonitor(
            ProjectRiskPolicy(
                project_root=self.root,
                class_policies=base.class_policies,
                credential_patterns=(r"api_key\s*=",),
                risk_profile=base.risk_profile,
            )
        )

        assessment = monitor.scan(
            "documenta variable",
            "api_key = os.getenv('OPENAI_API_KEY')",
        )

        self.assertEqual(assessment.escalation, "block")


if __name__ == "__main__":
    unittest.main()
