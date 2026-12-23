from __future__ import annotations

from nexo.jobs import AgentJob, JobStatus, can_transition


def legacy_complete(job: AgentJob) -> AgentJob:
    current = job
    if current.status == JobStatus.RUNNING.value:
        current = current.transition_to(JobStatus.VALIDATING.value, reason="acciones ejecutadas")
    if current.status == JobStatus.VALIDATING.value:
        current = current.transition_to(
            JobStatus.COMPLETED.value, reason=current.final_result or "acciones completadas"
        )
    return current


def transition_job(job: AgentJob, status: str, reason: str) -> AgentJob:
    if job.status == status:
        return job.with_event("checkpoint", reason=reason)
    if can_transition(job.status, status):
        return job.transition_to(status, reason=reason)
    if status == JobStatus.BLOCKED.value and can_transition(job.status, JobStatus.FAILED.value):
        return job.transition_to(JobStatus.FAILED.value, reason=reason)
    return job.with_event("transition_blocked", reason=f"{job.status}->{status}: {reason}")
