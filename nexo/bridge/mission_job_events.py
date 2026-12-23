"""Publica cambios de jobs enlazados sin retener el hilo/lock del runtime."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from nexo.bridge.events import runtime_status
from nexo.bridge.mission_catalog import mission_snapshot
from nexo.bridge.mission_projection import read_index
from nexo.event_bus import AgentEvent


class MissionJobEvents:
    """Un observador por engine de sesion, acotado y retirado al soltarlo.

    EventBus se llama bajo locks del runtime. Solo agenda una emision agrupada;
    no toma el lock de sesion ni lee jobs en esa pila. El timer termina tras
    publicar y no se rearma si no hay un evento nuevo: no es un sondeo.
    """

    def __init__(
        self, engine: Any, scope: str, emit: Callable[[dict[str, Any]], None], active_jobs: Callable[[], frozenset[str]]
    ) -> None:
        self.engine, self.scope = engine, scope
        self.emit, self.active_jobs = emit, active_jobs
        self.bus = getattr(engine, "event_bus", None)
        self.lock = threading.RLock()
        self.closed = False
        self.timer: threading.Timer | None = None
        self.jobs: set[str] = set()
        if self.bus is not None:
            self.bus.subscribe("*", self.on_event)
            runtime = getattr(engine, "agent_runtime", None)
            if runtime is not None:
                for job in runtime.list_jobs()[:128]:
                    if job.status not in {"completed", "cancelled", "failed"}:
                        self.on_event(AgentEvent(event_type="job_state_changed", source="bridge", job_id=job.job_id))

    def on_event(self, event: Any) -> None:
        if getattr(event, "event_type", "") not in {
            "job_state_changed",
            "job_cancelled",
            "job_resumed",
            "mission_completed",
            "mission_blocked",
            "mission_created",
        }:
            return
        job_id = str(getattr(event, "job_id", ""))
        if not job_id:
            return
        with self.lock:
            if self.closed:
                return
            if len(self.jobs) < 128:
                self.jobs.add(job_id)
            if self.timer is None:
                self.timer = threading.Timer(0.05, self.flush)
                self.timer.name = "nexo-mission-events"
                self.timer.daemon = True
                self.timer.start()

    def flush(self) -> None:
        with self.lock:
            if self.closed:
                return
            jobs, self.jobs = self.jobs, set()
            # No retener este lock al llamar active_jobs (toma lock de sesion).
            self.timer = None
        try:
            known = {row["mission_id"] for row in read_index(self.engine, self.scope)}
            for job_id in jobs:
                job = self.engine.agent_runtime.get_job(job_id)
                status = {
                    "queued": "queued",
                    "planning": "running",
                    "running": "running",
                    "validating": "running",
                    "repairing": "running",
                    "awaiting_approval": "awaiting_approval",
                    "blocked": "interrupted",
                    "awaiting_user_decision": "interrupted",
                    "failed": "failed",
                    "cancelled": "idle",
                    "completed": "idle",
                }.get(job.status, "interrupted")
                self.emit(runtime_status(self.scope, status, operation_id=f"mission:{job_id}"))
                mission_id = job.artifacts.get("mission_id")
                if mission_id not in known:
                    continue
                view = mission_snapshot(self.engine, self.scope, mission_id, self.active_jobs())
                with self.lock:
                    if self.closed:
                        return
                if view is not None:
                    self.emit({"type": "mission.snapshot", "conversation_id": self.scope, "mission": view})
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            # Borrado/rebind/cierre concurrente: no emitir un exito inventado.
            return

    def close(self) -> None:
        with self.lock:
            self.closed = True
            timer, self.timer = self.timer, None
            self.jobs.clear()
        if timer is not None:
            timer.cancel()
        if self.bus is not None:
            self.bus.unsubscribe("*", self.on_event)
