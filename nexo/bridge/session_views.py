"""Read-only scope and history projections used when a conversation is opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import nexo.bridge.events as events
from nexo.bridge.engine_calls import process_turn as call_engine
from nexo.bridge.handlers.history import history_page_event


def scope_event(engine: Any, conversation_id: str) -> dict[str, Any]:
    scope = getattr(engine, "conversation_scope", None)
    if scope is None:
        return events.conversation_scope(conversation_id, {})
    payload = scope.to_dict()
    payload["working_directories"] = [item.to_dict() for item in scope.working_directory_statuses()]
    return events.conversation_scope(conversation_id, payload)


def history_event(engine: Any, conversation_id: str) -> dict[str, Any]:
    memory = getattr(getattr(engine, "session", None), "memory", None)
    snapshot = getattr(memory, "snapshot", None)
    if not callable(snapshot):
        return events.conversation_history(conversation_id, ())
    raw_snapshot = snapshot()
    raw_messages = raw_snapshot[0] if isinstance(raw_snapshot, tuple) and raw_snapshot else ()
    messages = (
        [
            {
                "role": str(message.get("role", "")),
                "content": str(message.get("content", "")),
                "attachment_refs": message.get("attachment_refs", ()),
            }
            for message in raw_messages
            if isinstance(message, dict)
        ]
        if isinstance(raw_messages, (list, tuple))
        else []
    )
    return events.conversation_history(conversation_id, messages)


def history_events(engine: Any, conversation_id: str) -> tuple[dict[str, Any], ...]:
    legacy = history_event(engine, conversation_id)
    page = history_page_event(engine, conversation_id)
    return (legacy, page) if page is not None else (legacy,)


def emit_history(engine: Any, conversation_id: str, emit: Callable[[dict[str, Any]], None]) -> None:
    for event in history_events(engine, conversation_id):
        emit(event)


def process_turn(
    engine: Any, *args: Any, conversation_id: str, emit: Callable[[dict[str, Any]], None], **kwargs: Any
) -> Any:
    transcript = getattr(getattr(engine, "session", None), "transcript", None)
    generation = transcript.generation if transcript is not None else None
    try:
        return call_engine(engine, *args, **kwargs)
    finally:
        if transcript is not None and transcript.generation != generation:
            page = history_page_event(engine, conversation_id)
            if page is not None:
                emit(page)
