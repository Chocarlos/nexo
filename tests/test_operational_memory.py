from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.agent_runtime import RuntimeScheduler
from nexo.jobs import AgentJob
from nexo.operational_memory import OperationalMemory


class OperationalMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"operational-memory-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_repeated_failure_becomes_stable_memory(self) -> None:
        memory = OperationalMemory(self.root / "operational_memory.json")

        memory.record_failure(module_path="chatbot/router.py", error_signature="AssertionError: boom", rollback=True)
        pattern = memory.record_failure(
            module_path="chatbot/router.py",
            error_signature="AssertionError: boom",
            rollback=True,
        )

        self.assertTrue(pattern.stable)
        self.assertEqual(len(memory.stable_failures()), 1)
        self.assertIn("chatbot/router.py", memory.render_failures())

    def test_operational_memory_changes_scheduler_decision(self) -> None:
        memory = OperationalMemory(self.root / "operational_memory.json")
        memory.record_failure(module_path="chatbot/retrieval.py", error_signature="FAIL", rollback=True)
        memory.record_failure(module_path="chatbot/retrieval.py", error_signature="FAIL", rollback=True)
        scheduler = RuntimeScheduler(memory)
        ordinary = AgentJob.create(
            kind="debug", objective="fix ordinary", input_query="q", affected_paths=("chatbot/core.py",)
        )
        risky = AgentJob.create(
            kind="debug", objective="fix risky", input_query="q", affected_paths=("chatbot/retrieval.py",)
        )

        selected = scheduler.select_next((ordinary, risky))

        self.assertIsNotNone(selected)
        self.assertEqual(selected.job_id, risky.job_id)

    def test_operational_memory_persists_snapshot(self) -> None:
        path = self.root / "operational_memory.json"
        memory = OperationalMemory(path)
        memory.record_repair(module_path="chatbot/core.py", change_type="repair_loop", tests_passed=True, attempts=2)

        reloaded = OperationalMemory(path)

        self.assertEqual(reloaded.snapshot().repair_patterns[0].module_path, "chatbot/core.py")
        self.assertGreater(reloaded.snapshot().repair_patterns[0].confidence, 0.0)

    def test_corrupt_numeric_fields_do_not_abort_load(self) -> None:
        path = self.root / "operational_memory.json"
        path.write_text(
            json.dumps(
                {
                    "failure_patterns": [
                        {
                            "module_path": "chatbot/router.py",
                            "error_signature": "boom",
                            "frequency": {"bad": True},
                            "failed_fix_count": "bad",
                            "observed_count": None,
                            "expires_after_days": "bad",
                        }
                    ],
                    "repair_patterns": [
                        {
                            "module_path": "chatbot/core.py",
                            "change_type": "repair",
                            "attempts": "bad",
                            "confidence": "bad",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        memory = OperationalMemory(path)
        snapshot = memory.snapshot()

        self.assertEqual(snapshot.failure_patterns[0].frequency, 1)
        self.assertEqual(snapshot.failure_patterns[0].failed_fix_count, 0)
        self.assertEqual(snapshot.failure_patterns[0].expires_after_days, 90)
        self.assertEqual(snapshot.repair_patterns[0].attempts, 1)
        self.assertEqual(snapshot.repair_patterns[0].confidence, 0.0)

    def test_operational_memory_retries_atomic_replace_on_windows_permission_error(self) -> None:
        path = self.root / "operational_memory.json"
        memory = OperationalMemory(path)
        real_replace = __import__("os").replace
        calls = {"count": 0}

        def flaky_replace(src, dst):
            calls["count"] += 1
            if calls["count"] == 1:
                raise PermissionError("locked")
            return real_replace(src, dst)

        with patch("nexo.storage.os.replace", side_effect=flaky_replace):
            memory.record_failure(module_path="chatbot/router.py", error_signature="FAIL", rollback=True)

        self.assertGreaterEqual(calls["count"], 2)
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
