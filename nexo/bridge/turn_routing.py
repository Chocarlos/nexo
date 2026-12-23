"""Publish this execution's routing facts before its terminal event."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nexo.model_routing_trace import current_trace
from nexo.modes import DEFAULT_MODE, MODE_PROMPTS


def publish_turn_routing(
    engine: Any, conversation_id: str, turn_id: str, emit: Callable[[dict[str, Any]], None]
) -> None:
    trace = current_trace()
    if trace is None:
        return
    facts = trace.seal()
    session = getattr(engine, "session", None)
    configured = getattr(session, "mode", DEFAULT_MODE)
    configured = configured if isinstance(configured, str) and configured in MODE_PROMPTS else DEFAULT_MODE
    facts["pinned_mode"] = configured if getattr(session, "mode_is_pinned", False) else None
    facts["effective_mode"] = facts["effective_mode"] or configured
    emit({"type": "turn.routing", "conversation_id": conversation_id, "turn_id": turn_id, **facts})
