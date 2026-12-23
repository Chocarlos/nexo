"""Bounded product history for completed or interrupted turns."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from nexo.credentials import scrub_secret_arguments
from nexo.redaction import redact_sensitive_text
from nexo.turn_outcomes import OUTCOMES, RECOVERY_ACTIONS

MAX_TRACE_PHASES = 16
MAX_TRACE_TOOLS = 12
_ID = re.compile(r"[A-Za-z0-9_:.\-]{1,120}\Z")
_STATUSES = frozenset({"ok", "awaiting_approval", "error", "cancelled"})


def valid_trace_turn_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _text(value: object, limit: int) -> str:
    return redact_sensitive_text(scrub_secret_arguments(value), limit) if isinstance(value, str) else ""


def _number(value: object, ceiling: int) -> int | None:
    return value if type(value) is int and 0 <= value <= ceiling else None


def _timestamp(value: object) -> int:
    return _number(value, (1 << 53) - 1) or 0


def safe_turn_trace(value: object) -> dict[str, Any] | None:
    """Project only safe display data. History entries grant no repeat authority."""
    if not isinstance(value, Mapping) or not valid_trace_turn_id(value.get("turn_id")):
        return None
    status = value.get("status")
    if not isinstance(status, str) or status not in _STATUSES:
        return None
    outcome = value.get("outcome")
    raw_actions = value.get("recovery_actions")
    actions = (
        list(dict.fromkeys(action for action in raw_actions if isinstance(action, str) and action in RECOVERY_ACTIONS))
        if isinstance(raw_actions, (tuple, list))
        else []
    )
    patch_id = value.get("patch_id")

    phases = []
    raw_phases = value.get("phases")
    if isinstance(raw_phases, (list, tuple)):
        for row in raw_phases[-MAX_TRACE_PHASES:]:
            if isinstance(row, Mapping) and (stage := _text(row.get("stage"), 64)):
                phases.append(
                    {
                        "stage": stage,
                        "message": _text(row.get("message"), 240),
                        "iteration": _number(row.get("iteration"), 10_000) or 0,
                        "at": _timestamp(row.get("at")),
                    }
                )

    tools = []
    raw_tools = value.get("tools")
    if isinstance(raw_tools, (list, tuple)):
        for row in raw_tools[-MAX_TRACE_TOOLS:]:
            if not isinstance(row, Mapping) or not (name := _text(row.get("name"), 128)):
                continue
            tools.append(
                {
                    "name": name,
                    "status": _text(row.get("status"), 64),
                    "output": _text(row.get("output"), 480),
                    "target": _text(row.get("target"), 180),
                    "duration_ms": _number(row.get("duration_ms"), 10**9),
                    "at": _timestamp(row.get("at")),
                }
            )
    return {
        "turn_id": value["turn_id"],
        "status": status,
        "phases": phases,
        "tools": tools,
        "started_at": _timestamp(value.get("started_at")),
        "ended_at": _timestamp(value.get("ended_at")),
        **(
            {"outcome": outcome, "recovery_actions": actions}
            if isinstance(outcome, str) and outcome in OUTCOMES
            else {}
        ),
        **({"patch_id": patch_id} if valid_trace_turn_id(patch_id) else {}),
    }
