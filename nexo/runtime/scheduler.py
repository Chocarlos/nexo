from __future__ import annotations

from collections.abc import Iterable

from nexo.conflict_resolution import ConflictResolutionManager, ConflictStateError
from nexo.jobs import AgentJob, JobStatus
from nexo.operational_memory import OperationalMemory


class RuntimeScheduler:
    def __init__(
        self,
        operational_memory: OperationalMemory | None = None,
        *,
        conflict_resolution: ConflictResolutionManager | None = None,
    ) -> None:
        self.operational_memory = operational_memory
        self.conflict_resolution = conflict_resolution

    def select_next(self, jobs: Iterable[AgentJob]) -> AgentJob | None:
        candidates = [
            job
            for job in jobs
            if job.status
            in {
                JobStatus.QUEUED.value,
                JobStatus.PLANNING.value,
                JobStatus.RUNNING.value,
                JobStatus.VALIDATING.value,
                JobStatus.REPAIRING.value,
            }
            and not self._is_waiting_on_conflict(job)
        ]
        if not candidates:
            return None
        return sorted(
            candidates,
            key=lambda job: (
                -(job.priority + self._memory_adjustment(job)),
                job.created_at,
                job.job_id,
            ),
        )[0]

    def _memory_adjustment(self, job: AgentJob) -> int:
        if not self.operational_memory:
            return 0
        return self.operational_memory.priority_adjustment_for_job(job)

    def _is_waiting_on_conflict(self, job: AgentJob) -> bool:
        manager = self.conflict_resolution
        if manager is not None:
            try:
                conflicts = manager.list_conflicts(job_id=job.job_id)
            except ConflictStateError:
                return True
            except Exception:
                return True
            if any(item.state in {"waiting", "owner_released"} for item in conflicts):
                return True
        return bool((job.artifacts or {}).get("waiting_for_lock"))
