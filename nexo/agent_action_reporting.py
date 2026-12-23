from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nexo.tool_evidence import OperationalClaimDecision, OperationalClaimGuard

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction

LOGGER = logging.getLogger(__name__)


def _guard_operational_claim(
    executor: ActionExecutor,
    text: str,
    *,
    job_id: str,
    mission_id: str,
) -> OperationalClaimDecision:
    ledger = getattr(executor, "tool_evidence_ledger", None)
    decision = OperationalClaimGuard().validate(text, ledger, job_id=job_id, mission_id=mission_id)
    if ledger is not None:
        try:
            profile = getattr(getattr(executor, "project_context", None), "profile", None)
            ledger.record_response_guard(
                ok=decision.allowed,
                missing_claims=decision.missing_claims,
                workspace=getattr(profile, "root_path", ""),
                source="agent_action_reporting",
                job_id=job_id,
                mission_id=mission_id,
            )
        except Exception as exc:
            # La decisión del guard ya es fail-closed; un append de auditoría no
            # debe convertir un bloqueo correcto en un error de ejecución.
            # Se registra sin el texto de la respuesta ni la traza.
            LOGGER.warning("Auditoria del guard de claims no registrada (job %s): %s", job_id, exc.__class__.__name__)
    return decision


def execute_request_approval(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    del executor
    awaiting = action.with_status("awaiting_approval", result={"reason": action.args.get("reason", "")})
    return ActionExecutionResult(awaiting, "Aprobacion requerida.", requires_approval=True)


def execute_ask_user(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult
    from nexo.ask_user import AskUserRequest

    del executor
    request = AskUserRequest.from_payload(dict(action.args))
    awaiting = action.with_status(
        "awaiting_approval",
        result={"ask_user": request.to_dict(), "kind": "ask_user"},
    )
    return ActionExecutionResult(
        awaiting,
        f"Decision del usuario requerida: {request.question}",
        requires_approval=True,
    )


def execute_emit_report(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    mission_id: str = "",
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    body = str(action.args.get("body", ""))
    decision = _guard_operational_claim(
        executor,
        body,
        job_id=job_id,
        mission_id=mission_id,
    )
    if not decision.allowed:
        blocked = action.with_status(
            "blocked",
            result={
                "report": decision.response,
                "claims_blocked": list(decision.missing_claims),
                "required_tools": list(decision.required_tools),
            },
        )
        return ActionExecutionResult(
            blocked,
            "Reporte bloqueado: falta evidencia operacional.",
            blocked_reason="; ".join(decision.missing_claims),
        )
    completed = action.with_status("completed", result={"report": body})
    return ActionExecutionResult(completed, "Reporte emitido.")


def execute_final_report(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    mission_id: str = "",
) -> ActionExecutionResult:
    return execute_emit_report(executor, action, job_id=job_id, mission_id=mission_id)


def execute_close_job(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    mission_id: str = "",
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    final_result = str(action.args.get("final_result", ""))
    decision = _guard_operational_claim(
        executor,
        final_result,
        job_id=job_id,
        mission_id=mission_id,
    )
    if not decision.allowed:
        blocked = action.with_status(
            "blocked",
            result={
                "final_result": decision.response,
                "claims_blocked": list(decision.missing_claims),
                "required_tools": list(decision.required_tools),
            },
        )
        return ActionExecutionResult(
            blocked,
            "Cierre bloqueado: falta evidencia operacional.",
            blocked_reason="; ".join(decision.missing_claims),
        )
    completed = action.with_status("completed", result={"final_result": final_result})
    return ActionExecutionResult(completed, "Job listo para cierre.")


def execute_close_mission(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    mission_id: str = "",
) -> ActionExecutionResult:
    return execute_close_job(executor, action, job_id=job_id, mission_id=mission_id)
