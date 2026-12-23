"""Governed, idle-only response-focus settings over the existing session store."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.turn_modes import mode_snapshot, set_response_mode, validate_mode_change


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            allowed = {"type", "id", "conversation_id"}
            if context.request_type == "mode.set":
                allowed |= {"control", "mode"}
                validate_mode_change(request.get("control"), request.get("mode"))
            if set(request) - allowed:
                raise ValueError("Campos de enfoque no admitidos")
            result = {}

            def update(engine: Any) -> None:
                snapshot = (
                    set_response_mode(engine.session, request.get("control"), request.get("mode"))
                    if context.request_type == "mode.set"
                    else mode_snapshot(engine.session)
                )
                result.update(snapshot)

            if not context.session().sync_bindings_if_idle(update):
                context.emit(events.busy(context.request_id, context.conversation_id))
                return
            context.emit(
                {
                    "type": "mode.changed",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "mode": result,
                }
            )
        except Exception as exc:  # noqa: BLE001 - correlated transport boundary
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.MODE_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"response_modes": 1} if all(registry.get(name) is handle for name in handlers()) else {}
