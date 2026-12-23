"""Conductor coalescido de jobs persistentes para los engines del bridge."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from nexo.runtime.interruption import has_interrupted_checkpoint, unattended_jobs
from nexo.runtime.license_slots import is_foreground_turn

LOGGER = logging.getLogger(__name__)
_RUNNABLE = frozenset({"queued", "planning", "running", "validating", "repairing"})
_POLL_SECONDS = 0.25
_IDLE_MAX_SECONDS = 2.0
_CLOSE_TIMEOUT_SECONDS = 1.0


def mission_conductor_enabled(default: bool = False) -> bool:
    """Lee el opt-in del host; sin la variable vale ``default`` (Desktop: apagado).

    La variable gana siempre: ``off`` apaga incluso un host que lo enciende por
    defecto, como la terminal. Los valores invalidos se consideran apagados.
    """

    raw = os.environ.get("NEXO_BRIDGE_MISSION_CONDUCTOR")
    if raw is None:
        return default
    return raw.strip().lower() == "on"


class MissionConductor:
    """Un hilo por proyecto que avanza sus runtimes sin bloquear NDJSON."""

    def __init__(self, *, name: str = "project", enabled: bool | None = None, job_id: str | None = None) -> None:
        self._enabled = mission_conductor_enabled() if enabled is None else enabled
        self._condition = threading.Condition()
        self._runtimes: dict[int, Any] = {}
        self._runtime_refs: dict[int, int] = {}
        self._approval_listeners: dict[int, Callable[[Any, str], None]] = {}
        self._checkpoints: dict[int, Callable[[], str]] = {}
        self._refs = 0
        self._closed = False
        self._requested = False
        self._thread: threading.Thread | None = None
        self._name = name
        self._job_id = job_id
        self._running: set[int] = set()

    @property
    def worker_alive(self) -> bool:
        """La orden de cerrar no implica que el ejecutor haya terminado."""
        with self._condition:
            return self._thread is not None and self._thread.is_alive()

    def runtime_busy(self, runtime: Any) -> bool:
        with self._condition:
            return id(runtime) in self._running

    @staticmethod
    def _request_cancel(runtime: Any, job_id: str = "") -> None:
        explicit_job = bool(job_id)
        job_id = job_id or str(getattr(runtime, "active_job_id", "") or "")
        if not job_id:
            return
        try:
            job = runtime.get_job(job_id)
            if job.status in _RUNNABLE and (explicit_job or not is_foreground_turn(job)):
                runtime.request_cancel_job(job_id)
        except (FileNotFoundError, KeyError, ValueError):
            pass  # Ya terminal o ausente; aun hay que esperar al ejecutor.

    def wait_idle(self, runtime: Any, timeout: float) -> bool:
        """Espera al ACK del runtime retirado sin bloquear a otros propietarios."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self.runtime_busy(runtime):
            self._request_cancel(runtime, self._job_id or "")
            with self._condition:
                if id(runtime) not in self._running:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(min(0.02, remaining))
        return True

    @property
    def active(self) -> bool:
        with self._condition:
            return self._enabled and self._thread is not None and self._thread.is_alive() and not self._closed

    def retain(
        self,
        runtime: Any,
        *,
        on_approval: Callable[[Any, str], None] | None = None,
        checkpoint_id: Callable[[], str] | None = None,
    ) -> bool:
        with self._condition:
            if not self._enabled or self._closed:
                return False
            self._refs += 1
            self._runtimes[id(runtime)] = runtime
            self._runtime_refs[id(runtime)] = self._runtime_refs.get(id(runtime), 0) + 1
            if on_approval is not None:
                self._approval_listeners[id(runtime)] = on_approval
            if checkpoint_id is not None:
                self._checkpoints[id(runtime)] = checkpoint_id
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run,
                    name=f"nexo-bridge-missions-{self._name[:32]}",
                    daemon=True,
                )
                self._thread.start()
            self._condition.notify_all()
            return True

    def request_tick(self) -> None:
        """Fusiona despertares concurrentes en una sola ejecucion pendiente."""

        with self._condition:
            if self._closed or not self._enabled:
                return
            self._requested = True
            self._condition.notify_all()

    def release(self, runtime: Any, timeout: float = _CLOSE_TIMEOUT_SECONDS) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            runtime_id = id(runtime)
            runtime_refs = self._runtime_refs.get(runtime_id, 0)
            if runtime_refs <= 1:
                self._runtime_refs.pop(runtime_id, None)
                self._runtimes.pop(runtime_id, None)
                self._approval_listeners.pop(runtime_id, None)
                self._checkpoints.pop(runtime_id, None)
            else:
                self._runtime_refs[runtime_id] = runtime_refs - 1
            if runtime_refs:
                self._refs = max(0, self._refs - 1)
            if self._refs == 0:
                self._closed = True
            thread = self._thread
            self._condition.notify_all()
        if runtime_refs <= 1:
            self.wait_idle(runtime, max(0.0, deadline - time.monotonic()))
        if self._closed and thread is not None and thread is not threading.current_thread():
            thread.join(max(0.0, deadline - time.monotonic()))

    def close(self, timeout: float = _CLOSE_TIMEOUT_SECONDS) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            self._closed = True
            runtimes = tuple(self._runtimes.values())
            self._runtimes.clear()
            self._runtime_refs.clear()
            self._approval_listeners.clear()
            self._checkpoints.clear()
            thread = self._thread
            self._condition.notify_all()
        for runtime in runtimes:
            self._request_cancel(runtime, self._job_id or "")
            self.wait_idle(runtime, max(0.0, deadline - time.monotonic()))
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.0, deadline - time.monotonic()))

    def _run(self) -> None:
        idle_delay = _POLL_SECONDS
        while True:
            with self._condition:
                if self._closed:
                    return
                requested = self._requested
                self._requested = False
                runtimes = tuple(self._runtimes.items())
                if not requested and not runtimes:
                    self._condition.wait(_IDLE_MAX_SECONDS)
                    continue
                if not requested:
                    self._condition.wait(idle_delay)
                    if self._closed:
                        return
                    runtimes = tuple(self._runtimes.items())
            runnable = False
            tick_failed = False
            for runtime_id, runtime in runtimes:
                new_approvals: tuple[str, ...] = ()
                try:
                    jobs = runtime.list_jobs()
                    if self._job_id:
                        jobs = [
                            job for job in jobs if job.job_id == self._job_id and not has_interrupted_checkpoint(job)
                        ]
                    if not any(
                        str(getattr(getattr(job, "status", ""), "value", getattr(job, "status", ""))) in _RUNNABLE
                        for job in jobs
                    ):
                        if self._job_id:
                            with self._condition:
                                self._closed = True
                            return
                        continue
                    runnable = True
                    with self._condition:
                        if self._closed or runtime_id not in self._runtimes:
                            break
                        self._running.add(runtime_id)
                        report_approvals = runtime_id in self._approval_listeners
                        checkpoint_id = self._checkpoints.get(runtime_id)
                    protected = checkpoint_id() if checkpoint_id is not None else ""
                    if self._job_id:
                        with unattended_jobs(protected):
                            job = runtime.run_next(job_id=self._job_id)
                        pending = (
                            (job,) if report_approvals and getattr(job, "status", "") == "awaiting_approval" else ()
                        )
                    else:
                        with unattended_jobs(protected):
                            status = runtime.tick()
                        pending = (
                            runtime.list_jobs("awaiting_approval")
                            if report_approvals and getattr(status, "pending_approvals_count", 0)
                            else ()
                        )
                    if pending:
                        already_pending = {job.job_id for job in jobs if job.status == "awaiting_approval"}
                        new_approvals = tuple(job.job_id for job in pending if job.job_id not in already_pending)
                except Exception as exc:  # noqa: BLE001 - conserva el loop y deja evidencia
                    LOGGER.warning("tick de misiones del bridge fallo: %s", type(exc).__name__)
                    tick_failed = True
                finally:
                    with self._condition:
                        self._running.discard(runtime_id)
                        self._condition.notify_all()
                if new_approvals:
                    self._notify_approvals(runtime, new_approvals)
            if tick_failed:
                idle_delay = min(_IDLE_MAX_SECONDS, idle_delay * 2)
            else:
                idle_delay = _POLL_SECONDS if runnable else min(_IDLE_MAX_SECONDS, idle_delay * 2)

    def _notify_approvals(self, runtime: Any, job_ids: tuple[str, ...]) -> None:
        with self._condition:
            listener = self._approval_listeners.get(id(runtime))
        if listener is not None:
            for job_id in job_ids:
                try:
                    listener(runtime, job_id)
                except Exception as exc:  # noqa: BLE001 - la notificacion no controla el job
                    LOGGER.warning("no se pudo presentar la aprobacion de mision: %s", type(exc).__name__)


_registry_lock = threading.Lock()
_project_conductors: dict[str, MissionConductor] = {}


def acquire_project_conductor(
    project_id: str,
    runtime: Any,
    *,
    default: bool = False,
    on_approval: Callable[[Any, str], None] | None = None,
    checkpoint_id: Callable[[], str] | None = None,
) -> MissionConductor | None:
    """Comparte conductor y worker entre las conversaciones de un proyecto."""

    if not mission_conductor_enabled(default):
        return None
    key = project_id or "default"
    with _registry_lock:
        conductor = _project_conductors.get(key)
        worker_finished = conductor is not None and (conductor._thread is None or not conductor._thread.is_alive())
        if conductor is None or (conductor._closed and worker_finished):
            conductor = MissionConductor(name=key, enabled=True)
            _project_conductors[key] = conductor
        if not conductor.retain(runtime, on_approval=on_approval, checkpoint_id=checkpoint_id):
            return None
        return conductor


def release_project_conductor(
    project_id: str, runtime: Any, conductor: MissionConductor | None, timeout: float = _CLOSE_TIMEOUT_SECONDS
) -> None:
    if conductor is None:
        return
    key = project_id or "default"
    # No mantener el registro global mientras un ejecutor confirma su parada.
    conductor.release(runtime, timeout)
    with _registry_lock:
        worker = conductor._thread
        worker_finished = worker is None or not worker.is_alive()
        if conductor._closed and worker_finished and _project_conductors.get(key) is conductor:
            _project_conductors.pop(key, None)


def runtime_project_id(engine: Any) -> str:
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    return str(getattr(profile, "project_id", "") or "default")
