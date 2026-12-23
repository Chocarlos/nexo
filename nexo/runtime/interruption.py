from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

from nexo.cancellation import OperationCancelled
from nexo.event_bus import AgentEvent
from nexo.job_memory import artifact_with_memory, memory_from_job
from nexo.jobs import ACTIVE_JOB_STATUSES, AgentJob, JobStatus, utc_now
from nexo.runtime.license_slots import PARALLEL_EXECUTING_STATUSES, is_foreground_turn
from nexo.runtime.lock_payloads import runtime_lock_generation

LOGGER = logging.getLogger(__name__)
_RECOVERY_EXECUTABLE_STATUSES = {
    JobStatus.QUEUED.value,
    JobStatus.PLANNING.value,
    JobStatus.RUNNING.value,
    JobStatus.VALIDATING.value,
    JobStatus.REPAIRING.value,
}


_retain_checkpoint: ContextVar[bool] = ContextVar("retain_interrupted_checkpoint", default=False)
_protected_checkpoint: ContextVar[str | None] = ContextVar("protected_interrupted_checkpoint", default=None)


@contextmanager
def unattended_jobs(protected_job_id: str = "") -> Iterator[None]:
    """Impide que el tick del bridge reclame un checkpoint sin decision."""

    token = _protected_checkpoint.set(protected_job_id)
    try:
        yield
    finally:
        _protected_checkpoint.reset(token)


def _unattended_checkpoint(job: AgentJob) -> bool:
    protected = _protected_checkpoint.get()
    return protected is not None and (job.job_id == protected or has_interrupted_checkpoint(job))


def select_active_job(jobs: Sequence[AgentJob], active_job_id: str, scheduler: Any) -> AgentJob | None:
    if active_job_id:
        return scheduler.select_next(job for job in jobs if job.job_id == active_job_id)
    if _protected_checkpoint.get() is not None:
        return scheduler.select_next(job for job in jobs if not _unattended_checkpoint(job))
    return scheduler.select_next(jobs)


def recover_interrupted_job(
    runtime: Any,
    job_id: str,
    *,
    cancel_event: threading.Event | None = None,
    step_limit: int = 256,
    before_step: Callable[[], None] | None = None,
    retain_checkpoint: bool = False,
) -> tuple[str, bool]:
    """Avanza un checkpoint hasta un estado estable sin repetir acciones completadas.

    Devuelve ``(estado, estable)``. El marcador persistente solo debe limpiarse
    cuando ``estable`` sea verdadero; cancelaciones y bloqueos transitorios se
    conservan para una reanudacion posterior.
    """

    with runtime._mutation_lock:
        return _recover_locked(runtime, job_id, cancel_event, step_limit, before_step, retain_checkpoint)


def _recover_locked(
    runtime: Any,
    job_id: str,
    cancel_event: threading.Event | None,
    step_limit: int,
    before_step: Callable[[], None] | None,
    retain_checkpoint: bool,
) -> tuple[str, bool]:
    token = _retain_checkpoint.set(retain_checkpoint)
    previous_recovery_job_id = str(getattr(runtime, "interrupted_recovery_job_id", "") or "")
    runtime.active_job_id = job_id
    runtime.interrupted_recovery_job_id = job_id
    try:
        status = str(runtime.get_job(job_id).status)
        for _ in range(max(1, step_limit)):
            if cancel_event is not None and cancel_event.is_set():
                return "cancelled", False
            if before_step is not None:
                before_step()
            if status not in _RECOVERY_EXECUTABLE_STATUSES:
                return status or "recovered", True
            result = runtime.run_next(job_id=job_id)
            if result is None or result.job_id != job_id:
                return "stalled", False
            status = str(result.status)
        if status in _RECOVERY_EXECUTABLE_STATUSES:
            return "step_limit", False
        return status or "recovered", True
    except OperationCancelled:
        if retain_checkpoint:
            lock = runtime.job_store.get(job_id).artifacts.get("runtime_lock")
            if isinstance(lock, dict) and lock.get("owner") == runtime.runtime_id:
                runtime.job_store.release_runtime_lock(job_id, runtime.runtime_id, runtime_lock_generation(lock))
        raise
    finally:
        runtime.interrupted_recovery_job_id = previous_recovery_job_id
        _retain_checkpoint.reset(token)


def resume_claimed_job(job_store: Any, claimed: AgentJob) -> AgentJob:
    artifacts = dict(claimed.artifacts)
    if not isinstance(artifacts.pop("interrupted_checkpoint", None), dict):
        return claimed
    resumed = replace(claimed, artifacts=artifacts).with_event(
        "interrupted_resume_started",
        reason="ejecutor retomo checkpoint interrumpido",
    )
    job_store.save(resumed)
    return resumed


def claim_job(runtime: Any, job: AgentJob) -> AgentJob | None:
    # El gate comercial puede sustituir al candidato despues del selector.
    recovery_job_id = getattr(runtime, "interrupted_recovery_job_id", "")
    if (recovery_job_id and job.job_id != recovery_job_id) or _unattended_checkpoint(job):
        return None
    try:
        claimed = runtime.job_store.claim_runtime_lock(job.job_id, runtime.runtime_id)
    except TimeoutError:
        LOGGER.warning(
            "Claim timeout para job %s; lock ocupado, se reintentara en el proximo tick",
            job.job_id,
        )
        return None
    if claimed is None:
        return None
    return claimed if _retain_checkpoint.get() else resume_claimed_job(runtime.job_store, claimed)


def has_interrupted_checkpoint(job: AgentJob) -> bool:
    return isinstance(job.artifacts.get("interrupted_checkpoint"), dict)


def checkpoint_interrupted_job(runtime: Any, *, job_id: str | None = None) -> AgentJob | None:
    """Persiste un corte reanudable sin convertirlo en estado terminal."""

    foreground = job_id is not None
    job_id = job_id if foreground else str(getattr(runtime, "active_job_id", "") or "")
    if not job_id:
        return None
    try:
        job = runtime.job_store.get(job_id)
    except (FileNotFoundError, KeyError):
        return None
    if foreground and (not is_foreground_turn(job) or job.status not in PARALLEL_EXECUTING_STATUSES):
        return None
    if has_interrupted_checkpoint(job):
        return job
    if job.status not in ACTIVE_JOB_STATUSES:
        return job
    memory = memory_from_job(job).add_checkpoint(
        phase="interrupted",
        summary="Turno detenido por el usuario; conservar para reanudacion.",
        evidence=(f"status={job.status}",),
        next_action_hint="resume",
    )
    artifacts = dict(artifact_with_memory(job, memory))
    lock = artifacts.get("runtime_lock")
    if not isinstance(lock, dict) or str(lock.get("owner", "")) == str(getattr(runtime, "runtime_id", "")):
        # Solo se suelta la lease propia: la de otra instancia viva sigue siendo suya.
        artifacts.pop("runtime_lock", None)
    artifacts["interrupted_checkpoint"] = {
        "status": job.status,
        "job_id": job.job_id,
        "created_at": utc_now(),
    }
    # with_runtime_payload fusiona artifacts (el pop no liberaria la lease): se reemplaza entero
    # para que un runtime nuevo pueda reclamar el job al reanudar sin esperar al TTL.
    interrupted = replace(job, artifacts=artifacts, updated_at=utc_now()).with_event(
        "interrupted_checkpoint",
        reason="detenido por usuario",
    )
    runtime.job_store.save(interrupted)
    if runtime.event_bus:
        runtime.event_bus.emit(AgentEvent(event_type="job_interrupted", source="agent_runtime", job_id=job_id))
    return interrupted
