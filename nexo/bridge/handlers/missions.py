"""``mission.get``: ultima mision autonoma de la conversacion (viva o leida de disco).

La proyeccion la escribe solo ``nexo.bridge.mission_projection``; aqui no se calcula nada
propio. Durante un turno en curso devuelve la ultima emision viva del ``MissionTracker``;
fuera de turno, la ultima mision registrada en el directorio de la conversacion (las que
quedaron a medias salen como ``interrupted``). Sin misiones responde ``mission: null``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.mission_catalog import mission_catalog, mission_report, mission_snapshot
from nexo.bridge.mission_projection import latest_projection


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            allowed = {"type", "id", "conversation_id"}
            if context.request_type == "mission.list":
                allowed |= {"offset", "limit"}
            elif context.request_type == "mission.report.get":
                allowed.add("mission_id")
            if set(request) - allowed:
                raise ValueError("Campos de mision no admitidos")
            session = context.session()
            if context.request_type == "mission.list":
                catalog = mission_catalog(
                    session.engine,
                    context.sessions(),
                    offset=request.get("offset", 0),
                    limit=request.get("limit", 20),
                )
                context.emit(
                    {
                        "type": "mission.catalog",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "catalog": catalog,
                    }
                )
                return
            if context.request_type == "mission.report.get":
                mission_id = request.get("mission_id")
                if not isinstance(mission_id, str):
                    raise ValueError("Id de mision invalido")
                report = mission_report(session.engine, context.conversation_id, mission_id, session.live_mission())
                context.emit(
                    {
                        "type": "mission.report",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "report": report,
                    }
                )
                return
            mission = session.live_mission() or latest_projection(session.engine, context.conversation_id)
            if mission is not None and session.live_mission() is None:
                mission = (
                    mission_snapshot(
                        session.engine, context.conversation_id, mission["mission_id"], session.continuation_jobs()
                    )
                    or mission
                )

            context.emit(
                {
                    "type": "mission.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "mission": mission,
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.MISSION_VIEW_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return (
        {"missions_view": 1, "mission_catalog": 1} if all(registry.get(name) is handle for name in handlers()) else {}
    )
