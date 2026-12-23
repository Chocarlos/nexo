from __future__ import annotations

import unittest

from nexo.jobs import (
    AgentJob,
    JobStatus,
    _int_from_payload,
    can_transition,
    new_job_id,
    utc_now,
)


class TestJobStatusFromValue(unittest.TestCase):
    def test_valid_status_queued(self) -> None:
        self.assertEqual(JobStatus.from_value("queued"), JobStatus.QUEUED)

    def test_valid_status_running(self) -> None:
        self.assertEqual(JobStatus.from_value("running"), JobStatus.RUNNING)

    def test_valid_status_case_insensitive(self) -> None:
        self.assertEqual(JobStatus.from_value("COMPLETED"), JobStatus.COMPLETED)

    def test_invalid_status_raises(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            JobStatus.from_value("invalid_status_xyz")
        self.assertIn("Estado de job invalido", str(ctx.exception))

    def test_empty_raises(self) -> None:
        with self.assertRaises(ValueError):
            JobStatus.from_value("")

    def test_none_raises(self) -> None:
        with self.assertRaises(ValueError):
            JobStatus.from_value(None)


class TestAgentJobPostInit(unittest.TestCase):
    def _base_kwargs(self) -> dict:
        return {
            "job_id": "job_abc123",
            "kind": "dev",
            "objective": "Fix bug",
            "input_query": "Fix the crash",
        }

    def test_valid_job_creates(self) -> None:
        job = AgentJob(**self._base_kwargs())
        self.assertEqual(job.job_id, "job_abc123")

    def test_empty_job_id_raises(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["job_id"] = "   "
        with self.assertRaises(ValueError) as ctx:
            AgentJob(**kwargs)
        self.assertIn("job_id", str(ctx.exception))

    def test_empty_kind_raises(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["kind"] = ""
        with self.assertRaises(ValueError) as ctx:
            AgentJob(**kwargs)
        self.assertIn("kind", str(ctx.exception))

    def test_empty_objective_raises(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["objective"] = "   "
        with self.assertRaises(ValueError) as ctx:
            AgentJob(**kwargs)
        self.assertIn("objective", str(ctx.exception))

    def test_empty_input_query_raises(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["input_query"] = ""
        with self.assertRaises(ValueError) as ctx:
            AgentJob(**kwargs)
        self.assertIn("input_query", str(ctx.exception))

    def test_invalid_status_raises(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["status"] = "not_a_status"
        with self.assertRaises(ValueError):
            AgentJob(**kwargs)


class TestAgentJobFromDict(unittest.TestCase):
    def _base_payload(self) -> dict:
        return {
            "job_id": "job_001",
            "kind": "dev",
            "objective": "Fix bug",
            "input_query": "the bug",
        }

    def test_valid_payload(self) -> None:
        job = AgentJob.from_dict(self._base_payload())
        self.assertEqual(job.job_id, "job_001")
        self.assertEqual(job.kind, "dev")

    def test_missing_job_id_raises(self) -> None:
        payload = self._base_payload()
        del payload["job_id"]
        with self.assertRaises(ValueError) as ctx:
            AgentJob.from_dict(payload)
        self.assertIn("job_id", str(ctx.exception))

    def test_missing_kind_raises(self) -> None:
        payload = self._base_payload()
        del payload["kind"]
        with self.assertRaises(ValueError) as ctx:
            AgentJob.from_dict(payload)
        self.assertIn("kind", str(ctx.exception))

    def test_missing_objective_raises(self) -> None:
        payload = self._base_payload()
        del payload["objective"]
        with self.assertRaises(ValueError) as ctx:
            AgentJob.from_dict(payload)
        self.assertIn("objective", str(ctx.exception))

    def test_missing_input_query_raises(self) -> None:
        payload = self._base_payload()
        del payload["input_query"]
        with self.assertRaises(ValueError) as ctx:
            AgentJob.from_dict(payload)
        self.assertIn("input_query", str(ctx.exception))

    def test_multiple_missing_fields_raises(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            AgentJob.from_dict({})
        self.assertIn("incompleto", str(ctx.exception))

    def test_with_artifacts_dict(self) -> None:
        payload = self._base_payload()
        payload["artifacts"] = {"key": "value"}
        job = AgentJob.from_dict(payload)
        self.assertEqual(job.artifacts, {"key": "value"})

    def test_with_invalid_artifacts_uses_empty(self) -> None:
        payload = self._base_payload()
        payload["artifacts"] = "not_a_dict"
        job = AgentJob.from_dict(payload)
        self.assertEqual(job.artifacts, {})

    def test_with_affected_paths(self) -> None:
        payload = self._base_payload()
        payload["affected_paths"] = ["file1.py", "file2.py"]
        job = AgentJob.from_dict(payload)
        self.assertEqual(job.affected_paths, ("file1.py", "file2.py"))

    def test_approved_at_set(self) -> None:
        payload = self._base_payload()
        payload["approved_at"] = "2026-01-01T00:00:00Z"
        job = AgentJob.from_dict(payload)
        self.assertEqual(job.approved_at, "2026-01-01T00:00:00Z")

    def test_approved_at_none(self) -> None:
        job = AgentJob.from_dict(self._base_payload())
        self.assertIsNone(job.approved_at)


class TestIntFromPayload(unittest.TestCase):
    def test_none_returns_default(self) -> None:
        self.assertEqual(_int_from_payload(None, default=5), 5)

    def test_empty_string_returns_default(self) -> None:
        self.assertEqual(_int_from_payload("", default=3), 3)

    def test_invalid_string_returns_default(self) -> None:
        self.assertEqual(_int_from_payload("not_int", default=7), 7)

    def test_valid_int_returns_int(self) -> None:
        self.assertEqual(_int_from_payload(10, default=0), 10)

    def test_valid_string_int(self) -> None:
        self.assertEqual(_int_from_payload("42", default=0), 42)

    def test_invalid_type_returns_default(self) -> None:
        self.assertEqual(_int_from_payload([1, 2], default=99), 99)


class TestCanTransition(unittest.TestCase):
    def test_queued_to_planning(self) -> None:
        self.assertTrue(can_transition("queued", "planning"))

    def test_queued_to_completed_is_false(self) -> None:
        self.assertFalse(can_transition("queued", "completed"))

    def test_running_to_cancelled(self) -> None:
        self.assertTrue(can_transition("running", "cancelled"))

    def test_completed_to_cancelled_is_false(self) -> None:
        self.assertFalse(can_transition("completed", "cancelled"))


class TestHelpers(unittest.TestCase):
    def test_new_job_id_format(self) -> None:
        jid = new_job_id("test")
        self.assertTrue(jid.startswith("test_"))
        self.assertEqual(len(jid), 5 + 12)

    def test_utc_now_returns_string(self) -> None:
        result = utc_now()
        self.assertIsInstance(result, str)
        self.assertTrue(result.endswith("Z"))


if __name__ == "__main__":
    unittest.main()
