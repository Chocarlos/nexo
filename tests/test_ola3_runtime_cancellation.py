"""Procesos reales: STOP y lease perdida deben impedir el efecto posterior."""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import replace

import pytest

from nexo.agent_runtime import AgentRuntime
from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.event_bus import EventBus
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.project_context import ProjectContextManager
from nexo.runtime.storage import JobStore


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "condicion no observada"


def runtime_with_real_command(tmp_path, result_status="completed"):
    context = ProjectContextManager(tmp_path, ".nexo")
    scope = ConversationScope(
        "a",
        tmp_path / "scratch",
        primary_working_directory=tmp_path,
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    service = RunCommandService(FilesystemScopeResolver(context, scope))
    script = tmp_path / "child.py"
    script.write_text(
        "from pathlib import Path\nimport time\nPath('started').touch()\n"
        "limit=time.monotonic()+3\n"
        "while not Path('release').exists() and time.monotonic()<limit: time.sleep(.01)\n"
        "Path('after').touch()\n",
        encoding="utf-8",
    )

    class Executor:
        result = None

        def execute(self, job):
            self.result = service.run_command([sys.executable, str(script)], timeout_seconds=10)
            return replace(job, status=result_status, artifacts={**job.artifacts, "partial_evidence": "kept"})

    executor = Executor()
    events = []
    bus = EventBus()
    bus.subscribe("cancel_request_dropped", events.append)
    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=executor, event_bus=bus)
    job = runtime.create_job(kind="task", objective="real process", input_query="command")
    return runtime, executor, job, events


@pytest.mark.parametrize("result_status", ["completed", "failed", "blocked", "awaiting_approval"])
def test_accepted_stop_kills_real_command_and_cannot_commit_late_state(tmp_path, result_status):
    runtime, executor, job, events = runtime_with_real_command(tmp_path, result_status)
    worker = threading.Thread(target=runtime.tick)
    worker.start()
    try:
        wait_for(lambda: (tmp_path / "started").exists())
        runtime.request_cancel_job(job.job_id)
        worker.join(10)
        assert not worker.is_alive()
        assert executor.result.status == "cancelled"
        assert not (tmp_path / "after").exists()
        stored = runtime.get_job(job.job_id)
        assert stored.status == "cancelled"
        assert stored.artifacts["partial_evidence"] == "kept"
        assert not events
    finally:
        (tmp_path / "release").touch()
        worker.join(10)


def test_outer_turn_stop_never_commits_completed_job(tmp_path):
    runtime, executor, job, _ = runtime_with_real_command(tmp_path)
    cancel = threading.Event()
    errors = []

    def tick():
        try:
            with cancellation_scope(cancel):
                runtime.tick()
        except OperationCancelled:
            errors.append("cancelled")

    worker = threading.Thread(target=tick)
    worker.start()
    try:
        wait_for(lambda: (tmp_path / "started").exists())
        cancel.set()
        worker.join(10)
        assert not worker.is_alive()
        assert executor.result.status == "cancelled" and errors == ["cancelled"]
        assert runtime.get_job(job.job_id).status != "completed"
        assert not (tmp_path / "after").exists()
    finally:
        (tmp_path / "release").touch()
        worker.join(10)


def test_real_takeover_cancels_old_process_and_preserves_new_owner(tmp_path, monkeypatch):
    runtime, executor, job, _ = runtime_with_real_command(tmp_path)
    runtime._claim_job = lambda selected: runtime.job_store.claim_runtime_lock(
        selected.job_id, runtime.runtime_id, ttl_seconds=0.3
    )
    resume_heartbeat = threading.Event()
    renew = runtime.job_store.renew_runtime_lock

    def paused_renew(*args, **kwargs):
        assert resume_heartbeat.wait(10)
        return renew(*args, **kwargs)

    monkeypatch.setattr(runtime.job_store, "renew_runtime_lock", paused_renew)
    worker = threading.Thread(target=runtime.tick)
    worker.start()
    try:
        wait_for(lambda: (tmp_path / "started").exists())
        other = JobStore(tmp_path / "jobs")
        stolen = None

        def take_over():
            nonlocal stolen
            stolen = other.claim_runtime_lock(job.job_id, "new-owner", ttl_seconds=10)
            return stolen is not None

        wait_for(take_over)
        resume_heartbeat.set()
        worker.join(10)
        assert not worker.is_alive()
        assert executor.result.status == "cancelled"
        assert not (tmp_path / "after").exists()
        assert other.get(job.job_id).artifacts["runtime_lock"]["owner"] == "new-owner"
        assert other.get(job.job_id).status != "completed"
    finally:
        resume_heartbeat.set()
        (tmp_path / "release").touch()
        worker.join(10)
