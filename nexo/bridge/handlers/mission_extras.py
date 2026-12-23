"""Negotiated, conversation-bound readers for MissionExtras; no runtime mutations."""

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.mission_extras as mission_extras
import nexo.bridge.process_stream as process_stream
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    stream_session = None
    sequence = None
    stream_id = request.get("stream_id")
    if (
        context.request_type in protocol.PROCESS_OUTPUT_REQUEST_TYPES
        and set(request) <= {"type", "id", "conversation_id", "stream_id"}
        and isinstance(stream_id, str)
        and 1 <= len(stream_id) <= 64
        and all(c.isascii() and (c.isalnum() or c in "_-") for c in stream_id)
    ):
        stream_session = context.session()
        sequence = process_stream.reserve(stream_session, stream_id, subscribe=context.request_type == "proc.subscribe")

    def run() -> None:
        try:
            allowed = {"type", "id", "conversation_id"}
            if context.request_type in protocol.PROCESS_OUTPUT_REQUEST_TYPES:
                allowed.add("stream_id")
            if context.request_type == "mission.subagents.get":
                allowed.add("mission_id")
            if set(request) - allowed:
                raise ValueError("Campos de extras de mision no admitidos")
            session = stream_session or context.session()
            if context.request_type in protocol.PROCESS_OUTPUT_REQUEST_TYPES:
                stream_id = request.get("stream_id")
                if (
                    not isinstance(stream_id, str)
                    or not 1 <= len(stream_id) <= 64
                    or not all(c.isascii() and (c.isalnum() or c in "_-") for c in stream_id)
                ):
                    raise ValueError("Id de stream invalido")
                active = process_stream.configure(
                    session, stream_id, subscribe=context.request_type == "proc.subscribe", sequence=sequence
                )
                context.emit(
                    {
                        "type": "proc.stream.status",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "stream_id": stream_id,
                        "active": active,
                    }
                )
                return
            if context.request_type == "mission.subagents.get":
                mission_id = request.get("mission_id")
                if mission_id is not None and (not isinstance(mission_id, str) or not 1 <= len(mission_id) <= 64):
                    raise ValueError("Id de mision invalido")
                snapshot = mission_extras.subagents(session, mission_id)
            elif context.request_type == "proc.list":
                snapshot = mission_extras.processes(session)
            else:
                snapshot = mission_extras.patches(session)
            context.emit(
                {
                    "type": "mission.extras.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "extras": snapshot,
                }
            )
        except Exception as exc:  # noqa: BLE001 - transport boundary, correlated and redacted
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: no se pudieron consultar los datos de mision",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.MISSION_EXTRAS_REQUEST_TYPES | protocol.PROCESS_OUTPUT_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    result = {}
    if all(registry.get(name) is handle for name in protocol.MISSION_EXTRAS_REQUEST_TYPES):
        result["mission_extras"] = 1
    if all(registry.get(name) is handle for name in protocol.PROCESS_OUTPUT_REQUEST_TYPES):
        result["process_output"] = 1
    return result
