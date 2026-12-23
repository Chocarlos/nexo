"""Cancelacion de jobs del runtime: sincrona (cancel_job) y por solicitud cooperativa.

Invariante: toda mutacion de jobs, conflictos, locks y active_job_id ocurre bajo
``_mutation_lock`` y en el hilo que lo posee. Cuando la ruta HTTP no consigue el lock,
solo registra una solicitud (``CancelRequests``, con su propio lock hoja, sin tocar el
job store) y, si el job se esta ejecutando, dispara el evento cooperativo. El hilo del
tick, que ya posee el lock, aplica las solicitudes pendientes.
"""

from __future__ import annotations

import logging
import threading
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from nexo.cancellation import current_cancel_event
from nexo.event_bus import AgentEvent
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.locking import synchronized

if TYPE_CHECKING:  # pragma: no cover
    from nexo.event_bus import EventBus
    from nexo.runtime.storage import JobStore

LOGGER = logging.getLogger(__name__)
_INIT_LOCK = threading.Lock()


class LinkedCancelEvent(threading.Event):
    """Evento del job que tambien observa el evento externo (p. ej. cancelacion de un turno)."""

    def __init__(self, outer: threading.Event | None = None) -> None:
        super().__init__()
        self._outer = outer

    @property
    def job_cancel_requested(self) -> bool:
        return super().is_set()

    def is_set(self) -> bool:
        return super().is_set() or (self._outer is not None and self._outer.is_set())


class CancelRequests:
    """Solicitudes de cancelacion thread-safe. Su lock es hoja: nunca se toma _mutation_lock dentro."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._active: tuple[str, LinkedCancelEvent] | None = None

    def request(self, job_id: str) -> None:
        with self._lock:
            self._pending.add(job_id)
            if self._active is not None and self._active[0] == job_id:
                self._active[1].set()

    def begin(self, job_id: str, event: LinkedCancelEvent) -> None:
        with self._lock:
            self._active = (job_id, event)
            if job_id in self._pending:
                event.set()

    def end(self) -> None:
        with self._lock:
            self._active = None

    def discard(self, job_id: str) -> None:
        with self._lock:
            self._pending.discard(job_id)

    def drain(self) -> list[str]:
        with self._lock:
            ids = sorted(self._pending)
            self._pending.clear()
            return ids


class JobAbort:
    """Estado de un paso en ejecucion cancelable (lo crea ``_begin_job_cancellation``)."""

    def __init__(self, job_id: str, requests: CancelRequests) -> None:
        self.event = LinkedCancelEvent(current_cancel_event())
        self._job_id = job_id
        self._requests = requests
        requests.begin(job_id, self.event)

    @property
    def cancel_requested(self) -> bool:
        return self.event.job_cancel_requested

    def finish(self, *, consumed: bool = False) -> None:
        self._requests.end()
        if consumed:
            self._requests.discard(self._job_id)


class RuntimeCancelMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos y metodos aportados por AgentRuntime y mixins hermanos.
        job_store: JobStore
        event_bus: EventBus | None
        active_job_id: str
        runtime_id: str

        def _cancel_job_conflicts(self, job: AgentJob, *, reason: str) -> AgentJob: ...
        def _finalize_terminal_job(self, job: AgentJob) -> AgentJob: ...
        def _discard_cloud_retry_state(self, job: AgentJob) -> None: ...

    def _cancel_reqs(self) -> CancelRequests:
        requests = self.__dict__.get("_cancel_requests")
        if requests is None:
            with _INIT_LOCK:
                requests = self.__dict__.setdefault("_cancel_requests", CancelRequests())
        return requests  # type: ignore[no-any-return]

    @synchronized
    def cancel_job(self, job_id: str) -> AgentJob:
        self._cancel_reqs().discard(job_id)
        return self._cancel_locked(job_id)

    def request_cancel_job(self, job_id: str) -> AgentJob:
        """Registra una solicitud sin tomar el lock ni mutar el job store (ruta HTTP con lock ocupado)."""
        job = self.job_store.get(job_id)
        job.transition_to(JobStatus.CANCELLED.value, reason="cancelado por usuario")  # valida; no persiste
        self._cancel_reqs().request(job_id)
        return job

    @synchronized
    def _apply_cancel_requests(self) -> None:
        """Aplica las solicitudes pendientes bajo _mutation_lock (RLock: reentrante desde run_next).

        tick() la llama tambien despues de run_next, ya fuera del lock: sin
        @synchronized esa segunda aplicacion mutaria jobs sin el lock.
        """
        for job_id in self._cancel_reqs().drain():
            try:
                self._cancel_locked(job_id)
            except TimeoutError:
                # Guard compartido ocupado: la solicitud ya aceptada (202) no se pierde, se
                # reintenta en el proximo tick.
                LOGGER.warning("Guard ocupado al cancelar %s; se reintenta en el proximo tick", job_id)
                self._cancel_reqs().request(job_id)
            except (FileNotFoundError, KeyError, ValueError) as exc:
                # El cliente ya recibio 202: el descarte debe quedar visible, no solo en un log.
                LOGGER.warning("Solicitud de cancelacion descartada para %s: %s", job_id, exc)
                if self.event_bus:
                    self.event_bus.emit(
                        AgentEvent(
                            event_type="cancel_request_dropped",
                            source="agent_runtime",
                            job_id=job_id,
                            payload={"reason": str(exc)[:300]},
                            severity="warning",
                        )
                    )

    def _begin_job_cancellation(self, job_id: str) -> JobAbort:
        return JobAbort(job_id, self._cancel_reqs())

    def _cancelled_after_abort(self, selected: AgentJob, *, result: AgentJob | None = None) -> AgentJob:
        """Job cancelado tras abortar su paso cooperativamente (sin guardar; run_next lo finaliza)."""
        # El evento job_cancelled y la limpieza los hace run_next DESPUES de guardar:
        # si el runtime perdio el lock, el job no quedo cancelado y no se anuncia.
        latest = self.job_store.get(selected.job_id)
        if result is not None:
            # Conserva outcomes ya producidos sin aceptar el estado terminal
            # retornado despues de una solicitud de STOP aceptada.
            artifacts = dict(latest.artifacts)
            absent = object()
            for key, value in result.artifacts.items():
                if latest.artifacts.get(key, absent) == selected.artifacts.get(key, absent):
                    artifacts[key] = value
            trace = list(latest.execution_trace)
            trace.extend(event for event in result.execution_trace if event not in trace)
            latest = replace(
                latest,
                artifacts=artifacts,
                execution_trace=tuple(trace),
                last_completed_action_index=max(latest.last_completed_action_index, result.last_completed_action_index),
                final_result=result.final_result
                if latest.final_result == selected.final_result
                else latest.final_result,
                plan=result.plan if latest.plan == selected.plan else latest.plan,
                task_state=result.task_state if latest.task_state == selected.task_state else latest.task_state,
            )
        return latest if latest.status == JobStatus.CANCELLED.value else self._prepare_cancelled_job(latest)

    def _cancel_locked(self, job_id: str) -> AgentJob:
        # Lectura y escritura bajo el guard compartido: otra instancia que posea la lease
        # no puede renovar ni guardar entre ambas, y la revocacion queda durable.
        guard = getattr(self.job_store, "mutation_guard", None)
        scope = cast("AbstractContextManager[object]", guard() if callable(guard) else nullcontext())
        with scope:
            job = self.job_store.get(job_id)
            lease = job.artifacts.get("runtime_lock")
            if isinstance(lease, dict) and lease.get("owner") and lease["owner"] != self.runtime_id:
                # Retirar la lease hace que el heartbeat aborte el owner; sus
                # procesos pueden seguir vivos hasta entonces. No ceder sus locks.
                job = replace(
                    job,
                    artifacts={
                        **job.artifacts,
                        "cancellation_cleanup_pending": {
                            "owner": lease["owner"],
                            "generation": lease.get("generation"),
                        },
                    },
                )
            cancelled = self._prepare_cancelled_job(job)
            if not cancelled.artifacts.get("cancellation_cleanup_pending"):
                cancelled = self._finalize_terminal_job(cancelled)
            cancelled = self._revoke_runtime_lease(cancelled)
            self.job_store.save(cancelled)
        self._after_job_cancelled(job)
        return cancelled

    def _acknowledge_cancelled_owner(
        self, job_id: str, generation: int, *, selected: AgentJob | None = None, result: AgentJob | None = None
    ) -> None:
        """Solo el worker que ya salio del ejecutor puede liberar su workspace."""
        with self.job_store.mutation_guard():
            job = self.job_store.get(job_id)
            pending = job.artifacts.get("cancellation_cleanup_pending")
            if job.status != JobStatus.CANCELLED.value or not isinstance(pending, dict):
                return
            if pending.get("owner") != self.runtime_id or pending.get("generation") != generation:
                return
            if selected is not None and result is not None:
                merged = self._cancelled_after_abort(selected, result=result)
                # El owner obsoleto aporta evidencia, no reemplaza la salida ni el plan autoritativos.
                job = replace(merged, final_result=job.final_result, plan=job.plan, task_state=job.task_state)
            artifacts = dict(job.artifacts)
            artifacts.pop("cancellation_cleanup_pending")
            job = replace(job, artifacts=artifacts).with_event("cancelled_owner_stopped")
            job = self._cancel_job_conflicts(job, reason="owner cancelado detenido")
            self.job_store.save(self._finalize_terminal_job(job))

    def _revoke_runtime_lease(self, job: AgentJob) -> AgentJob:
        """Quita la lease al owner: su heartbeat falla, aborta y no puede guardar un resultado tardio."""
        artifacts = dict(job.artifacts)
        lock = artifacts.pop("runtime_lock", None)
        if lock is None:
            return job
        owner = str(lock.get("owner", "")) if isinstance(lock, dict) else ""
        return replace(job, artifacts=artifacts).with_event(
            "runtime_lock_revoked",
            reason="cancelacion revoca la autoridad del owner",
            metadata={"owner": owner},
        )

    def _prepare_cancelled_job(self, job: AgentJob) -> AgentJob:
        """Transicion a cancelled (rechaza egress pendiente, libera conflictos). Requiere el lock."""
        provider_approval = job.artifacts.get("provider_egress_approval")
        if isinstance(provider_approval, dict) and provider_approval.get("status") in {
            "pending",
            "approved",
            "grant_issued",
        }:
            reject_provider = getattr(getattr(self, "model_caller", None), "reject_provider_egress_from_job", None)
            if not callable(reject_provider) or not reject_provider(job):
                raise ValueError("Provider egress cambio antes de cancelar")
        cancelled = job.transition_to(JobStatus.CANCELLED.value, reason="cancelado por usuario")
        if cancelled.artifacts.get("cancellation_cleanup_pending"):
            return cancelled
        return self._cancel_job_conflicts(cancelled, reason="cancelado por usuario")

    def _after_job_cancelled(self, job: AgentJob) -> None:
        """Limpieza posterior a guardar el job cancelado. Requiere el lock."""
        self._discard_cloud_retry_state(job)
        if self.active_job_id == job.job_id:
            self.active_job_id = ""
        if self.event_bus:
            self.event_bus.emit(AgentEvent(event_type="job_cancelled", source="agent_runtime", job_id=job.job_id))
