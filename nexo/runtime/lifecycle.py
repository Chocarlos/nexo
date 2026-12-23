from __future__ import annotations

import logging
import threading
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.event_bus import AgentEvent
from nexo.job_memory import artifact_with_memory, memory_from_job
from nexo.jobs import ACTIVE_JOB_STATUSES, AgentJob, JobStatus, can_transition, utc_now
from nexo.redaction import redact_sensitive_text
from nexo.runtime import execution_reconcile
from nexo.runtime.approval_lifecycle import RuntimeApprovalLifecycleMixin
from nexo.runtime.execution import JobExecutor
from nexo.runtime.heartbeat import start_runtime_lock_heartbeat
from nexo.runtime.interruption import (
    checkpoint_interrupted_job,
    claim_job,
    has_interrupted_checkpoint,
    select_active_job,
)
from nexo.runtime.license_slots import FOREGROUND_TURN_ARTIFACT
from nexo.runtime.lock_payloads import (
    runtime_lock_generation,
    runtime_lock_ttl,
    workspace_lock_fenced_job,
    workspace_lock_result,
)
from nexo.runtime.locking import synchronized
from nexo.runtime.native_tool_approval import background_candidates, is_native_job, require_fresh_attempt
from nexo.runtime.result_callbacks import guard_result_callback, store_synchronized
from nexo.runtime.storage import _runtime_lock_expired
from nexo.runtime.worktree_cleanup import (
    attach_worktree_cleanup_request,
    resolve_worktree_cleanup_project_root,
)
from nexo.workspace_locks import WorkspaceLockStateError

if TYPE_CHECKING:
    from nexo.event_bus import EventBus
    from nexo.licensing import LicenseGate
    from nexo.operational_memory import OperationalMemory
    from nexo.runtime.cancel_requests import JobAbort
    from nexo.runtime.scheduler import RuntimeScheduler
    from nexo.runtime.state import RuntimeSnapshot
    from nexo.runtime.storage import JobStore
    from nexo.tool_execution_fences import TurnValidationAction
    from nexo.workspace_locks import WorkspaceLockManager

LOGGER = logging.getLogger(__name__)
_TERMINAL_JOB_STATUSES = {
    JobStatus.COMPLETED.value,
    JobStatus.FAILED.value,
    JobStatus.BLOCKED.value,
    JobStatus.CANCELLED.value,
}
STALE_PLANNING_JOB_SECONDS = 24 * 60 * 60
STALE_BLOCKED_JOB_SECONDS = 24 * 60 * 60
STALE_BLOCKED_REASONS = {"ciclo bloqueado", "max_iterations_reached", "max_decision_steps_reached"}
STALE_RUNNING_JOB_SECONDS = 3600.0
# Estados "ejecutante": subconjunto de ACTIVE_JOB_STATUSES que representa trabajo
# realmente en curso. Excluye QUEUED (aun no arranco, nada que reconciliar como
# "huerfano en ejecucion"), BLOCKED (ya reconciliado/terminal para el runtime) y los
# awaiting_* (pausados esperando a un humano, no a un ejecutor vivo). Un job en uno de
# estos estados sin runtime_lock vivo y sin actividad reciente quedo huerfano: su
# runtime murio a mitad de ejecucion (ver reconcile_stale_running_jobs).
STALE_RUNNING_JOB_STATUSES = ACTIVE_JOB_STATUSES - {
    JobStatus.QUEUED.value,
    JobStatus.AWAITING_APPROVAL.value,
    JobStatus.AWAITING_USER_DECISION.value,
    JobStatus.BLOCKED.value,
}


class RuntimeLifecycleMixin(RuntimeApprovalLifecycleMixin):
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos aportados por la clase host concreta (AgentRuntime).
        job_store: JobStore
        event_bus: EventBus | None
        operational_memory: OperationalMemory | None
        executor: JobExecutor
        scheduler: RuntimeScheduler
        license_gate: LicenseGate
        workspace_locks: WorkspaceLockManager
        runtime_id: str
        project_root: object
        data_dir: Path
        _runtime_lock_loss_guard: threading.RLock
        _runtime_lock_loss_episodes: set[tuple[str, str, int]]

        # Metodos aportados por el host / mixins hermanos.
        def create_job(
            self,
            *,
            kind: str,
            objective: str,
            input_query: str,
            priority: int = 0,
            requires_approval: bool = False,
            autonomous: bool = False,
            affected_paths: tuple[str, ...] = (),
            artifacts: dict[str, object] | None = None,
            lock_strategy: str = "",
        ) -> AgentJob: ...
        def get_status(self) -> RuntimeSnapshot: ...
        def _apply_cancel_requests(self) -> None: ...
        def _begin_job_cancellation(self, job_id: str) -> JobAbort: ...
        def _cancelled_after_abort(self, selected: AgentJob, *, result: AgentJob | None = None) -> AgentJob: ...
        def _after_job_cancelled(self, job: AgentJob) -> None: ...

        def _acknowledge_cancelled_owner(
            self, job_id: str, generation: int, *, selected: AgentJob | None = None, result: AgentJob | None = None
        ) -> None: ...
        def _attach_mission_report(self, job: AgentJob) -> AgentJob: ...
        def _release_workspace_locks(self, job: AgentJob) -> AgentJob: ...
        @staticmethod
        def _enrich_product_state(job: AgentJob) -> AgentJob: ...

    _runtime_lock_generation = staticmethod(runtime_lock_generation)
    _runtime_lock_ttl = staticmethod(runtime_lock_ttl)
    _workspace_lock_result = staticmethod(workspace_lock_result)
    _workspace_lock_fenced_job = staticmethod(workspace_lock_fenced_job)

    @synchronized
    def tick(self):
        try:
            self.run_next()
            self._apply_cancel_requests()
            self.last_error = ""
        except Exception as exc:
            self.last_error = redact_sensitive_text(str(exc), 600)
            LOGGER.exception("AgentRuntime tick fallo")
        from nexo.jobs import utc_now

        self.last_tick_at = utc_now()
        return self.get_status()

    @synchronized
    def run_next(self, *, job_id: str | None = None) -> AgentJob | None:
        self._apply_cancel_requests()
        jobs = self.job_store.list()
        recovery_job_id = str(getattr(self, "interrupted_recovery_job_id", "") or "")
        candidates = background_candidates(jobs, job_id)
        selected = select_active_job(candidates, recovery_job_id, self.scheduler)
        # Contrato comercial: las misiones ya activas no se estrangulan; los arranques
        # QUEUED de mision de fondo se difieren si el slot esta lleno (ver license_slots).
        selected = self._apply_parallel_start_gate(jobs, selected)
        if selected is None:
            return None
        selected = self._claim_job(selected)
        if selected is None:
            return None
        lock = selected.artifacts.get("runtime_lock")
        generation = self._runtime_lock_generation(lock)
        ttl_seconds = self._runtime_lock_ttl(lock)
        workspace_lock_result = self._workspace_lock_result(selected)
        if workspace_lock_result is not None:
            try:
                renewed_workspace_locks = self.workspace_locks.heartbeat_job(
                    selected.job_id,
                    lock_result=workspace_lock_result,
                )
            except WorkspaceLockStateError as exc:
                LOGGER.warning("Heartbeat de workspace lock fallo para job %s: %s", selected.job_id, exc)
                renewed_workspace_locks = None
            if renewed_workspace_locks is None:
                fenced = self._workspace_lock_fenced_job(selected)
                saved = self.job_store.finalize_and_release_runtime_lock(
                    fenced,
                    self.runtime_id,
                    generation,
                    self._finalize_terminal_job,
                )
                self._emit_runtime_lock_lost(selected.job_id, generation)
                return saved or self.job_store.get(selected.job_id)
        lock_lost = threading.Event()
        abort = self._begin_job_cancellation(selected.job_id)
        stop_heartbeat, heartbeat = self._start_runtime_lock_heartbeat(
            selected.job_id,
            generation=generation,
            ttl_seconds=ttl_seconds,
            lock_lost=lock_lost,
            workspace_lock_result=workspace_lock_result,
            cancel_event=abort.event,
        )
        self.active_job_id = selected.job_id
        execution_reconcile.bind_checkpoint_sink(
            self.executor, lambda job: self._checkpoint_job(job, generation), lock_lost, abort.event
        )
        try:
            aborted = False
            try:
                with cancellation_scope(abort.event):
                    try:
                        executed = self.executor.execute(selected)
                        if abort.event.is_set() and not abort.cancel_requested and not lock_lost.is_set():
                            if executed.status not in _TERMINAL_JOB_STATUSES:
                                self._checkpoint_job(executed, generation)
                            raise OperationCancelled
                        if abort.cancel_requested:
                            aborted = True
                            executed = self._cancelled_after_abort(selected, result=executed)
                    except Exception as exc:
                        LOGGER.exception("Executor de job fallo de forma inesperada.")
                        if is_native_job(selected):
                            selected = self.job_store.get(selected.job_id)
                        executed = self._failed_job_after_executor_error(selected, exc)
            except OperationCancelled:
                if lock_lost.is_set() and not abort.cancel_requested:
                    # Lease perdida o revocada por una cancelacion ajena: se sale por la
                    # ruta de lock perdido sin guardar nada ni propagar el corte.
                    executed = selected
                elif not abort.cancel_requested:
                    raise
                else:
                    aborted = True
                    executed = self._cancelled_after_abort(selected)
            finally:
                # Solo se consume si el paso se aborto: si termino normal, la solicitud
                # sigue pendiente y _apply_cancel_requests la aplica tras guardar.
                abort.finish(consumed=aborted)
            executed = self._enrich_product_state(executed)
            if lock_lost.is_set():
                self._acknowledge_cancelled_owner(selected.job_id, generation, selected=selected, result=executed)
                self._emit_runtime_lock_lost(selected.job_id, generation)
                try:
                    return self.job_store.get(selected.job_id)
                finally:
                    if self.active_job_id == selected.job_id:
                        self.active_job_id = ""
            if executed.status in _TERMINAL_JOB_STATUSES:
                saved = self.job_store.finalize_and_release_runtime_lock(
                    executed,
                    self.runtime_id,
                    generation,
                    self._finalize_terminal_job,
                )
            else:
                saved = self.job_store.save_and_release_runtime_lock(executed, self.runtime_id, generation)
            if saved is None:
                self._acknowledge_cancelled_owner(selected.job_id, generation, selected=selected, result=executed)
                self._emit_runtime_lock_lost(selected.job_id, generation)
                try:
                    return self.job_store.get(selected.job_id)
                finally:
                    if self.active_job_id == selected.job_id:
                        self.active_job_id = ""
            executed = saved
            if aborted:
                self._after_job_cancelled(executed)
            if executed.status in _TERMINAL_JOB_STATUSES and self.active_job_id == executed.job_id:
                self.active_job_id = ""
            self._emit_job_state_events(selected, executed)
            return executed
        finally:
            execution_reconcile.unbind_checkpoint_sink(self.executor)
            stop_heartbeat.set()
            heartbeat.join(timeout=max(1.0, min(5.0, ttl_seconds)))
            self._clear_runtime_lock_loss_episode(selected.job_id, generation)

    def _checkpoint_job(self, job: AgentJob, generation: int) -> bool:
        checkpoint = getattr(self.job_store, "checkpoint_runtime_job", None)
        if not callable(checkpoint):
            return True
        return bool(checkpoint(job, self.runtime_id, generation))

    def _finalize_terminal_job(self, job: AgentJob) -> AgentJob:
        finalized = self._release_workspace_locks(job)
        cleanup_root = resolve_worktree_cleanup_project_root(
            project_root=getattr(self, "project_root", None),
            executor=getattr(self, "executor", None),
        )
        finalized = attach_worktree_cleanup_request(finalized, project_root=cleanup_root)
        finalized = self._attach_mission_report(finalized)
        return self._enrich_product_state(finalized)

    def _emit_job_state_events(self, selected: AgentJob, executed: AgentJob) -> None:
        if not self.event_bus:
            return
        self.event_bus.emit(
            AgentEvent(
                event_type="job_state_changed",
                source="agent_runtime",
                job_id=executed.job_id,
                payload={"status": executed.status},
            )
        )
        if executed.status == JobStatus.COMPLETED.value:
            self.event_bus.emit(
                AgentEvent(
                    event_type="mission_completed",
                    source="agent_runtime",
                    job_id=executed.job_id,
                    payload={"objective": executed.objective, "status": "completed"},
                )
            )
        elif executed.status == JobStatus.BLOCKED.value:
            self.event_bus.emit(
                AgentEvent(
                    event_type="mission_blocked",
                    source="agent_runtime",
                    job_id=executed.job_id,
                    payload={"reason": executed.blocked_reason},
                )
            )
        elif executed.status != selected.status:
            self.event_bus.emit(
                AgentEvent(
                    event_type="phase_changed",
                    source="agent_runtime",
                    job_id=executed.job_id,
                    payload={"from": selected.status, "to": executed.status},
                )
            )

    def _start_runtime_lock_heartbeat(
        self,
        job_id: str,
        *,
        generation: int,
        ttl_seconds: float,
        lock_lost: threading.Event,
        workspace_lock_result: object | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[threading.Event, threading.Thread]:
        return start_runtime_lock_heartbeat(
            self,
            job_id,
            generation=generation,
            ttl_seconds=ttl_seconds,
            lock_lost=lock_lost,
            workspace_lock_result=workspace_lock_result,
            cancel_event=cancel_event,
        )

    def _emit_runtime_lock_lost(self, job_id: str, generation: int) -> None:
        key = (job_id, self.runtime_id, int(generation))
        with self._runtime_lock_loss_guard:
            if key in self._runtime_lock_loss_episodes:
                return
            self._runtime_lock_loss_episodes.add(key)
        LOGGER.warning("Runtime lock perdido para job %s generation=%s.", job_id, generation)
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="runtime_lock_lost",
                    source="agent_runtime",
                    job_id=job_id,
                    payload={"runtime_id": self.runtime_id, "generation": generation},
                )
            )

    def _clear_runtime_lock_loss_episode(self, job_id: str, generation: int) -> None:
        key = (job_id, self.runtime_id, int(generation))
        with self._runtime_lock_loss_guard:
            self._runtime_lock_loss_episodes.discard(key)

    def _failed_job_after_executor_error(self, job: AgentJob, exc: Exception) -> AgentJob:
        safe_error = redact_sensitive_text(str(exc), 600) or exc.__class__.__name__
        current = job
        if can_transition(current.status, JobStatus.PLANNING.value):
            current = current.transition_to(JobStatus.PLANNING.value, reason="executor_error_planning")
        if can_transition(current.status, JobStatus.FAILED.value):
            return current.transition_to(JobStatus.FAILED.value, reason=safe_error)
        return current.with_event("runtime_executor_error", reason=safe_error)

    _claim_job = claim_job

    checkpoint_interrupted_job = synchronized(checkpoint_interrupted_job)

    def resume_jobs(self) -> tuple[AgentJob, ...]:
        self.reconcile_stale_jobs()
        resumable = tuple(
            job
            for job in self.job_store.list()
            if job.status in ACTIVE_JOB_STATUSES
            and job.status not in {JobStatus.AWAITING_APPROVAL.value, JobStatus.BLOCKED.value}
        )
        if resumable and not self.active_job_id:
            selected = self.scheduler.select_next(resumable)
            self.active_job_id = selected.job_id if selected else ""
        for job in resumable:
            memory = memory_from_job(job).add_checkpoint(
                phase="resume",
                summary="Runtime recreado; job resumible recuperado.",
                evidence=(f"status={job.status}",),
                next_action_hint="run_next",
            )
            self.job_store.save(
                job.with_runtime_payload(artifacts=artifact_with_memory(job, memory)).with_event(
                    "resume_checkpoint",
                    reason="runtime recreado",
                )
            )
        return resumable

    @synchronized
    def reconcile_stale_jobs(self) -> tuple[AgentJob, ...]:
        return (
            *self.reconcile_stale_planning_jobs(),
            *self.reconcile_stale_blocked_jobs(),
            *self.reconcile_stale_running_jobs(),
        )

    @synchronized
    def reconcile_stale_planning_jobs(
        self, *, max_age_seconds: int = STALE_PLANNING_JOB_SECONDS
    ) -> tuple[AgentJob, ...]:
        cancelled: list[AgentJob] = []
        for job in self.job_store.list_by_status(JobStatus.PLANNING.value):
            if not self._is_stale_empty_planning_job(job, max_age_seconds=max_age_seconds):
                continue
            reconciled = job.transition_to(
                JobStatus.CANCELLED.value,
                reason="planning huerfano reconciliado al iniciar runtime",
            )
            reconciled = self._finalize_terminal_job(reconciled)
            self.job_store.save(reconciled)
            cancelled.append(reconciled)
            if self.active_job_id == job.job_id:
                self.active_job_id = ""
        return tuple(cancelled)

    @staticmethod
    def _is_stale_empty_planning_job(job: AgentJob, *, max_age_seconds: int) -> bool:
        if job.status != JobStatus.PLANNING.value:
            return False
        if job.requires_approval or job.plan or job.pending_patch or job.task_state or job.final_result:
            return False
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        if artifacts.get("actions") or artifacts.get("pending_action"):
            return False
        try:
            created_at = datetime.fromisoformat(job.created_at.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return False
        age_seconds = (datetime.now(timezone.utc) - created_at).total_seconds()
        return age_seconds >= max(1, int(max_age_seconds))

    @synchronized
    def reconcile_stale_blocked_jobs(self, *, max_age_seconds: int = STALE_BLOCKED_JOB_SECONDS) -> tuple[AgentJob, ...]:
        cancelled: list[AgentJob] = []
        for job in self.job_store.list_by_status(JobStatus.BLOCKED.value):
            if not self._is_stale_nonactionable_blocked_job(job, max_age_seconds=max_age_seconds):
                continue
            reconciled = job.transition_to(
                JobStatus.CANCELLED.value,
                reason="bloqueo huerfano reconciliado al iniciar runtime",
            )
            reconciled = self._finalize_terminal_job(reconciled)
            self.job_store.save(reconciled)
            cancelled.append(reconciled)
            if self.active_job_id == job.job_id:
                self.active_job_id = ""
        return tuple(cancelled)

    @staticmethod
    def _is_stale_nonactionable_blocked_job(job: AgentJob, *, max_age_seconds: int) -> bool:
        if job.status != JobStatus.BLOCKED.value:
            return False
        if job.requires_approval or job.plan or job.pending_patch:
            return False
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        if artifacts.get("actions") or artifacts.get("pending_action") or artifacts.get("waiting_for_lock"):
            return False
        reason = str(job.blocked_reason or "").strip()
        task_state = job.task_state if isinstance(job.task_state, dict) else {}
        state_reason = str(task_state.get("blocked_reason", "") or "").strip()
        agent_state = artifacts.get("agent_state")
        if isinstance(agent_state, dict):
            state_reason = state_reason or str(agent_state.get("blocked_reason", "") or "").strip()
        if reason not in STALE_BLOCKED_REASONS and state_reason not in STALE_BLOCKED_REASONS:
            return False
        try:
            updated_at = datetime.fromisoformat(job.updated_at.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return False
        age_seconds = (datetime.now(timezone.utc) - updated_at).total_seconds()
        return age_seconds >= max(1, int(max_age_seconds))

    @synchronized
    def reconcile_stale_running_jobs(
        self, *, max_age_seconds: float = STALE_RUNNING_JOB_SECONDS
    ) -> tuple[AgentJob, ...]:
        """Reconcilia jobs "ejecutante" (running/planning/validating/repairing)
        huerfanos de una sesion anterior: sin runtime_lock vivo y sin actividad
        reciente, nadie los va a retomar (run_next no los re-selecciona; solo
        resume_jobs() los marcaba como active_job_id sin ejecutarlos jamas, dejando
        un "job fantasma" para siempre en superficies sin daemon). Se transicionan a
        BLOCKED -- no CANCELLED -- porque el usuario puede reanudarlos con /resume;
        BLOCKED es terminal para el runtime (libera runtime_lock/workspace locks via
        _finalize_terminal_job) pero no es un estado destructivo para el job."""
        reconciled_jobs: list[AgentJob] = []
        for job in self.job_store.list_by_status(*STALE_RUNNING_JOB_STATUSES):
            if not self._is_stale_orphaned_running_job(job, max_age_seconds=max_age_seconds):
                continue
            reconciled = job.transition_to(
                JobStatus.BLOCKED.value,
                reason="huerfano de sesion anterior (sin ejecutor vivo)",
            )
            reconciled = self._finalize_terminal_job(reconciled)
            self.job_store.save(reconciled)
            self._discard_cloud_retry_state(job)
            reconciled_jobs.append(reconciled)
            if self.active_job_id == job.job_id:
                self.active_job_id = ""
        return tuple(reconciled_jobs)

    @staticmethod
    def _is_stale_orphaned_running_job(job: AgentJob, *, max_age_seconds: float) -> bool:
        if job.status not in STALE_RUNNING_JOB_STATUSES:
            return False
        if has_interrupted_checkpoint(job):
            return False
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        lock = artifacts.get("runtime_lock")
        if isinstance(lock, dict) and not _runtime_lock_expired(lock):
            return False
        try:
            updated_at = datetime.fromisoformat(job.updated_at.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return False
        age_seconds = (datetime.now(timezone.utc) - updated_at).total_seconds()
        return age_seconds >= max(1.0, float(max_age_seconds))

    @synchronized
    def resume_job(self, job_id: str) -> AgentJob:
        job = self.job_store.get(job_id)
        require_fresh_attempt(job)
        if job.status == JobStatus.BLOCKED.value:
            self._enforce_parallel_reentry(job, "reanudar la mision")
            # Un job bloqueado por una accion en estado 'failed'/'blocked' no puede
            # reanudarse sin antes reabrir esa accion: _run_reactive_step la vuelve
            # a seleccionar y la verja de execution.py la re-bloquea de inmediato,
            # creando un bucle RUNNING->BLOCKED que deja la mision irrecuperable.
            job = self._reset_first_failed_action(job)
            resumed = job.transition_to(JobStatus.RUNNING.value, reason="resume solicitado")
        elif job.status in {
            JobStatus.QUEUED.value,
            JobStatus.PLANNING.value,
            JobStatus.RUNNING.value,
            JobStatus.VALIDATING.value,
            JobStatus.REPAIRING.value,
        }:
            resumed = job.with_event("resume_requested", reason="resume solicitado")
        elif job.status == JobStatus.AWAITING_APPROVAL.value:
            raise ValueError("El job espera aprobacion; usa /approve o POST /approvals/<id>/approve.")
        else:
            raise ValueError(f"El job no es resumible desde estado {job.status}.")
        memory = memory_from_job(resumed).add_checkpoint(
            phase="resume",
            summary="Resume solicitado por operador.",
            evidence=(f"status={resumed.status}",),
            next_action_hint="run_next",
        )
        resumed = resumed.with_runtime_payload(artifacts=artifact_with_memory(resumed, memory))
        resumed = self._enrich_product_state(resumed)
        self.job_store.save(resumed)
        if self.event_bus:
            self.event_bus.emit(AgentEvent(event_type="job_resumed", source="agent_runtime", job_id=job_id))
        return resumed

    def _reset_first_failed_action(self, job: AgentJob) -> AgentJob:
        """Reabre la primera accion en estado 'failed'/'blocked' para que /resume la reintente.

        Devuelve ``job`` sin cambios si no hay acciones terminadas en fallo.
        """
        actions = JobExecutor._actions_for(job)
        if not actions:
            return job
        for index, action in enumerate(actions):
            if action.status in {"failed", "blocked"}:
                reopened = replace(action, status="pending", result=None)
                updated_actions = list(actions)
                updated_actions[index] = reopened
                artifacts = dict(job.artifacts)
                artifacts["actions"] = [item.to_dict() for item in updated_actions]
                return job.with_runtime_payload(artifacts=artifacts).with_event(
                    "resume_action_reopened",
                    reason=f"accion reabierta para reintento: {action.action_type}",
                    metadata={"action_id": action.action_id, "action_type": action.action_type},
                )
        return job

    @synchronized
    def answer_user_decision(self, job_id: str, choice: str) -> AgentJob:
        from nexo.ask_user import pending_request, store_decision

        job = self.job_store.get(job_id)
        if job.status != JobStatus.AWAITING_USER_DECISION.value:
            raise ValueError(f"El job {job_id} no espera una decision del usuario (estado {job.status}).")
        request = pending_request(job.artifacts)
        if request is None:
            raise ValueError(f"El job {job_id} no tiene una pregunta ask_user pendiente.")
        self._enforce_parallel_reentry(job, "activar la decision")
        decision = request.resolve(choice)
        artifacts = store_decision(dict(job.artifacts), decision)
        answered = replace(
            job,
            artifacts=artifacts,
            requires_approval=False,
        ).with_event(
            "ask_user_answered",
            reason=f"decision: {decision.chosen or '(default)'}",
            metadata={"request_id": decision.request_id, "chosen": decision.chosen},
        )
        answered = answered.transition_to(
            JobStatus.RUNNING.value,
            reason=f"decision del usuario registrada: {decision.chosen or '(default)'}",
        )
        memory = memory_from_job(answered).add_checkpoint(
            phase="user_decision",
            summary=f"Usuario eligio '{decision.chosen}' para: {request.question}",
            evidence=(f"request_id={decision.request_id}",),
            next_action_hint="run_next",
        )
        answered = answered.with_runtime_payload(artifacts=artifact_with_memory(answered, memory))
        answered = self._enrich_product_state(answered)
        self.job_store.save(answered)
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(event_type="user_decision_registered", source="agent_runtime", job_id=job_id)
            )
        return answered

    def get_job(self, job_id: str) -> AgentJob:
        return self.job_store.get(job_id)

    def list_jobs(self, *statuses: str) -> tuple[AgentJob, ...]:
        return self.job_store.list_by_status(*statuses) if statuses else self.job_store.list()

    @synchronized
    def start_turn_job(
        self,
        *,
        kind: str,
        objective: str,
        input_query: str,
        affected_paths: tuple[str, ...] = (),
        priority: int = 0,
        autonomous: bool = False,
        mission_mode: str = "",
        expected_actions: tuple[str, ...] = (),
    ) -> AgentJob:
        job = self.create_job(
            kind=kind,
            objective=objective,
            input_query=input_query,
            priority=priority,
            autonomous=autonomous,
            affected_paths=affected_paths,
            artifacts={
                "mission_mode": mission_mode,
                "expected_actions": list(expected_actions),
                # Marca de primer plano: un turno conversacional no consume slot
                # de max_parallel_missions (ver _is_foreground_turn / _parallel_slot_count).
                FOREGROUND_TURN_ARTIFACT: True,
            },
        )
        planned = job.transition_to(JobStatus.PLANNING.value, reason="turno conversacional iniciado")
        self.job_store.save(planned)
        self.active_job_id = planned.job_id
        return planned

    @synchronized
    def attach_cycle_result(
        self,
        job_id: str,
        *,
        plan: dict[str, object] | None,
        pending_patch: dict[str, object] | None,
        task_state: dict[str, object] | None,
        artifacts: dict[str, object] | None,
        affected_paths: tuple[str, ...],
        final_result: str,
        blocked: bool = False,
        awaiting_approval: bool = False,
        failed: bool = False,
        turn_validation_actions: tuple[TurnValidationAction, ...] = (),
    ) -> AgentJob:
        job = self.job_store.get(job_id).with_runtime_payload(
            plan=plan,
            pending_patch=pending_patch,
            task_state=task_state,
            artifacts=artifacts,
            affected_paths=affected_paths,
            final_result=final_result,
        )
        if turn_validation_actions:
            from nexo.agent_actions import AgentAction

            memory = memory_from_job(job)
            for kind, action_id, status, metadata in turn_validation_actions:
                memory = memory.add_action_result(
                    AgentAction(
                        action_type=kind,
                        action_id=action_id,
                        status={"ok": "completed", "blocked": "blocked"}.get(status, "failed"),
                        result=metadata,
                    )
                )
            job = job.with_runtime_payload(artifacts=artifact_with_memory(job, memory))
        target_status = JobStatus.COMPLETED.value
        reason = "ciclo de respuesta completado"
        if awaiting_approval:
            job = replace(job, requires_approval=True)
            target_status = JobStatus.AWAITING_APPROVAL.value
            reason = "pendiente de aprobacion"
        elif blocked:
            target_status = JobStatus.BLOCKED.value
            reason = "ciclo bloqueado"
        elif failed:
            target_status = JobStatus.FAILED.value
            reason = "ciclo fallido"
        else:
            if job.status == JobStatus.PLANNING.value:
                job = job.transition_to(JobStatus.RUNNING.value, reason="pipeline ejecutado")
            if job.status == JobStatus.RUNNING.value:
                job = job.transition_to(JobStatus.VALIDATING.value, reason="validacion completada")
            if self._cycle_result_needs_evidence_gate(job):
                job, block_reason = self._evidence_gate(job)
                if block_reason:
                    target_status = JobStatus.BLOCKED.value
                    reason = f"cierre rechazado: {block_reason}"
        if job.status != target_status:
            job = JobExecutor._transition(job, target_status, reason)
        job = self._enrich_product_state(job)
        if job.status in {
            JobStatus.COMPLETED.value,
            JobStatus.BLOCKED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
        }:
            job = self._finalize_terminal_job(job)
        self.job_store.update(job)
        return job

    @staticmethod
    def _cycle_result_needs_evidence_gate(job: AgentJob) -> bool:
        """Detecta turnos operacionales que no pueden cerrarse solo por texto."""
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        expected_actions = artifacts.get("expected_actions")
        if isinstance(expected_actions, list) and any(str(action).strip() for action in expected_actions):
            return True
        if job.pending_patch or job.affected_paths:
            return True
        if str(artifacts.get("intent_kind", "")) in {"autonomous_mission", "assisted_analysis"}:
            return True
        if bool(artifacts.get("autonomous_mission")):
            return True
        if artifacts.get("actions") or artifacts.get("pending_action"):
            return True
        return False

    def _evidence_gate(self, job: AgentJob) -> tuple[AgentJob, str]:
        # NEXO-AUDIT-013: gate unico de cierre por evidencia para los caminos terminales
        # de patch/repair, que antes marcaban COMPLETED solo por el flag PASS sin pasar
        # por MissionVerifier (el flujo autonomo si lo hace en execution.py). Se bloquea
        # el cierre si la verificacion es critica-fallida/bloqueada o si falta un
        # entregable REQUERIDO por el objetivo (patch aplicado o tests verdes); los
        # criterios blandos (context_read/final_state) no sobre-bloquean.
        from nexo.mission_verification import MissionVerifier

        evidence_ledger = getattr(
            getattr(getattr(self, "executor", None), "action_executor", None), "tool_evidence_ledger", None
        )
        report = MissionVerifier(tool_evidence_ledger=evidence_ledger).build_report(job)
        job = job.with_runtime_payload(artifacts={"mission_verification": report.to_dict()})
        reason = ""
        if report.status in {"fail", "blocked"}:
            reason = report.recommended_next_action or "verificacion de objetivo no superada"
        else:
            for criterion in ("patch_applied", "tests_passed"):
                if criterion in report.failed_criteria:
                    reason = report.recommended_next_action or f"falta evidencia requerida: {criterion}"
                    break
        return job, reason

    @synchronized
    @store_synchronized
    def record_patch_result(
        self,
        job_id: str,
        *,
        passed: bool,
        applied_paths: tuple[str, ...],
        task_state: dict[str, object] | None,
        message: str,
        approval_confirmed: bool = False,
    ) -> AgentJob:
        job = self.job_store.get(job_id)
        if not guard_result_callback(
            job,
            callback_name="patch",
            approval_confirmed=approval_confirmed,
        ):
            return job
        if approval_confirmed and job.status == JobStatus.AWAITING_APPROVAL.value:
            job = replace(job, requires_approval=False, approved_at=job.approved_at or utc_now()).with_event(
                "approval_received",
                reason="patch confirmado por operador",
            )
        if job.status != JobStatus.RUNNING.value and can_transition(job.status, JobStatus.RUNNING.value):
            job = job.transition_to(JobStatus.RUNNING.value, reason="resultado de patch recibido")
        job = job.with_runtime_payload(
            task_state=task_state,
            affected_paths=tuple(applied_paths or job.affected_paths),
            final_result=message,
        ).with_event(
            "patch_applied" if passed else "patch_failed",
            reason="post-patch PASS" if passed else "post-patch FAIL",
            metadata={"applied_paths": list(applied_paths), "passed": passed},
        )
        job = replace(job, pending_patch=None)
        if job.status == JobStatus.RUNNING.value:
            job = JobExecutor._transition(job, JobStatus.VALIDATING.value, "post-patch ejecutado")
        if passed:
            job, block_reason = self._evidence_gate(job)
            if block_reason:
                job = JobExecutor._transition(job, JobStatus.BLOCKED.value, f"cierre rechazado: {block_reason}")
            else:
                job = JobExecutor._transition(job, JobStatus.COMPLETED.value, "post-patch verificado")
        else:
            job = JobExecutor._transition(job, JobStatus.FAILED.value, "post-patch fallo")
        if job.status not in _TERMINAL_JOB_STATUSES:
            LOGGER.warning(
                "record_patch_result: job %s no alcanzo estado terminal (status=%s, passed=%s)",
                job_id,
                job.status,
                passed,
            )
        job = self._finalize_terminal_job(job)
        self.job_store.save(job)
        if self.operational_memory and not passed:
            for path in applied_paths:
                self.operational_memory.record_failure(
                    module_path=path,
                    error_signature=message[:240] or "post-patch verification failed",
                    rollback=True,
                )
        if self.event_bus:
            self.event_bus.emit(
                AgentEvent(
                    event_type="patch_applied" if passed else "patch_failed",
                    source="patcher",
                    job_id=job_id,
                    payload={"applied_paths": list(applied_paths), "passed": passed},
                    severity="info" if passed else "warning",
                )
            )
        return job

    def pending_approvals(self) -> tuple[AgentJob, ...]:
        return self.job_store.list_by_status(JobStatus.AWAITING_APPROVAL.value)

    def recent_failures(self, limit: int = 8) -> tuple[AgentJob, ...]:
        jobs = [job for job in self.job_store.list() if job.status in {JobStatus.FAILED.value, JobStatus.BLOCKED.value}]
        return tuple(sorted(jobs, key=lambda item: item.updated_at, reverse=True)[:limit])

    @synchronized
    def _handle_approval_event(self, event: AgentEvent) -> None:
        job_id = event.job_id or str(event.payload.get("job_id", ""))
        if not job_id:
            return
        try:
            job = self.job_store.get(job_id)
        except (FileNotFoundError, ValueError):
            return
        if job.status not in {JobStatus.AWAITING_APPROVAL.value, JobStatus.BLOCKED.value}:
            return
        try:
            self.approve_job(
                job_id,
                confirmation_token=str(event.payload.get("confirmation_token", "") or ""),
            )
        except ValueError as exc:
            LOGGER.warning("Approval event ignorado para %s: %s", job_id, exc)

    @synchronized
    def _handle_repair_signal(self, event: AgentEvent) -> None:
        job_id = event.job_id or str(event.payload.get("job_id", ""))
        if not job_id:
            return
        try:
            job = self.job_store.get(job_id)
        except (FileNotFoundError, ValueError):
            return
        if job.status == JobStatus.VALIDATING.value:
            job = job.transition_to(JobStatus.REPAIRING.value, reason=event.event_type, metadata=event.payload)
            self.job_store.save(job)

    @synchronized
    def _handle_drift_event(self, event: AgentEvent) -> None:
        paths = {str(item).replace("\\", "/") for item in event.payload.get("paths", []) or []}
        if not paths:
            return
        for job in self.job_store.list():
            affected = {path.replace("\\", "/") for path in job.affected_paths}
            if job.status in ACTIVE_JOB_STATUSES and affected.intersection(paths):
                blocked = JobExecutor._transition(job, JobStatus.BLOCKED.value, "drift detectado en archivos afectados")
                self.job_store.save(blocked)
