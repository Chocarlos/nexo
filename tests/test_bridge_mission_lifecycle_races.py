"""Intercalados reales entre cambio de bindings, conductor y cierre."""

import time
from dataclasses import replace

import pytest

from nexo.agent_runtime import AgentRuntime, JobStore
from tests.test_bridge_delete_missions import _start, _wait_stopped


@pytest.mark.parametrize("close_during_sync", [False, True])
def test_sync_retains_draining_owner_and_cannot_adopt_after_close(tmp_path, monkeypatch, close_during_sync):
    mux, _, engines, _, session, executor, old, _, _ = _start(tmp_path, monkeypatch, "project")
    executor.release.set()
    _wait_stopped(session)
    executor.entered.clear()
    executor.release.clear()
    with old._mutation_lock:
        queued = old.create_job(kind="task", objective="race", input_query="x")
        old.job_store.save(replace(queued, status="blocked"))
    new = AgentRuntime(job_store=JobStore(tmp_path / "replacement"), executor=executor)
    engines["a"].agent_runtime = new
    original = session._mission_workers_stopped
    previous = session._mission_conductor
    triggered = False

    def interleave():
        nonlocal triggered
        observed = original()
        if observed and not triggered:
            triggered = True
            if close_during_sync:
                session.close(timeout=0.01)
            else:
                old.job_store.save(replace(queued, status="queued"))
                previous.request_tick()
                assert executor.entered.wait(2)
        return observed

    # El tick que sigue a guardar el job puede seguir en curso en una maquina cargada: el intercalado solo es
    # significativo desde un estado quieto, asi que se espera ese estado antes de provocar la carrera.
    deadline = time.monotonic() + 10
    while not original() and time.monotonic() < deadline:
        time.sleep(0.005)
    monkeypatch.setattr(session, "_mission_workers_stopped", interleave)
    try:
        session._sync_mission_conductor()
        assert triggered
        if close_during_sync:
            assert session._closed and engines["a"].close_calls == 1
            assert not executor.entered.is_set()
            assert session._mission_runtime is old
        else:
            assert session._mission_runtime is old and session._mission_conductor is previous
            assert not session.is_stopped()
            executor.release.set()
            _wait_stopped(session)
            session._sync_mission_conductor()
            assert session._mission_runtime is new
    finally:
        executor.release.set()
        _wait_stopped(session)
        mux.close()
