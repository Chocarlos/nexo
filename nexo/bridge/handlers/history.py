"""Optional, bounded product transcript pages (not the model's context memory)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.transcript import TranscriptStore


def history_page_event(
    engine: Any, conversation_id: str, *, before: str | None = None, limit: int = 50, request_id: Any = None
) -> dict[str, Any] | None:
    store = getattr(getattr(engine, "session", None), "transcript", None)
    if not isinstance(store, TranscriptStore):
        return None
    if store.conversation_id != conversation_id:
        raise ValueError("El historial pertenece a otra conversacion")
    page = store.page(before=before, limit=limit)
    # Use the same wire allowlist as core history for structural attachment refs.
    safe = events.conversation_history(conversation_id, page["messages"])["messages"]
    page["messages"] = [
        {"id": original["id"], **message} for original, message in zip(page["messages"], safe, strict=True)
    ]
    return {
        "type": "conversation.history.page",
        "conversation_id": conversation_id,
        **({"id": request_id} if request_id is not None else {}),
        **page,
    }


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    try:
        if set(request) - {"type", "id", "conversation_id", "before", "limit"}:
            raise ValueError("Campos de historial no admitidos")
        event = history_page_event(
            context.session().engine,
            context.conversation_id,
            before=request.get("before"),
            limit=request.get("limit", 50),
            request_id=context.request_id,
        )
        if event is None:
            raise ValueError("El historial de producto no esta disponible")
        context.emit(event)
    except (ValueError, OSError) as exc:
        context.emit(events.error(str(exc), conversation_id=context.conversation_id, request_id=context.request_id))


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.HISTORY_VIEW_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"history_view": 1} if all(registry.get(name) is handle for name in handlers()) else {}
