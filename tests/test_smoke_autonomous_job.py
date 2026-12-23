from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests

from scripts import smoke_autonomous_job


class SmokeAutonomousJobTests(unittest.TestCase):
    def test_missing_ollama_skips_cleanly(self) -> None:
        with patch.object(sys, "argv", ["smoke_autonomous_job.py", "--workspace", "."]):
            with patch("scripts.smoke_autonomous_job.requests.get", side_effect=requests.ConnectionError("offline")):
                self.assertEqual(smoke_autonomous_job.main(), 0)

    def test_completed_job_returns_success(self) -> None:
        class _Response:
            @staticmethod
            def raise_for_status() -> None:
                return None

        class _Runtime:
            def __init__(self) -> None:
                self.ticks = 0
                self.job = SimpleNamespace(job_id="job_smoke")
                self.created_kwargs = {}

            def create_job(self, **kwargs):
                self.created_kwargs = kwargs
                return self.job

            def tick(self) -> None:
                self.ticks += 1

            def get_job(self, _job_id):
                status = "completed" if self.ticks >= 1 else "running"
                return SimpleNamespace(
                    job_id="job_smoke",
                    status=status,
                    blocked_reason="",
                    final_result="Reporte listo.",
                )

        engine = SimpleNamespace(agent_runtime=_Runtime())

        with patch.object(sys, "argv", ["smoke_autonomous_job.py", "--workspace", "."]):
            with patch("scripts.smoke_autonomous_job.requests.get", return_value=_Response()):
                with patch("scripts.smoke_autonomous_job.ChatbotEngine._create_for_project", return_value=engine):
                    self.assertEqual(smoke_autonomous_job.main(), 0)

        actions = engine.agent_runtime.created_kwargs["artifacts"]["actions"]
        self.assertEqual([action["action_type"] for action in actions], ["read_file", "final_report"])


if __name__ == "__main__":
    unittest.main()
