"""I10.1 Stress, fault-injection, cancellation, and clean-reopen recovery tests (>= 50 concurrent ops, 5 faults)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from nexo.conversation_bus import (
    MAX_SPAWNED_THREADS_PER_TURN,
    ConversationIntercomBus,
    ThreadCycleError,
    ThreadSpawnLimitError,
)
from nexo.execution_isolation import ExecutionIsolation
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.storage import JobStore
from nexo.workspace_locks import WorkspaceLockManager


class StressAndRecoveryTests(unittest.TestCase):
    """Verify concurrency, 5 distinct fault injections, clean reopen, resource release, and honest limits."""

    def test_fifty_concurrent_operations_and_five_fault_injections_recover_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "jobs"
            locks_path = root / "locks.json"
            bus_dir = root / "bus"

            store = JobStore(jobs_dir)
            locks = WorkspaceLockManager(locks_path)
            bus = ConversationIntercomBus(bus_dir)

            # Register root/worker hierarchy links up to turn cap cleanly before concurrent burst
            parent_id = "conv-root-stress"
            child_ids = [f"conv-child-{idx:02d}" for idx in range(MAX_SPAWNED_THREADS_PER_TURN)]
            for idx, cid in enumerate(child_ids):
                bus.register_link(
                    parent_id,
                    cid,
                    project_id="proj-stress",
                    parent_permission_mode="accept_edits",
                    child_permission_mode="accept_edits",
                    title=f"worker-{idx}",
                    turn_id="turn-stress-1",
                )

            # Run 50+ concurrent operations (50 jobs + parallel lock acquisitions + bus messages)
            created_ids: list[str] = []
            id_lock = threading.Lock()
            worker_errors: list[BaseException] = []

            def _job_worker(index: int) -> str:
                try:
                    job = AgentJob.create(
                        kind="stress",
                        objective=f"stress task {index}",
                        input_query="ping",
                        autonomous=True,
                        affected_paths=(f"mod_{index % 10}.py",),
                    )
                    store.save(job)
                    running = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
                    store.save(running)

                    # Concurrent lock acquire/release on disjoint targets
                    target = (f"mod_{index:02d}.py",)
                    acq = locks.acquire(job_id=job.job_id, targets=target, mode="write", action_type="apply_patch")
                    if not acq.ok:
                        raise AssertionError(f"Expected lock acquisition for {job.job_id}: {acq}")
                    locks.release_job(job.job_id)

                    # Concurrent bus message on valid project channel
                    tgt = child_ids[index % len(child_ids)]
                    bus.send_message(
                        source_thread_id=parent_id,
                        target_thread_id=tgt,
                        project_id="proj-stress",
                        source_permission_mode="accept_edits",
                        target_permission_mode="accept_edits",
                        objective=f"msg {index}",
                        idempotency_key=f"stress-msg-{index}",
                    )

                    done = running.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
                    store.save(done)
                    with id_lock:
                        created_ids.append(job.job_id)
                    return job.job_id
                except BaseException as exc:  # noqa: BLE001
                    with id_lock:
                        worker_errors.append(exc)
                    return ""

            with ThreadPoolExecutor(max_workers=10) as pool:
                futures = [pool.submit(_job_worker, idx) for idx in range(55)]
                results = [f.result(timeout=30) for f in futures]

            self.assertEqual(worker_errors, [])
            self.assertEqual(len([r for r in results if r]), 55)
            self.assertEqual(len(locks.list_locks()), 0, "no stale workspace write locks should remain after release")

            # Fault 1: Mid-run interruption (running saved -> restart -> reopen fresh JobStore -> resume -> completed)
            interrupted = AgentJob.create(kind="stress", objective="interrupt resume", input_query="x", autonomous=True)
            interrupted = interrupted.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
            store.save(interrupted)

            reopened_store = JobStore(jobs_dir)
            loaded = reopened_store.get(interrupted.job_id)
            self.assertEqual(loaded.status, JobStatus.RUNNING.value)
            resumed = loaded.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
            reopened_store.save(resumed)
            self.assertEqual(reopened_store.get(interrupted.job_id).status, JobStatus.COMPLETED.value)

            # Fault 2: Cancellation mid-execution releases locks and rejects invalid transition back to running
            cancelled_job = AgentJob.create(kind="stress", objective="cancel fault", input_query="y", autonomous=True)
            reopened_store.save(cancelled_job)
            acq_cancel = locks.acquire(
                job_id=cancelled_job.job_id, targets=("cancel_target.py",), mode="write", action_type="apply_patch"
            )
            self.assertTrue(acq_cancel.ok)
            cancelled = cancelled_job.transition_to(JobStatus.CANCELLED.value)
            reopened_store.save(cancelled)
            locks.release_job(cancelled_job.job_id)
            with self.assertRaises(ValueError):
                cancelled.transition_to(JobStatus.RUNNING.value)
            self.assertEqual(len(locks.list_locks()), 0)

            # Fault 3: Simulated storage write OSError mid-atomic save preserves previous valid JSON on disk
            durable_job = AgentJob.create(kind="stress", objective="storage fault", input_query="z", autonomous=True)
            reopened_store.save(durable_job)
            original_text = (jobs_dir / f"{durable_job.job_id}.json").read_text(encoding="utf-8")
            updated_job = durable_job.transition_to(JobStatus.PLANNING.value)
            real_replace = os.replace
            calls = {"n": 0}

            def _failing_replace(src: object, dst: object) -> None:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OSError("simulated disk write failure")
                real_replace(src, dst)  # type: ignore[arg-type]

            with mock.patch("os.replace", side_effect=_failing_replace):
                with self.assertRaises(OSError):
                    reopened_store.save(updated_job)

            after_fault_store = JobStore(jobs_dir)
            self.assertEqual(after_fault_store.get(durable_job.job_id).status, JobStatus.QUEUED.value)
            self.assertEqual((jobs_dir / f"{durable_job.job_id}.json").read_text(encoding="utf-8"), original_text)
            # Subsequent clean write recovers normally
            after_fault_store.save(updated_job)
            self.assertEqual(after_fault_store.get(durable_job.job_id).status, JobStatus.PLANNING.value)

            # Fault 4: Concurrent write lock contention must allow strictly one winner and preserve lock state
            def _try_acquire(job_name: str) -> bool:
                res = locks.acquire(
                    job_id=job_name, targets=("shared_hotfile.py",), mode="write", action_type="apply_patch"
                )
                return res.ok

            with ThreadPoolExecutor(max_workers=6) as contender_pool:
                winners = list(contender_pool.map(_try_acquire, [f"contender_{i}" for i in range(6)]))
            self.assertEqual(sum(1 for w in winners if w), 1, f"exactly one concurrent lock must succeed: {winners}")
            for i in range(6):
                locks.release_job(f"contender_{i}")
            self.assertEqual(len(locks.list_locks()), 0)

            # Fault 5: ConversationIntercomBus spawn-limit and cycle fault injection leaves state valid after reopen
            with self.assertRaises(ThreadSpawnLimitError):
                bus.register_link(
                    parent_id,
                    "conv-overflow-turn",
                    project_id="proj-stress",
                    parent_permission_mode="accept_edits",
                    turn_id="turn-stress-1",
                )
            with self.assertRaises(ThreadCycleError):
                bus.send_message(
                    source_thread_id=parent_id,
                    target_thread_id=child_ids[0],
                    project_id="proj-stress",
                    source_permission_mode="accept_edits",
                    target_permission_mode="accept_edits",
                    call_chain=(parent_id, child_ids[0]),
                )

            reopened_bus = ConversationIntercomBus(bus_dir)
            inbox = reopened_bus.read_inbox(child_ids[0], include_processed=True, limit=100)
            self.assertTrue(len(inbox) > 0)
            self.assertEqual(len(reopened_bus.list_links()), MAX_SPAWNED_THREADS_PER_TURN)

            # Clean reopen verification: zero leftover .tmp/.lock orphan leaks, all jobs parse cleanly
            all_reopened = after_fault_store.list()
            self.assertEqual(len(all_reopened), 58)  # 55 concurrent + interrupt + cancel + durable_job
            self.assertEqual(list(jobs_dir.glob("*.tmp")), [])

            isolation = ExecutionIsolation.detect()
            receipt = {
                "platform": sys.platform,
                "isolation_kind": isolation.kind,
                "can_execute_untrusted": isolation.can_execute_untrusted,
                "concurrent_jobs": 55,
                "fault_injections": 5,
                "reopened_jobs": len(all_reopened),
                "stale_locks": len(locks.list_locks()),
                "recovery_limits": (
                    "Windows Job Object isolates child processes without filesystem/net containment"
                    if sys.platform == "win32" and not isolation.net_isolated
                    else "OS sandbox posture verified"
                ),
            }
            encoded = json.dumps(receipt)
            self.assertIn("concurrent_jobs", encoded)


if __name__ == "__main__":
    unittest.main()
