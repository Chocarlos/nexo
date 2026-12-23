from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.result_callbacks import guard_result_callback, store_synchronized


@pytest.mark.parametrize(
    "status",
    [JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.BLOCKED.value, JobStatus.CANCELLED.value],
)
def test_late_callback_does_not_mutate_terminal_job(status: str, caplog: pytest.LogCaptureFixture) -> None:
    job = AgentJob(job_id="job", kind="task", objective="objetivo", input_query="consulta", status=status)
    assert not guard_result_callback(job, callback_name="result")
    assert "callback tardio ignorado" in caplog.text


@pytest.mark.parametrize("status", [JobStatus.AWAITING_APPROVAL.value, JobStatus.AWAITING_USER_DECISION.value])
def test_callback_rejects_jobs_waiting_for_human(status: str) -> None:
    job = AgentJob(job_id="job", kind="task", objective="objetivo", input_query="consulta", status=status)
    with pytest.raises(ValueError, match="decision humana"):
        guard_result_callback(job, callback_name="result")


def test_only_confirmed_patch_can_continue_approval_and_running_job_can_continue() -> None:
    waiting = AgentJob(
        job_id="job",
        kind="task",
        objective="objetivo",
        input_query="consulta",
        status=JobStatus.AWAITING_APPROVAL.value,
        pending_patch={"patch": True},
    )
    assert guard_result_callback(waiting, callback_name="patch", approval_confirmed=True)
    with pytest.raises(ValueError, match="decision humana"):
        guard_result_callback(waiting, callback_name="result", approval_confirmed=True)
    running = AgentJob(
        job_id="job", kind="task", objective="objetivo", input_query="consulta", status=JobStatus.RUNNING.value
    )
    assert guard_result_callback(running, callback_name="result")


def test_store_synchronized_uses_job_store_mutation_guard() -> None:
    calls: list[str] = []

    class Guard:
        def __enter__(self):
            calls.append("enter")

        def __exit__(self, *_args):
            calls.append("exit")

    class Target:
        job_store = SimpleNamespace(mutation_guard=lambda: Guard())

        @store_synchronized
        def update(self, value: int) -> int:
            calls.append("update")
            return value

    target = Target()
    assert target.update(3) == 3
    assert calls == ["enter", "update", "exit"]
    assert target.update.__name__ == "update"
