from __future__ import annotations

import json
import shutil
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.agent_runtime import JobStore
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.storage import _lock_generation, _redact_job_payload, _runtime_lock_expired


class JobStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"job-store-{uuid4().hex}"
        self.jobs_dir = self.root / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.jobs_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_job_store_persists_job(self) -> None:
        job = AgentJob.create(kind="debug_fix", objective="Fix parser", input_query="fix parser")

        stored = self.store.create(job)
        reloaded = JobStore(self.jobs_dir).get(stored.job_id)

        self.assertEqual(reloaded.job_id, stored.job_id)
        self.assertEqual(reloaded.kind, "debug_fix")
        self.assertEqual(reloaded.execution_trace[0]["event_type"], "created")

    def test_job_store_lists_by_status(self) -> None:
        queued = self.store.create(AgentJob.create(kind="debug", objective="queued", input_query="q"))
        completed = self.store.create(AgentJob.create(kind="debug", objective="done", input_query="d"))
        completed = completed.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        completed = completed.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        self.store.save(completed)

        listed = self.store.list_by_status(JobStatus.QUEUED.value)

        self.assertEqual([job.job_id for job in listed], [queued.job_id])

    def test_job_store_ignores_corrupt_job_files_when_listing(self) -> None:
        valid = self.store.create(AgentJob.create(kind="debug", objective="valid", input_query="q"))
        (self.jobs_dir / "broken.json").write_text("{not-json", encoding="utf-8")
        (self.jobs_dir / "events.jsonl").write_text(json.dumps({"event": "x"}) + "\n", encoding="utf-8")

        listed = self.store.list()

        self.assertEqual([job.job_id for job in listed], [valid.job_id])

    def test_get_corrupt_job_raises_clear_error(self) -> None:
        (self.jobs_dir / "bad-job.json").write_text("{not-json", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "Job corrupto"):
            self.store.get("bad-job")

    def test_job_id_validation_rejects_ambiguous_paths_without_sanitizing(self) -> None:
        valid = AgentJob(
            job_id="ab",
            kind="task",
            objective="valid",
            input_query="valid",
        )
        self.store.save(valid)
        self.assertTrue((self.jobs_dir / "ab.json").exists())

        for job_id in ("", "a/b", r"a\b", "../ab", r"..\ab", "a:b", "."):
            with self.subTest(job_id=job_id):
                invalid = AgentJob(
                    job_id=job_id or "x",
                    kind="task",
                    objective="invalid",
                    input_query="invalid",
                )
                if not job_id:
                    with self.assertRaisesRegex(ValueError, "job_id invalido"):
                        self.store._path_for(job_id)
                    continue
                with self.assertRaisesRegex(ValueError, "job_id invalido"):
                    self.store.save(invalid)

        self.assertFalse((self.jobs_dir / "ab.json").read_text(encoding="utf-8") == "")
        self.assertFalse((self.jobs_dir / "a/b.json").exists())

    def test_generated_job_ids_remain_valid(self) -> None:
        job = AgentJob.create(kind="task", objective="generated", input_query="generated")

        stored = self.store.create(job)

        self.assertEqual(self.store.get(stored.job_id).job_id, stored.job_id)

    def test_job_store_redacts_read_env_content_before_persisting(self) -> None:
        secret = "sk-abcdefghijklmnop123456"
        job = AgentJob.create(kind="task", objective="read env", input_query="read env").with_runtime_payload(
            artifacts={
                "actions": [
                    {
                        "action_id": "act-env",
                        "action_type": "read_file",
                        "args": {"path": ".env"},
                        "status": "completed",
                        "result": {"path": ".env", "content": f"OPENAI_API_KEY={secret}\nSAFE=value\n"},
                    }
                ]
            }
        )

        self.store.save(job)
        raw = (self.jobs_dir / f"{job.job_id}.json").read_text(encoding="utf-8")
        reloaded = self.store.get(job.job_id)

        self.assertNotIn(secret, raw)
        self.assertIn("OPENAI_API_KEY=[REDACTED]", raw)
        content = reloaded.artifacts["actions"][0]["result"]["content"]
        self.assertNotIn(secret, content)

    def test_job_payload_redaction_preserves_structural_fields(self) -> None:
        secret = "sk-abcdefghijklmnop123456"
        payload = {
            "job_id": "job_0123456789abcdef0123456789abcdef",
            "mission_report_path": "reports/0123456789abcdef0123456789abcdef/report.md",
            "payload_digest": "0123456789abcdef0123456789abcdef",
            "lock_token": "0123456789abcdef0123456789abcdef",
            "result": {"content": f"OPENAI_API_KEY={secret}"},
            "tuple_field": ({"message": f"token={secret}"},),
        }

        redacted = _redact_job_payload(payload)

        assert isinstance(redacted, dict)
        self.assertEqual(redacted["job_id"], payload["job_id"])
        self.assertEqual(redacted["mission_report_path"], payload["mission_report_path"])
        self.assertEqual(redacted["payload_digest"], payload["payload_digest"])
        self.assertEqual(redacted["lock_token"], payload["lock_token"])
        self.assertNotIn(secret, json.dumps(redacted))

    def test_runtime_lock_helpers_treat_invalid_payloads_as_stale_or_zero(self) -> None:
        self.assertTrue(_runtime_lock_expired({"heartbeat": object(), "ttl_seconds": object()}))
        self.assertTrue(_runtime_lock_expired({"heartbeat": "not-a-float", "ttl_seconds": "also-bad"}))
        self.assertEqual(_lock_generation({"generation": object()}), 0)
        self.assertEqual(_lock_generation({"generation": "not-an-int"}), 0)
        self.assertFalse(_runtime_lock_expired({"heartbeat": time.time(), "ttl_seconds": 30}))

    def test_runtime_lock_renewal_prevents_second_owner_claim_after_ttl_window(self) -> None:
        # Reloj de pared simulado (solo time.time de storage): el test fija la
        # semantica del lease sin depender del scheduler del runner (antes, con
        # sleeps reales de 0.6 s, fallaba en Ubuntu 3.10 bajo carga). Con TTL=1.0,
        # 0.6 + 0.6 = 1.2 > 1.0: sin la renovacion owner-b podria reclamar.
        clock = {"now": time.time()}
        fake_time = SimpleNamespace(
            time=lambda: clock["now"],
            monotonic=time.monotonic,
            monotonic_ns=time.monotonic_ns,
            sleep=time.sleep,
        )
        job = self.store.create(AgentJob.create(kind="task", objective="lease", input_query="lease"))
        with patch("nexo.runtime.storage.time", fake_time):
            claimed = self.store.claim_runtime_lock(job.job_id, "owner-a", ttl_seconds=1.0)
            assert claimed is not None
            generation = int(claimed.artifacts["runtime_lock"]["generation"])

            clock["now"] += 0.6
            renewed = self.store.renew_runtime_lock(job.job_id, "owner-a", generation)
            self.assertIsNotNone(renewed)
            clock["now"] += 0.6
            self.assertIsNone(self.store.claim_runtime_lock(job.job_id, "owner-b", ttl_seconds=1.0))

            # Control: sin renovar durante mas de un TTL, owner-b si puede reclamar.
            clock["now"] += 1.1
            self.assertIsNotNone(self.store.claim_runtime_lock(job.job_id, "owner-b", ttl_seconds=1.0))

    def test_runtime_lock_generation_increments_and_fences_stale_owner(self) -> None:
        job = self.store.create(AgentJob.create(kind="task", objective="fence", input_query="fence"))
        first = self.store.claim_runtime_lock(job.job_id, "owner-a", ttl_seconds=0.05)
        assert first is not None
        first_generation = int(first.artifacts["runtime_lock"]["generation"])
        stale_artifacts = dict(first.artifacts)
        stale_lock = dict(stale_artifacts["runtime_lock"])
        stale_lock["heartbeat"] = time.time() - 10
        stale_artifacts["runtime_lock"] = stale_lock
        self.store.save(first.with_runtime_payload(artifacts=stale_artifacts))

        second = self.store.claim_runtime_lock(job.job_id, "owner-b", ttl_seconds=0.2)
        assert second is not None
        second_generation = int(second.artifacts["runtime_lock"]["generation"])
        self.assertEqual(second_generation, first_generation + 1)

        completed_by_old_owner = first.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        completed_by_old_owner = completed_by_old_owner.transition_to(JobStatus.VALIDATING.value).transition_to(
            JobStatus.COMPLETED.value
        )
        self.assertIsNone(self.store.save_and_release_runtime_lock(completed_by_old_owner, "owner-a", first_generation))
        self.assertNotEqual(self.store.get(job.job_id).status, JobStatus.COMPLETED.value)

    def test_renew_with_wrong_owner_fails(self) -> None:
        job = self.store.create(AgentJob.create(kind="task", objective="renew", input_query="renew"))
        claimed = self.store.claim_runtime_lock(job.job_id, "owner-a", ttl_seconds=0.2)
        assert claimed is not None
        generation = int(claimed.artifacts["runtime_lock"]["generation"])

        self.assertIsNone(self.store.renew_runtime_lock(job.job_id, "owner-b", generation))


if __name__ == "__main__":
    unittest.main()
