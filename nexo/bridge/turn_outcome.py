"""Proyeccion del estado backend al evento de resultado del turno."""

from __future__ import annotations

from typing import Any

import nexo.bridge.protocol as protocol
from nexo.turn_outcomes import TurnOutcomeState, outcome_from_validation


def turn_outcome(engine: Any, transport_status: str, awaiting_approval: bool = False) -> TurnOutcomeState:
    """Usa estado de producto persistido en el engine, no solo el transporte."""
    if awaiting_approval:
        return TurnOutcomeState.needs_input()
    task_state = getattr(engine, "last_task_state", None)
    task_status = str(getattr(task_state, "status", "") or "").lower()
    current_step = str(getattr(task_state, "current_step", "") or "").lower()
    context = tuple(getattr(task_state, "dynamic_context", ()) or ())
    if (
        task_status == "blocked"
        and current_step == "model_call"
        and any("proveedor de modelo fallo durante el ciclo de respuesta" in str(item).lower() for item in context)
    ):
        return TurnOutcomeState.provider_unavailable()
    if task_status in {"awaiting_input", "awaiting_user_decision"}:
        return TurnOutcomeState.needs_input()
    if task_status in {"blocked", "failed"}:
        return outcome_from_validation(
            status="FAIL", classification="", task_status=task_status, awaiting_input=False, auto_model=False
        )
    if task_status in {"partially_completed", "review_warning", "interrupted"}:
        return TurnOutcomeState("partial", ("retry",))
    if transport_status == protocol.TURN_ERROR:
        return TurnOutcomeState("partial", ("retry", "view_diagnostic"))
    if transport_status == protocol.TURN_CANCELLED:
        return TurnOutcomeState("partial", ("retry",))
    return TurnOutcomeState.ok()
