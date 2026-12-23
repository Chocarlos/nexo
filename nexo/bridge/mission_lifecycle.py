"""Ciclo de conductores de una sesion y ACK real antes de retirar su engine."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

from nexo.bridge.mission_conductor import (
    MissionConductor,
    acquire_project_conductor,
    release_project_conductor,
    runtime_project_id,
)
from nexo.bridge.mission_job_events import MissionJobEvents
from nexo.runtime.interruption import has_interrupted_checkpoint


def _checkpoint_id(engine: Any) -> str:
    scope = getattr(engine, "conversation_scope", None)
    return str(getattr(scope, "interrupted_job_id", "") or "")


class BridgeMissionLifecycleMixin:
    _lock: Any
    _closed: bool
    _engine: Any
    _conversation_id: str
    _requested_missions: dict[str, Any]
    _mission_runtime: Any
    _mission_project_id: str
    _mission_conductor: MissionConductor | None
    _mission_conductor_default: bool
    _mission_released: bool
    _mission_close_waiter_started: bool
    _active_operation_id: str
    _binding_update: bool
    _pending_approval_turn_id: str
    _tool_approvals: dict[str, Any]
    _mission_events: MissionJobEvents | None = None

    if TYPE_CHECKING:

        def _close_engine_once(self) -> None: ...
        def _emit(self, event: dict[str, Any]) -> None: ...
        def _restore_pending_approval(self, *, job_id: str = "", recovery: bool = True) -> bool: ...

    def _present_background_approval(self, runtime: Any, job_id: str) -> None:
        with self._lock:
            if (
                self._closed
                or getattr(self._engine, "agent_runtime", None) is not runtime
                or self._active_operation_id
                or self._binding_update
                or self._pending_approval_turn_id
                or self._tool_approvals
            ):
                return
            self._restore_pending_approval(job_id=job_id, recovery=False)

    def _is_background_approval_control(self, text: str) -> bool:
        command = text.strip().lower()
        return self._pending_approval_turn_id.startswith("job:") and (
            command in {"/cancel", "/resume"} or command.startswith("/resume ")
        )

    def _sync_mission_conductor(self) -> None:
        with self._lock:
            closed = self._closed
        if closed:
            self._release_mission_conductor()
            return
        runtime = getattr(self._engine, "agent_runtime", None)
        project_id = runtime_project_id(self._engine)
        if runtime is self._mission_runtime and project_id == self._mission_project_id and not self._mission_released:
            return
        # Un timeout no permite olvidar al ejecutor que todavia usa el engine.
        if not self._mission_workers_stopped():
            return
        self._release_mission_conductor()
        if not self._mission_workers_stopped():
            return
        with self._lock:
            if self._closed:
                return
            runtime = getattr(self._engine, "agent_runtime", None)
            project_id = runtime_project_id(self._engine)
            if (
                not self._mission_released
                and runtime is self._mission_runtime
                and project_id == self._mission_project_id
            ):
                return
            self._mission_released = False
            self._mission_runtime = runtime
            self._mission_project_id = project_id
            self._mission_conductor = (
                acquire_project_conductor(
                    project_id,
                    runtime,
                    default=self._mission_conductor_default,
                    on_approval=self._present_background_approval,
                    checkpoint_id=lambda: _checkpoint_id(self._engine),
                )
                if runtime is not None
                else None
            )
            observer = MissionJobEvents(
                self._engine,
                self._conversation_id,
                lambda event: self._emit_mission_job_event(observer, event),
                self.continuation_jobs,
            )
            self._mission_events = observer

    def _emit_mission_job_event(self, observer: MissionJobEvents, event: dict[str, Any]) -> None:
        with self._lock:
            if self._closed or self._mission_events is not observer or self._engine is not observer.engine:
                return
            self._emit(event)

    def resume_mission_job(self, job_id: str) -> Any:
        with self._lock:
            if self._closed:
                raise ValueError("La conversacion esta cerrada")
            runtime = self._engine.agent_runtime
            if job_id == _checkpoint_id(self._engine) or has_interrupted_checkpoint(runtime.get_job(job_id)):
                raise ValueError("Decide primero sobre el checkpoint de recuperacion")
            for key, previous in tuple(self._requested_missions.items()):
                if not previous.worker_alive:
                    self._requested_missions.pop(key).close(0)
            if job_id in self._requested_missions:
                if not self._requested_missions[job_id].active:
                    raise ValueError("La mision aun se esta deteniendo")
                return self._engine.agent_runtime.resume_job(job_id)
            if len(self._requested_missions) >= 4:
                raise ValueError("Demasiadas misiones reanudadas")
            job = self._engine.agent_runtime.resume_job(job_id)
            conductor = MissionConductor(name=f"resume-{job_id}", enabled=True, job_id=job_id)
            if not conductor.retain(self._engine.agent_runtime, on_approval=self._present_background_approval):
                raise ValueError("No se pudo continuar la mision")
            self._requested_missions[job_id] = conductor
            conductor.request_tick()
            return job

    def continuation_jobs(self) -> frozenset[str]:
        with self._lock:
            return frozenset(key for key, driver in self._requested_missions.items() if driver.worker_alive)

    def _mission_workers_stopped(self) -> bool:
        with self._lock:
            requested = tuple(self._requested_missions.values())
            conductor, runtime = self._mission_conductor, self._mission_runtime
        return not any(driver.worker_alive for driver in requested) and not (
            conductor is not None and conductor.runtime_busy(runtime)
        )

    def _release_mission_conductor(self, timeout: float = 1.0) -> None:
        observer, self._mission_events = self._mission_events, None
        if observer is not None:
            observer.close()
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            requested = tuple(self._requested_missions.values())
            released = self._mission_released
            self._mission_released = True
            conductor, runtime, project_id = self._mission_conductor, self._mission_runtime, self._mission_project_id
        for driver in requested:
            driver.close(max(0.0, deadline - time.monotonic()))
        remaining = max(0.0, deadline - time.monotonic())
        if not released:
            release_project_conductor(project_id, runtime, conductor, remaining)
        elif conductor is not None:
            conductor.wait_idle(runtime, remaining)

    def wait_missions_closed(self) -> None:
        while not self._mission_workers_stopped():
            self._release_mission_conductor(0.25)

    def _defer_engine_close_until_missions(self) -> None:
        with self._lock:
            if self._mission_close_waiter_started:
                return
            self._mission_close_waiter_started = True

        def close_after_missions() -> None:
            self.wait_missions_closed()
            self._close_engine_once()

        threading.Thread(
            target=close_after_missions,
            name=f"nexo-bridge-close-missions-{self._conversation_id}",
            daemon=True,
        ).start()
