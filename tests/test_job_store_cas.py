from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.storage import JobRevisionConflictError, JobStore


class JobStoreCasTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self._tmp.name) / "jobs")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_legacy_job_dict_without_revision_loads_as_zero_and_increments(self) -> None:
        legacy_payload = {
            "job_id": "job_legacy01",
            "kind": "task",
            "objective": "Compatibilidad",
            "input_query": "x",
            "status": JobStatus.QUEUED.value,
            "artifacts": {"legacy_note": "keep"},
        }
        job = AgentJob.from_dict(legacy_payload)
        self.assertEqual(job.revision, 0)
        self.store.save(job)
        updated = self.store.update(job.with_runtime_payload(artifacts={"new_key": 1}))
        self.assertEqual(updated.revision, 1)
        self.assertEqual(self.store.get("job_legacy01").artifacts["legacy_note"], "keep")

    def test_cas_strict_revision_conflict_and_key_owned_delta_projection(self) -> None:
        job = self.store.create(AgentJob.create(kind="task", objective="cas", input_query="q"))
        self.assertEqual(job.revision, 1)

        with self.assertRaises(JobRevisionConflictError):
            self.store.update(job, expected_revision=0)

        p1 = self.store.project_artifacts_delta(
            job.job_id,
            {"alpha": 10},
            owned_keys={"alpha"},
            expected_revision=1,
            cursor={"writer_a": 1},
        )
        self.assertEqual(p1.revision, 2)

        with self.assertRaises(JobRevisionConflictError):
            self.store.project_artifacts_delta(
                job.job_id,
                {"beta": 37},
                owned_keys={"beta"},
                expected_revision=1,
            )

        p2 = self.store.project_artifacts_delta(
            job.job_id,
            {"beta": 37},
            owned_keys={"beta"},
            expected_revision=2,
            cursor={"writer_b": 2},
        )
        self.assertEqual(p2.revision, 3)
        self.assertEqual(p2.artifacts["alpha"], 10)
        self.assertEqual(p2.artifacts["beta"], 37)
        self.assertEqual(p2.artifacts["_projection_cursors"], {"writer_a": 1, "writer_b": 2})

    def test_stale_generation_cannot_checkpoint_or_finalize_or_release_lock(self) -> None:
        job = self.store.create(AgentJob.create(kind="task", objective="lease", input_query="q"))
        claimed1 = self.store.claim_runtime_lock(job.job_id, "rt_a", ttl_seconds=0.01)
        self.assertIsNotNone(claimed1)
        assert claimed1 is not None
        gen1 = int(claimed1.artifacts["runtime_lock"]["generation"])

        # Simulate concurrent artifact update while rt_a owns lock, then reclaim after expiry.
        self.store.project_artifacts_delta(job.job_id, {"side": "kept"}, owned_keys={"side"})
        import time

        time.sleep(0.05)
        claimed2 = self.store.claim_runtime_lock(job.job_id, "rt_b", ttl_seconds=30.0)
        self.assertIsNotNone(claimed2)
        assert claimed2 is not None
        gen2 = int(claimed2.artifacts["runtime_lock"]["generation"])
        self.assertGreater(gen2, gen1)

        self.assertFalse(self.store.checkpoint_runtime_job(claimed1, "rt_a", gen1))
        self.assertIsNone(self.store.save_and_release_runtime_lock(claimed1, "rt_a", gen1))
        called = False

        def finalizer(item: AgentJob) -> AgentJob:
            nonlocal called
            called = True
            return replace(item, status=JobStatus.COMPLETED.value)

        self.assertIsNone(self.store.finalize_and_release_runtime_lock(claimed1, "rt_a", gen1, finalizer))
        self.assertFalse(called)
        self.assertIsNone(self.store.release_runtime_lock(job.job_id, "rt_a", gen1))

        # Active rt_b generation succeeds and preserves concurrent "side" artifact.
        done = self.store.finalize_and_release_runtime_lock(
            replace(claimed2, status=JobStatus.COMPLETED.value),
            "rt_b",
            gen2,
            lambda item: item,
        )
        self.assertIsNotNone(done)
        assert done is not None
        self.assertEqual(done.artifacts["side"], "kept")
        self.assertNotIn("runtime_lock", done.artifacts)
