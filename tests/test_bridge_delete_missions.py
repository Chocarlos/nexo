"""Borrado y cierre esperan al ejecutor real, tambien despues de aceptar STOP."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from nexo.agent_runtime import AgentRuntime, JobStore
from nexo.bridge import conversation_delete
from tests.test_bridge_delete_busy import _build, _delete


class _Executor:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def execute(self, job):
        self.entered.set()
        assert self.release.wait(5), "El test debe liberar al ejecutor"
        self.finished.set()
        return replace(job, status="completed", final_result="resultado tardio")


def _start(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on" if mode == "project" else "off")
    mux, emitted, engines, catalog, _ = _build(tmp_path, ids=("a", "b"))
    session = mux._session_for("a")
    executor = _Executor()
    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=executor)
    engines["a"].agent_runtime = runtime
    engines["a"].project_context = SimpleNamespace(profile=SimpleNamespace(project_id=tmp_path.name))
    job = runtime.create_job(kind="task", objective="mision real", input_query="x")
    accepted = threading.Event()
    original_cancel = runtime.request_cancel_job

    def cancel(job_id):
        result = original_cancel(job_id)
        accepted.set()
        return result

    monkeypatch.setattr(runtime, "request_cancel_job", cancel)
    if mode == "resume":
        runtime.job_store.save(replace(job, status="blocked"))
        session.resume_mission_job(job.job_id)
    else:
        session._sync_mission_conductor()
    assert executor.entered.wait(2)
    return mux, emitted, engines, catalog, session, executor, runtime, job, accepted


def _wait_stopped(session):
    deadline = time.monotonic() + 3
    while not session._mission_workers_stopped() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert session._mission_workers_stopped()


@pytest.mark.parametrize("mode", ["resume", "project"])
def test_delete_waits_for_real_mission_finalizer_before_purge_and_ack(tmp_path, monkeypatch, mode):
    mux, emitted, engines, catalog, session, executor, runtime, job, accepted = _start(tmp_path, monkeypatch, mode)
    original_delete = catalog.delete

    def guarded_delete(*args, **kwargs):
        assert session._mission_workers_stopped()
        assert executor.finished.is_set()
        assert runtime.get_job(job.job_id).status == "cancelled"
        return original_delete(*args, **kwargs)

    monkeypatch.setattr(catalog, "delete", guarded_delete)
    worker = threading.Thread(target=lambda: _delete(mux, "a"), daemon=True)
    try:
        assert not session.is_stopped()
        worker.start()
        assert accepted.wait(2)
        assert catalog.deleted == []
        assert engines["a"].close_calls == 0
        assert not any(event["type"] == "ack" and event.get("id") == 90 for event in emitted)
        executor.release.set()
        worker.join(3)
        assert not worker.is_alive()
        assert catalog.deleted == ["a"]
        assert not any(event["type"] == "error" for event in emitted)
        assert any(event["type"] == "ack" and event.get("id") == 90 for event in emitted)
    finally:
        executor.release.set()
        worker.join(3)
        mux.close()


@pytest.mark.parametrize("mode", ["resume", "project"])
def test_delete_timeout_retains_live_session_and_storage_then_can_retry(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(conversation_delete, "_DELETE_STOP_SECONDS", 0.08)
    mux, emitted, engines, catalog, session, executor, runtime, job, accepted = _start(tmp_path, monkeypatch, mode)
    status_before_stop = runtime.get_job(job.job_id).status
    try:
        _delete(mux, "a")
        assert accepted.is_set()
        assert catalog.deleted == []
        assert mux._sessions["a"] is session and not session._closed
        assert engines["a"].close_calls == 0
        assert runtime.get_job(job.job_id).status == status_before_stop
        assert any(event.get("code") == "delete_work_pending" for event in emitted)
        assert not any(event["type"] == "ack" and event.get("id") == 90 for event in emitted)
        if mode == "resume":
            assert job.job_id in session.continuation_jobs()
            with pytest.raises(ValueError, match="deteniendo"):
                session.resume_mission_job(job.job_id)
        assert mux.handle({"type": "conversation.get", "id": 33, "conversation_id": "a"})
        session._sync_mission_conductor()
        assert not session.is_stopped()
        executor.release.set()
        _wait_stopped(session)
        assert runtime.get_job(job.job_id).status == "cancelled"
        _delete(mux, "a", f"u{catalog.versions['a']}", request_id=91)
        assert catalog.deleted == ["a"]
    finally:
        executor.release.set()
        _wait_stopped(session)
        mux.close()


def test_releasing_one_runtime_keeps_other_project_owner_running(tmp_path, monkeypatch):
    monkeypatch.setattr(conversation_delete, "_DELETE_STOP_SECONDS", 0.08)
    mux, _, engines, catalog, session, executor, runtime, job, accepted = _start(tmp_path, monkeypatch, "project")
    other = mux._session_for("b")
    other_executor = _Executor()
    other_executor.release.set()
    other_runtime = AgentRuntime(job_store=JobStore(tmp_path / "other-jobs"), executor=other_executor)
    engines["b"].agent_runtime = other_runtime
    engines["b"].project_context = engines["a"].project_context
    other_job = other_runtime.create_job(kind="task", objective="otra conversacion", input_query="x")
    other._sync_mission_conductor()
    assert session._mission_conductor is other._mission_conductor
    try:
        _delete(mux, "a")
        assert accepted.is_set()
        assert catalog.deleted == []
        assert other_runtime.get_job(other_job.job_id).status == "queued"
        assert not other._mission_conductor._closed
        executor.release.set()
        _wait_stopped(session)
        assert other_executor.entered.wait(2)
        _wait_stopped(other)
        assert other_runtime.get_job(other_job.job_id).status == "completed"
        assert runtime.get_job(job.job_id).status == "cancelled"
        _delete(mux, "a", f"u{catalog.versions['a']}", request_id=91)
        assert catalog.deleted == ["a"]
        assert not other._closed and engines["b"].close_calls == 0
    finally:
        executor.release.set()
        _wait_stopped(session)
        mux.close()


@pytest.mark.parametrize("mode", ["resume", "project"])
def test_close_defers_engine_cleanup_until_real_executor_stops(tmp_path, monkeypatch, mode):
    mux, _, engines, _, session, executor, _, _, accepted = _start(tmp_path, monkeypatch, mode)
    try:
        session.close(timeout=0.01)
        assert accepted.is_set()
        assert engines["a"].close_calls == 0
        executor.release.set()
        deadline = time.monotonic() + 3
        while engines["a"].close_calls == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert engines["a"].close_calls == 1
    finally:
        executor.release.set()
        _wait_stopped(session)
        mux.close()
