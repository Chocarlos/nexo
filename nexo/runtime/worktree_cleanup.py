from __future__ import annotations

from pathlib import Path

from nexo.git_workflow import build_managed_worktree_cleanup_request
from nexo.jobs import AgentJob, JobStatus

WORKTREE_CLEANUP_READY_STATUSES = {
    JobStatus.COMPLETED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
}


def resolve_worktree_cleanup_project_root(*, project_root: str | Path | None, executor: object) -> Path | None:
    if project_root is not None:
        return Path(project_root).resolve()
    action_executor = getattr(executor, "action_executor", None)
    project_context = getattr(action_executor, "project_context", None)
    profile = getattr(project_context, "profile", None)
    root_path = getattr(profile, "root_path", None)
    if root_path is None:
        return None
    try:
        return Path(root_path).resolve()
    except OSError:
        return None


def attach_worktree_cleanup_request(job: AgentJob, *, project_root: Path | None) -> AgentJob:
    if job.status not in WORKTREE_CLEANUP_READY_STATUSES:
        return job
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    existing = artifacts.get("worktree_cleanup")
    if isinstance(existing, dict) and existing.get("status"):
        return job
    raw_worktree = artifacts.get("worktree")
    worktree = raw_worktree if isinstance(raw_worktree, dict) else {}
    worktree_name = str(worktree.get("name", "") or worktree.get("slug", "") or "").strip()
    if not worktree_name:
        return job
    if project_root is None:
        return _worktree_cleanup_blocked(job, reason="project_root_unavailable")
    try:
        cleanup = build_managed_worktree_cleanup_request(
            project_root,
            worktree_name,
            job_id=job.job_id,
            terminal_status=job.status,
            reason="job_terminal",
        )
    except ValueError:
        return _worktree_cleanup_blocked(job, reason="invalid_worktree_cleanup_plan")
    return job.with_runtime_payload(artifacts={"worktree_cleanup": cleanup}).with_event(
        "worktree_cleanup_prepared",
        reason="cleanup post-job preparado; requiere confirmacion estricta",
        metadata={"worktree": cleanup.get("name", ""), "status": cleanup.get("status", "")},
    )


def _worktree_cleanup_blocked(job: AgentJob, *, reason: str) -> AgentJob:
    cleanup = {
        "status": "blocked",
        "reason": reason,
        "job_id": job.job_id,
        "terminal_status": job.status,
        "origin": "runtime_finalizer",
        "cleanup_available": False,
        "requires_confirmation": True,
        "confirmation_policy": "confirm_strict",
        "confirmation_token": "git worktree",
    }
    return job.with_runtime_payload(artifacts={"worktree_cleanup": cleanup}).with_event(
        "worktree_cleanup_blocked",
        reason=reason,
        metadata={"status": job.status},
    )
