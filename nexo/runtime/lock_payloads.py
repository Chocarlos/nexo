from __future__ import annotations

from nexo.jobs import AgentJob, JobStatus, can_transition


def runtime_lock_generation(lock: object) -> int:
    if not isinstance(lock, dict):
        return 0
    try:
        return int(lock.get("generation", 0) or 0)
    except (TypeError, ValueError):
        return 0


def runtime_lock_ttl(lock: object) -> float:
    if not isinstance(lock, dict):
        return 30.0
    try:
        return max(0.05, float(lock.get("ttl_seconds", 30) or 30))
    except (TypeError, ValueError):
        return 30.0


def workspace_lock_result(job: AgentJob) -> object | None:
    payload = job.artifacts.get("workspace_lock_result")
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return None
    acquired = payload.get("acquired")
    if not isinstance(acquired, list) or not acquired:
        return None
    return payload


def workspace_lock_fenced_job(job: AgentJob) -> AgentJob:
    current = job
    if current.status == JobStatus.QUEUED.value and can_transition(current.status, JobStatus.PLANNING.value):
        current = current.transition_to(JobStatus.PLANNING.value, reason="workspace lock fence check")
    if can_transition(current.status, JobStatus.BLOCKED.value):
        return current.transition_to(
            JobStatus.BLOCKED.value,
            reason="workspace_lock_fenced",
        )
    return current.with_event("workspace_lock_fenced", reason="workspace lock fence perdido")
