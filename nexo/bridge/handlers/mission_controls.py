from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.mission_catalog import resumable_job


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        operation = str(request.get("type"))
        try:
            if set(request) - {"type", "id", "conversation_id", "mission_id"}:
                raise ValueError("Campos de reanudacion no admitidos")
            mission_id = request.get("mission_id")
            if not isinstance(mission_id, str) or not re.fullmatch(r"mission_[0-9a-f]{12}", mission_id):
                raise ValueError("Id de mision invalido")
            session = context.session()

            if operation == "mission.cancel":
                # La sesion fija el engine mientras se acepta STOP, incluso si el
                # conductor mantiene ocupado el lock del runtime.
                with session._lock:
                    if session._closed or session._binding_update:
                        raise ValueError("La conversacion no esta disponible")
                    runtime = session.engine.agent_runtime
                    job_id = resumable_job(session.engine, context.conversation_id, mission_id)
                    acquired = runtime._mutation_lock.acquire(blocking=False)
                    try:
                        if acquired:
                            job = runtime.cancel_job(job_id)
                            status = job.status
                        else:
                            job = runtime.request_cancel_job(job_id)
                            status = "cancel_requested"
                    finally:
                        if acquired:
                            runtime._mutation_lock.release()
                context.emit(
                    {
                        "type": "mission.cancel.result",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "mission_id": mission_id,
                        "job_id": job.job_id,
                        "status": status,
                    }
                )
                return

            def resume(engine: Any) -> None:
                job_id = resumable_job(engine, context.conversation_id, mission_id)
                job = session.resume_mission_job(job_id)
                context.emit(
                    {
                        "type": "mission.resume.result",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "mission_id": mission_id,
                        "job_id": job.job_id,
                        "status": job.status,
                    }
                )

            if not session.sync_bindings_if_idle(resume):
                raise ValueError("La conversacion esta ocupada")
        except Exception as exc:  # noqa: BLE001 - error correlado sin texto externo
            context.emit(
                events.error(
                    f"{operation}: {type(exc).__name__}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return {"mission.resume": handle, "mission.cancel": handle}


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"mission_controls": 1} if all(registry.get(key) is handle for key in handlers()) else {}
