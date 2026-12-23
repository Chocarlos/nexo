from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path

from nexo.agent_runtime import JobStore
from nexo.jobs import JobStatus
from nexo.storage import JsonlStore


@dataclass(frozen=True)
class MetricsSnapshot:
    missions_completed: int = 0
    missions_failed: int = 0
    missions_blocked: int = 0
    missions_cancelled: int = 0
    missions_total: int = 0
    rollback_count: int = 0
    tests_executed: int = 0
    patches_applied: int = 0
    security_blocks: int = 0
    pending_approvals: int = 0
    approvals_resolved: int = 0
    model_usage: dict[str, int] = field(default_factory=dict)
    estimated_tokens: int = 0
    average_duration_seconds: float = 0.0
    success_rate: float = 0.0
    files_touched: dict[str, int] = field(default_factory=dict)
    risky_modules: dict[str, int] = field(default_factory=dict)
    recent_events: tuple[dict[str, object], ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "missions_completed": self.missions_completed,
            "missions_failed": self.missions_failed,
            "missions_blocked": self.missions_blocked,
            "missions_cancelled": self.missions_cancelled,
            "missions_total": self.missions_total,
            "rollback_count": self.rollback_count,
            "tests_executed": self.tests_executed,
            "patches_applied": self.patches_applied,
            "security_blocks": self.security_blocks,
            "pending_approvals": self.pending_approvals,
            "approvals_resolved": self.approvals_resolved,
            "model_usage": dict(self.model_usage),
            "estimated_tokens": self.estimated_tokens,
            "average_duration_seconds": round(self.average_duration_seconds, 3),
            "success_rate": round(self.success_rate, 4),
            "files_touched": dict(self.files_touched),
            "risky_modules": dict(self.risky_modules),
            "recent_events": list(self.recent_events),
        }


class MetricsCollector:
    def __init__(self, *, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.job_store = JobStore.for_data_dir(data_dir)
        self.event_store = JsonlStore(data_dir / "events.jsonl")

    def collect(self) -> MetricsSnapshot:
        files: Counter[str] = Counter()
        risky: Counter[str] = Counter()
        model_usage: Counter[str] = Counter()
        completed = 0
        failed = 0
        blocked = 0
        cancelled = 0
        missions_total = 0
        estimated_tokens = 0
        tests = 0
        patches = 0
        rollbacks = 0
        security_blocks = 0
        durations: list[float] = []
        pending_approvals = 0
        approvals_resolved = 0

        for job in self.job_store.iter_jobs():
            missions_total += 1
            completed += job.status == JobStatus.COMPLETED.value
            failed += job.status == JobStatus.FAILED.value
            blocked += job.status == JobStatus.BLOCKED.value
            cancelled += job.status == JobStatus.CANCELLED.value
            files.update(path for path in job.affected_paths if path)
            artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
            model_alias = str(artifacts.get("model_alias", "") or "")
            if model_alias:
                model_usage[model_alias] += 1
            usage = artifacts.get("llm_usage")
            if isinstance(usage, dict):
                try:
                    estimated_tokens += int(usage.get("estimated_tokens", 0) or 0)
                except (TypeError, ValueError):
                    pass
            actions = artifacts.get("actions")
            if isinstance(actions, list):
                for action in actions:
                    if not isinstance(action, dict):
                        continue
                    action_type = str(action.get("action_type", ""))
                    status = str(action.get("status", ""))
                    if action_type == "run_tests" and status == "completed":
                        tests += 1
                    if action_type == "apply_patch" and status == "completed":
                        patches += 1
                    risk = str(action.get("risk_class", "")).upper()
                    if status in {"blocked", "awaiting_approval"} and risk in {
                        "SHELL_UNSAFE",
                        "FILE_DELETE",
                        "FILE_WRITE",
                        "SHELL_GIT_WRITE",
                    }:
                        security_blocks += 1
            if job.status == JobStatus.AWAITING_APPROVAL.value or job.requires_approval:
                pending_approvals += 1
            approvals_resolved += sum(
                str(event.get("event_type", "")) in {"approval_received", "approval_registered"}
                for event in job.execution_trace
            )
            rollbacks += sum("rollback" in str(event.get("event_type", "")).lower() for event in job.execution_trace)
            for path in job.affected_paths:
                if job.status in {JobStatus.BLOCKED.value, JobStatus.FAILED.value}:
                    risky[path] += 1
            duration = _duration_seconds(job.created_at, job.updated_at)
            if duration is not None and job.status in {
                JobStatus.COMPLETED.value,
                JobStatus.BLOCKED.value,
                JobStatus.FAILED.value,
                JobStatus.CANCELLED.value,
            }:
                durations.append(duration)

        recent_events: deque[dict[str, object]] = deque(maxlen=20)
        for store in (self.event_store, self.job_store.events_store):
            for event in store.iter_rows():
                recent_events.append(event)
                event_type = str(event.get("event_type", ""))
                payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                if event_type == "patch_applied":
                    patches += 1
                if event_type in {"security_blocked", "approval_rejected"}:
                    security_blocks += 1
                if isinstance(payload, dict):
                    path_items = payload.get("paths") or payload.get("applied_paths") or ()
                    if isinstance(path_items, list):
                        files.update(str(path) for path in path_items if path)

        total_terminal = completed + failed + blocked + cancelled
        success_rate = completed / total_terminal if total_terminal else 0.0
        average_duration = sum(durations) / len(durations) if durations else 0.0
        return MetricsSnapshot(
            missions_completed=completed,
            missions_failed=failed,
            missions_blocked=blocked,
            missions_cancelled=cancelled,
            missions_total=missions_total,
            rollback_count=rollbacks,
            tests_executed=tests,
            patches_applied=patches,
            security_blocks=security_blocks,
            pending_approvals=pending_approvals,
            approvals_resolved=approvals_resolved,
            model_usage=dict(model_usage),
            estimated_tokens=estimated_tokens,
            average_duration_seconds=average_duration,
            success_rate=success_rate,
            files_touched=dict(files.most_common(10)),
            risky_modules=dict(risky.most_common(10)),
            recent_events=tuple(recent_events),
        )


def _duration_seconds(start: str, end: str) -> float | None:
    if not start or not end:
        return None
    from datetime import datetime

    try:
        started = datetime.fromisoformat(start.replace("Z", "+00:00"))
        ended = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (ended - started).total_seconds())
