from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from nexo.conflict_resolution import CONFLICT_STRATEGIES, ConflictStateError, WorkspaceConflict
from nexo.event_bus import AgentEvent
from nexo.jobs import AgentJob, JobStatus, can_transition
from nexo.runtime.locking import synchronized
from nexo.workspace_locks import WorkspaceLockStateError

if TYPE_CHECKING:
    from nexo.conflict_resolution import ConflictResolutionManager
    from nexo.event_bus import EventBus
    from nexo.runtime.storage import JobStore
    from nexo.workspace_locks import WorkspaceLockManager

DEFAULT_LOCK_CONFLICT_STRATEGY = "plan_without_write"
LOGGER = logging.getLogger(__name__)


class RuntimeConflictMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (AgentRuntime).
        job_store: JobStore
        event_bus: EventBus | None
        workspace_locks: WorkspaceLockManager
        conflict_resolution: ConflictResolutionManager

        # Metodos aportados por mixins hermanos.
        def _attach_mission_report(self, job: AgentJob) -> AgentJob: ...
        def _finalize_terminal_job(self, job: AgentJob) -> AgentJob: ...
        @staticmethod
        def _enrich_product_state(job: AgentJob) -> AgentJob: ...

    def _apply_workspace_locks(self, job: AgentJob) -> AgentJob:
        if not job.affected_paths:
            return job
        artifacts = dict(job.artifacts)
        requested_file_changes = bool(
            artifacts.get("requested_file_changes_enabled", artifacts.get("file_changes_enabled", True))
        )
        mode = "write" if requested_file_changes else "read"
        try:
            result = self.workspace_locks.acquire(
                job_id=job.job_id,
                targets=tuple(job.affected_paths),
                mode=mode,
                action_type=str(job.kind),
                risk_class="FILE_WRITE" if mode == "write" else "READ_ONLY",
            )
        except WorkspaceLockStateError as exc:
            return self._workspace_lock_untrusted_job(job, reason=str(exc))
        artifacts["workspace_lock_result"] = result.to_dict()
        if result.ok:
            artifacts["waiting_for_lock"] = False
            locked = job.with_runtime_payload(artifacts=artifacts).with_event(
                "workspace_lock_acquired",
                reason=f"{mode} lock adquirido",
                metadata=result.to_dict(),
            )
            if self.event_bus:
                self.event_bus.emit(
                    AgentEvent(
                        event_type="workspace_lock_acquired",
                        source="workspace_locks",
                        job_id=job.job_id,
                        payload=result.to_dict(),
                    )
                )
            return locked
        try:
            conflict = self.conflict_resolution.register_conflict(
                job_id=job.job_id,
                targets=tuple(job.affected_paths),
                requested_mode=mode,
                action_type=str(job.kind),
                risk_class="FILE_WRITE" if mode == "write" else "READ_ONLY",
                lock_result=result,
            )
        except ConflictStateError as exc:
            return self._workspace_lock_untrusted_job(job, reason=str(exc))
        job = self._apply_conflict_snapshot(job, conflict, workspace_lock_result=result.to_dict())
        job = self._record_conflict_job_event(
            job,
            event_type="workspace_conflict_created",
            reason="workspace conflict persisted",
            conflict=conflict,
            metadata={"workspace_lock_result": result.to_dict()},
        )
        locked = job.with_event(
            "workspace_lock_conflict",
            reason="conflicto de locks detectado; resolucion pendiente",
            metadata={
                "lock_result": result.to_dict(),
                "conflict_id": conflict.conflict_id,
            },
        )
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="workspace_lock_conflict",
                    source="workspace_locks",
                    job_id=job.job_id,
                    payload=result.to_dict(),
                    severity="warning",
                )
            )
        requested_strategy = _requested_lock_strategy(artifacts.get("requested_lock_strategy", ""))
        decision_source = "runtime_request" if artifacts.get("requested_lock_strategy") else "runtime_default"
        return self._apply_conflict_strategy(
            locked,
            conflict,
            strategy=requested_strategy,
            reason="conflicto de workspace resuelto en modo seguro",
            decision_source=decision_source,
            persist=False,
        )

    def _release_workspace_locks(self, job: AgentJob) -> AgentJob:
        try:
            released = self.workspace_locks.release_job(
                job.job_id,
                lock_result=job.artifacts.get("workspace_lock_result"),
            )
        except WorkspaceLockStateError as exc:
            LOGGER.warning("No se pudieron liberar locks de workspace para job %s: %s", job.job_id, exc)
            artifacts = dict(job.artifacts)
            artifacts["workspace_lock_release_error"] = str(exc)
            return job.with_runtime_payload(artifacts=artifacts).with_event(
                "workspace_lock_release_failed",
                reason="workspace_lock_untrusted",
                metadata={"error": str(exc)},
            )
        for conflict in self.conflict_resolution.mark_owner_released(job.job_id):
            try:
                blocked_job = self.job_store.get(conflict.blocked_job_id)
            except (FileNotFoundError, ValueError):
                continue
            blocked_job = self._apply_conflict_snapshot(blocked_job, conflict)
            blocked_job = self._record_conflict_job_event(
                blocked_job,
                event_type="workspace_conflict_owner_released",
                reason=f"locks liberados por {job.job_id}",
                conflict=conflict,
            )
            self.job_store.save(blocked_job)
        if not released:
            return job
        payload = {"released": [lock.to_dict() for lock in released]}
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="workspace_lock_released",
                    source="workspace_locks",
                    job_id=job.job_id,
                    payload=payload,
                )
            )
        return job.with_event("workspace_lock_released", reason="locks liberados", metadata=payload)

    def _workspace_lock_untrusted_job(self, job: AgentJob, *, reason: str) -> AgentJob:
        LOGGER.warning("Workspace locks no confiables para job %s: %s", job.job_id, reason)
        artifacts = dict(job.artifacts)
        artifacts["workspace_lock_error"] = reason
        artifacts["file_changes_enabled"] = False
        artifacts["waiting_for_lock"] = True
        current = job.with_runtime_payload(artifacts=artifacts)
        if current.status == JobStatus.QUEUED.value and can_transition(current.status, JobStatus.PLANNING.value):
            current = current.transition_to(JobStatus.PLANNING.value, reason="workspace lock guard unavailable")
        if can_transition(current.status, JobStatus.BLOCKED.value):
            current = current.transition_to(JobStatus.BLOCKED.value, reason="workspace_lock_untrusted")
        else:
            current = current.with_event(
                "workspace_lock_untrusted",
                reason="workspace_lock_untrusted",
                metadata={"error": reason},
            )
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="workspace_lock_untrusted",
                    source="workspace_locks",
                    job_id=job.job_id,
                    payload={"error": reason},
                    severity="warning",
                )
            )
        return current

    def _apply_conflict_snapshot(
        self,
        job: AgentJob,
        conflict: WorkspaceConflict,
        *,
        workspace_lock_result: dict[str, object] | None = None,
        file_changes_enabled: bool | None = None,
        waiting_for_lock: bool | None = None,
    ) -> AgentJob:
        artifacts = dict(job.artifacts)
        artifacts.setdefault("requested_file_changes_enabled", bool(artifacts.get("file_changes_enabled", True)))
        if workspace_lock_result is not None:
            artifacts["workspace_lock_result"] = workspace_lock_result
        if file_changes_enabled is not None:
            artifacts["file_changes_enabled"] = file_changes_enabled
        if waiting_for_lock is not None:
            artifacts["waiting_for_lock"] = waiting_for_lock
        if conflict.merge_plan is not None:
            artifacts["merge_plan"] = conflict.merge_plan.to_dict()
            artifacts["merge_plan_requires_approval"] = True
        else:
            artifacts.pop("merge_plan", None)
            artifacts.pop("merge_plan_requires_approval", None)
        artifacts["conflict_id"] = conflict.conflict_id
        artifacts["lock_strategy"] = conflict.strategy or artifacts.get("lock_strategy", DEFAULT_LOCK_CONFLICT_STRATEGY)
        artifacts["conflict_resolution"] = conflict.to_dict()
        artifacts["conflict_resolution_state"] = conflict.state
        artifacts["conflict_resolution_strategy"] = conflict.strategy
        artifacts["mission_conflict"] = _legacy_conflict_payload(conflict)
        artifacts["mission_conflicts"] = _merge_conflict_payloads(
            artifacts.get("mission_conflicts"),
            conflict.to_dict(),
        )
        return job.with_runtime_payload(artifacts=artifacts)

    def _record_conflict_job_event(
        self,
        job: AgentJob,
        *,
        event_type: str,
        reason: str,
        conflict: WorkspaceConflict,
        metadata: dict[str, object] | None = None,
    ) -> AgentJob:
        payload = {
            "conflict_id": conflict.conflict_id,
            "state": conflict.state,
            "strategy": conflict.strategy,
            "blocked_job_id": conflict.blocked_job_id,
            "conflicting_job_ids": list(conflict.conflicting_job_ids),
            "affected_targets": list(conflict.affected_targets),
            "requested_mode": conflict.requested_mode,
            "existing_mode": conflict.existing_mode,
            "risk_class": conflict.risk_class,
            "resolution_reason": conflict.resolution_reason,
        }
        if conflict.merge_plan is not None:
            payload["merge_plan"] = conflict.merge_plan.to_dict()
        if metadata:
            payload.update(metadata)
        updated = job.with_event(event_type, reason=reason, metadata=payload)
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type=event_type,
                    source="conflict_resolution",
                    job_id=job.job_id,
                    payload=payload,
                    severity="warning" if "cancelled" not in event_type and "resolved" not in event_type else "info",
                )
            )
        return updated

    def _apply_conflict_strategy(
        self,
        job: AgentJob,
        conflict: WorkspaceConflict,
        *,
        strategy: str,
        reason: str,
        decision_source: str,
        approved: bool = False,
        persist: bool,
    ) -> AgentJob:
        if strategy == "retry_after_release":
            return self._retry_conflict_after_release(
                job,
                conflict,
                reason=reason,
                decision_source=decision_source,
                persist=persist,
            )
        updated_conflict = self.conflict_resolution.resolve(
            conflict.conflict_id,
            strategy=strategy,
            reason=reason,
            decision_source=decision_source,
        )
        requested_file_changes = bool(
            job.artifacts.get("requested_file_changes_enabled", job.artifacts.get("file_changes_enabled", True))
        )
        if strategy == "wait":
            updated = self._apply_conflict_snapshot(
                job,
                updated_conflict,
                file_changes_enabled=False,
                waiting_for_lock=True,
            )
            updated = self._record_conflict_job_event(
                updated,
                event_type="workspace_conflict_waiting",
                reason=reason or "mision en espera por lock",
                conflict=updated_conflict,
            )
        elif strategy == "merge_plan":
            updated = self._apply_conflict_snapshot(
                job,
                updated_conflict,
                file_changes_enabled=False,
                waiting_for_lock=False,
            )
            if approved:
                updated = replace(updated, requires_approval=False)
            updated = self._record_conflict_job_event(
                updated,
                event_type="workspace_conflict_merge_planned",
                reason=reason or "merge plan preparado",
                conflict=updated_conflict,
            )
        elif strategy == "cancel_blocked":
            updated = self._apply_conflict_snapshot(
                job,
                updated_conflict,
                file_changes_enabled=False,
                waiting_for_lock=False,
            )
            if updated.status != JobStatus.CANCELLED.value:
                updated = updated.transition_to(JobStatus.CANCELLED.value, reason=reason or "cancelada por conflicto")
            updated = self._record_conflict_job_event(
                updated,
                event_type="workspace_conflict_cancelled",
                reason=reason or "mision cancelada por conflicto",
                conflict=updated_conflict,
            )
            updated = self._finalize_terminal_job(updated)
        else:
            updated = self._apply_conflict_snapshot(
                job,
                updated_conflict,
                file_changes_enabled=False if requested_file_changes else False,
                waiting_for_lock=False,
            )
            updated = self._record_conflict_job_event(
                updated,
                event_type="workspace_conflict_resolved",
                reason=reason or "mision continua en modo plan sin escribir",
                conflict=updated_conflict,
            )
        if persist:
            self.job_store.save(updated)
        return updated

    def _retry_conflict_after_release(
        self,
        job: AgentJob,
        conflict: WorkspaceConflict,
        *,
        reason: str,
        decision_source: str,
        persist: bool,
    ) -> AgentJob:
        requested_file_changes = bool(
            job.artifacts.get("requested_file_changes_enabled", job.artifacts.get("file_changes_enabled", True))
        )
        mode = "write" if requested_file_changes else "read"
        try:
            result = self.workspace_locks.acquire(
                job_id=job.job_id,
                targets=tuple(job.affected_paths),
                mode=mode,
                action_type=str(job.kind),
                risk_class="FILE_WRITE" if mode == "write" else "READ_ONLY",
            )
        except WorkspaceLockStateError as exc:
            updated = self._workspace_lock_untrusted_job(job, reason=str(exc))
            if persist:
                self.job_store.save(updated)
            raise ValueError("workspace lock state unavailable") from exc
        if not result.ok:
            try:
                refreshed = self.conflict_resolution.register_conflict(
                    job_id=job.job_id,
                    targets=tuple(job.affected_paths),
                    requested_mode=mode,
                    action_type=str(job.kind),
                    risk_class="FILE_WRITE" if mode == "write" else "READ_ONLY",
                    lock_result=result,
                )
            except ConflictStateError as exc:
                updated = self._workspace_lock_untrusted_job(job, reason=str(exc))
                if persist:
                    self.job_store.save(updated)
                raise ValueError("workspace conflict state unavailable") from exc
            waiting = self.conflict_resolution.resolve(
                refreshed.conflict_id,
                strategy="wait",
                reason=reason or "retry bloqueado; lock sigue ocupado",
                decision_source=decision_source,
            )
            updated = self._apply_conflict_snapshot(
                job,
                waiting,
                workspace_lock_result=result.to_dict(),
                file_changes_enabled=False,
                waiting_for_lock=True,
            )
            updated = self._record_conflict_job_event(
                updated,
                event_type="workspace_conflict_waiting",
                reason=reason or "retry bloqueado; lock sigue ocupado",
                conflict=waiting,
            )
            if persist:
                self.job_store.save(updated)
            raise ValueError("no se permite retry/write mientras el lock siga ocupado")
        resolved = self.conflict_resolution.resolve(
            conflict.conflict_id,
            strategy="retry_after_release",
            reason=reason or "lock reacquired after owner release",
            decision_source=decision_source,
        )
        updated = self._apply_conflict_snapshot(
            job,
            resolved,
            workspace_lock_result=result.to_dict(),
            file_changes_enabled=requested_file_changes,
            waiting_for_lock=False,
        ).with_event(
            "workspace_lock_acquired",
            reason=f"{mode} lock reacquired",
            metadata=result.to_dict(),
        )
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="workspace_lock_acquired",
                    source="workspace_locks",
                    job_id=job.job_id,
                    payload=result.to_dict(),
                )
            )
        updated = self._record_conflict_job_event(
            updated,
            event_type="workspace_conflict_resolved",
            reason=reason or "conflicto resuelto tras liberar el owner",
            conflict=resolved,
        )
        if persist:
            self.job_store.save(updated)
        return updated

    def _cancel_job_conflicts(self, job: AgentJob, *, reason: str) -> AgentJob:
        current = job
        for conflict in self.list_conflicts(job_id=job.job_id):
            if conflict.state in {"cancelled", "resolved", "expired", "failed"}:
                continue
            updated_conflict = self.conflict_resolution.resolve(
                conflict.conflict_id,
                strategy="cancel_blocked",
                reason=reason,
                decision_source="runtime_cancel",
            )
            current = self._apply_conflict_snapshot(
                current,
                updated_conflict,
                file_changes_enabled=False,
                waiting_for_lock=False,
            )
            current = self._record_conflict_job_event(
                current,
                event_type="workspace_conflict_cancelled",
                reason=reason,
                conflict=updated_conflict,
            )
        return current

    def list_conflicts(
        self,
        *,
        job_id: str | None = None,
        state: str | None = None,
    ) -> tuple[WorkspaceConflict, ...]:
        return self.conflict_resolution.list_conflicts(job_id=job_id, state=state)

    def get_conflict(self, conflict_id: str) -> WorkspaceConflict:
        return self.conflict_resolution.get_conflict(conflict_id)

    @synchronized
    def resolve_conflict(
        self,
        conflict_id: str,
        *,
        strategy: str,
        reason: str = "",
        approved: bool = False,
        decision_source: str = "api",
    ) -> WorkspaceConflict:
        raw_strategy = str(strategy or "").strip().lower()
        if raw_strategy not in CONFLICT_STRATEGIES:
            raise ValueError("strategy invalida")
        conflict = self.conflict_resolution.get_conflict(conflict_id)
        if raw_strategy == "merge_plan" and not approved:
            reason = reason or "merge plan generado; requiere aprobacion antes de cualquier escritura"
        job = self.job_store.get(conflict.blocked_job_id)
        updated_job = self._apply_conflict_strategy(
            job,
            conflict,
            strategy=raw_strategy,
            reason=reason,
            decision_source=decision_source,
            approved=approved,
            persist=True,
        )
        return self.conflict_resolution.get_conflict(updated_job.artifacts.get("conflict_id", conflict_id))


def _requested_lock_strategy(value: object) -> str:
    strategy = str(value or "").strip().lower()
    if strategy == "retry_after_release":
        return "wait"
    return strategy if strategy in CONFLICT_STRATEGIES else DEFAULT_LOCK_CONFLICT_STRATEGY


def _legacy_conflict_payload(conflict: WorkspaceConflict) -> dict[str, object]:
    payload: dict[str, object] = {
        "conflict_id": conflict.conflict_id,
        "resolution": conflict.strategy or DEFAULT_LOCK_CONFLICT_STRATEGY,
        "reason": conflict.resolution_reason,
        "state": conflict.state,
        "blocking_job_ids": list(conflict.conflicting_job_ids),
        "targets": list(conflict.affected_targets),
        "risk_class": conflict.risk_class,
    }
    if conflict.merge_plan is not None:
        payload["merge_plan"] = conflict.merge_plan.to_dict()
    return payload


def _merge_conflict_payloads(existing: object, latest: dict[str, object]) -> list[dict[str, object]]:
    merged: list[dict[str, object]] = []
    seen = False
    if isinstance(existing, list):
        for item in existing:
            if not isinstance(item, dict):
                continue
            if str(item.get("conflict_id", "")) == str(latest.get("conflict_id", "")):
                merged.append(dict(latest))
                seen = True
            else:
                merged.append(dict(item))
    if not seen:
        merged.append(dict(latest))
    return merged[-20:]
