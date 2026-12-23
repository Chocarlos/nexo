"""A08: sin intencion durable `running` la accion con efecto no se ejecuta (falla cerrado)."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.agent_runtime import AgentRuntime
from nexo.job_decider import JobDecision
from nexo.runtime.execution import JobExecutor
from nexo.runtime.storage import JobStore


class _Actions:
    tool_evidence_ledger = None

    def __init__(self) -> None:
        self.calls = 0

    def execute(self, action):
        self.calls += 1
        return ActionExecutionResult(action.with_status("completed", result={"ok": True}), "ok")


class _Complete:
    def decide_next(self, job, working_memory):
        return JobDecision(status="COMPLETE", completion_summary="hecho")


def _runtime(tmp_path: Path, action: AgentAction):
    actions = _Actions()
    store = JobStore(tmp_path / "jobs")
    store.claim_guard_timeout = 0.3
    runtime = AgentRuntime(job_store=store, executor=JobExecutor(action_executor=actions, step_decider=_Complete()))
    job = runtime.create_job(
        kind="task", objective="intencion", input_query="x", artifacts={"actions": [action.to_dict()]}
    )
    return runtime, store, actions, job


def _hold_guard(store: JobStore):
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with store.mutation_guard():
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert held.wait(5)
    return release, thread


def _effect() -> AgentAction:
    return AgentAction(action_type="run_command", args={"command": "echo hi"}, risk_class="FILE_WRITE")


def test_busy_guard_blocks_effect_without_executing_and_resume_retries(tmp_path, monkeypatch):
    runtime, store, actions, job = _runtime(tmp_path, _effect())
    real_checkpoint = store.checkpoint_runtime_job
    holders: list[tuple[threading.Event, threading.Thread]] = []

    def checkpoint_with_busy_guard(*args, **kwargs):
        # Otro runtime retiene el guard compartido justo cuando se persiste la intencion.
        if holders:
            return real_checkpoint(*args, **kwargs)
        release, thread = _hold_guard(store)
        holders.append((release, thread))
        try:
            return real_checkpoint(*args, **kwargs)
        finally:  # el guard queda libre para que el runtime pueda cerrar el tick
            release.set()
            thread.join(10)

    monkeypatch.setattr(store, "checkpoint_runtime_job", checkpoint_with_busy_guard)
    try:
        blocked = runtime.run_next()
    finally:
        for release, thread in holders:
            release.set()
            thread.join(10)
    assert actions.calls == 0, "el efecto se ejecuto sin intencion durable"
    assert blocked is not None and blocked.status == "blocked"
    assert blocked.blocked_reason.startswith("action_intent_not_persisted")
    assert runtime.get_job(job.job_id).artifacts["actions"][0]["status"] == "pending"

    monkeypatch.setattr(store, "checkpoint_runtime_job", real_checkpoint)
    runtime.resume_job(job.job_id)
    for _ in range(5):
        current = runtime.run_next()
        if current is None or current.status not in {"running", "planning", "validating"}:
            break
    assert actions.calls == 1


def test_oserror_persisting_intent_blocks_effect(tmp_path, monkeypatch):
    runtime, store, actions, job = _runtime(tmp_path, _effect())

    def boom(*_args, **_kwargs):
        raise OSError("disco lleno")

    monkeypatch.setattr(store, "checkpoint_runtime_job", boom)
    blocked = runtime.run_next()
    assert actions.calls == 0
    assert blocked is not None and blocked.blocked_reason.startswith("action_intent_not_persisted")


@pytest.mark.parametrize("exc", [TimeoutError("guard"), OSError("disco")])
def test_read_only_action_may_proceed_when_intent_not_persisted(tmp_path, monkeypatch, exc):
    (tmp_path / "doc.md").write_text("x\n", encoding="utf-8")
    action = AgentAction(action_type="read_file", args={"path": "doc.md"})
    runtime, store, actions, _job = _runtime(tmp_path, action)

    def boom(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(store, "checkpoint_runtime_job", boom)
    runtime.run_next()
    assert actions.calls == 1
