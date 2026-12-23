"""Ola 4: cancelacion conserva evidencia y no libera al owner que sigue vivo."""

import threading
from dataclasses import replace

from nexo.agent_runtime import AgentRuntime
from nexo.runtime.storage import JobStore
from tests.test_ola3_runtime_concurrency import BarrierExecutor


def test_cancel_merges_late_evidence_without_losing_other_writer(tmp_path):
    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=BarrierExecutor())
    selected = runtime.create_job(
        kind="task", objective="evidence", input_query="x", artifacts={"shared": "old", "removed": "old"}
    )
    result = replace(selected, artifacts={"shared": "old", "removed": "old", "effect": "completed"}).with_event(
        "effect_recorded"
    )
    latest = replace(selected, artifacts={"shared": "new", "other": "preserved"}).with_event("external_event")
    runtime.job_store.save(latest)
    cancelled = runtime._cancelled_after_abort(selected, result=result)
    assert cancelled.status == "cancelled"
    assert cancelled.artifacts["other"] == "preserved"
    assert cancelled.artifacts["shared"] == "new"
    assert "removed" not in cancelled.artifacts
    assert cancelled.artifacts["effect"] == "completed"
    assert {"effect_recorded", "external_event"} <= {event["event_type"] for event in cancelled.execution_trace}


def test_other_runtime_cancel_keeps_workspace_until_owner_finishes(tmp_path):
    store = JobStore(tmp_path / "jobs")
    executor = BarrierExecutor()
    owner = AgentRuntime(job_store=store, executor=executor)
    other = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=BarrierExecutor())
    job = owner.create_job(kind="task", objective="foreign cancel", input_query="x")
    locks = owner.workspace_locks.acquire(job_id=job.job_id, targets=("file.py",), mode="write")
    store.save(replace(job, artifacts={"workspace_lock_result": locks.to_dict()}))
    worker = threading.Thread(target=owner.run_next)
    worker.start()
    try:
        assert executor.started.wait(10)
        cancelled = other.cancel_job(job.job_id)
        assert cancelled.status == "cancelled"
        assert cancelled.artifacts.get("cancellation_cleanup_pending")
        competing = other.workspace_locks.acquire(job_id="next-job", targets=("file.py",), mode="write")
        assert competing.conflicts, "el proceso owner sigue vivo: no se puede ceder el workspace"
    finally:
        executor.release.set()
        worker.join(10)
    assert not worker.is_alive()
    finished = store.get(job.job_id)
    assert finished.status == "cancelled"
    assert "cancellation_cleanup_pending" not in finished.artifacts
    assert other.workspace_locks.acquire(job_id="next-job", targets=("file.py",), mode="write").acquired


def test_foreign_cancel_keeps_real_process_evidence_and_rejects_wrong_owner_generation(tmp_path):
    import subprocess
    import sys
    import time

    class ProcessExecutor:
        process = None
        started = threading.Event()

        def execute(self, job, **kwargs):
            script = "import sys; from pathlib import Path; Path(sys.argv[1]).write_text('running'); input(); Path(sys.argv[1]).write_text('finished')"
            self.process = subprocess.Popen(
                [sys.executable, "-c", script, str(tmp_path / "child.txt")], stdin=subprocess.PIPE
            )
            self.started.set()
            self.process.wait(timeout=10)
            return replace(
                job, status="completed", artifacts={**job.artifacts, "real_process_effect": "finished"}
            ).with_event("real_process_finished")

    executor = ProcessExecutor()
    owner = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=executor)
    other = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=BarrierExecutor())
    job = owner.create_job(kind="task", objective="real child", input_query="x")
    lock = owner.workspace_locks.acquire(job_id=job.job_id, targets=("file.py",), mode="write")
    owner.job_store.save(replace(job, artifacts={"workspace_lock_result": lock.to_dict()}))
    worker = threading.Thread(target=owner.run_next)
    worker.start()
    try:
        assert executor.started.wait(5)
        deadline = time.monotonic() + 5
        while not (tmp_path / "child.txt").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (tmp_path / "child.txt").read_text() == "running"
        cancelled = other.cancel_job(job.job_id)
        marker = cancelled.artifacts["cancellation_cleanup_pending"]
        other._acknowledge_cancelled_owner(job.job_id, marker["generation"])
        owner._acknowledge_cancelled_owner(job.job_id, marker["generation"] + 1)
        assert executor.process.poll() is None
        assert owner.job_store.get(job.job_id).artifacts["cancellation_cleanup_pending"] == marker
        assert other.workspace_locks.acquire(job_id="competing", targets=("file.py",), mode="write").conflicts
        other.job_store.save(replace(cancelled, artifacts={**cancelled.artifacts, "external_observation": "preserved"}))
    finally:
        if executor.process is not None:
            executor.process.communicate(input=b"\n", timeout=5)
        worker.join(10)
    final = owner.job_store.get(job.job_id)
    assert not worker.is_alive() and final.status == "cancelled"
    assert (tmp_path / "child.txt").read_text() == "finished"
    assert final.artifacts["real_process_effect"] == "finished"
    assert final.artifacts["external_observation"] == "preserved"
    assert any(e["event_type"] == "real_process_finished" for e in final.execution_trace)
    assert "cancellation_cleanup_pending" not in final.artifacts
    assert other.workspace_locks.acquire(job_id="competing", targets=("file.py",), mode="write").acquired
