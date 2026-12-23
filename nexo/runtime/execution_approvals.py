from __future__ import annotations

from dataclasses import replace
from typing import Any

from nexo.agent_actions import AgentAction
from nexo.approval_grants import ApprovalGrant
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.execution_transitions import transition_job


def executor_controls_confirmation(action_executor: object, action: AgentAction) -> bool:
    checker = getattr(action_executor, "controls_confirmation_for_action", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(action))
    except (AttributeError, TypeError, ValueError):
        return False


def approval_metadata_for_action(action_executor: Any, action: AgentAction) -> dict[str, object]:
    metadata: dict[str, object] = {"confirmation_policy": "confirm", "confirmation_token": ""}
    if action_executor is None:
        return metadata
    try:
        if action.action_type == "apply_patch":
            patcher = getattr(action_executor, "patcher", None)
            patch_from_action = getattr(action_executor, "_patch_from_action", None)
            if patcher is None or patch_from_action is None:
                return metadata
            pending_patch = patch_from_action(action)
            decision = patcher.assess(pending_patch)
            return {
                "risk_class": decision.risk_class.value,
                "confirmation_policy": decision.confirmation_policy,
                "confirmation_token": decision.confirmation_token,
            }
        shell_runner = getattr(action_executor, "shell_runner", None)
        if shell_runner is None:
            return metadata
        if action.action_type in {"run_safe_command", "run_read_only_command"}:
            pending = shell_runner.prepare_command(str(action.args.get("command", "")))
        elif action.action_type == "run_tests":
            pending = shell_runner.prepare_internal_test_action()
        else:
            pending = None
        if pending is None:
            return metadata
        return {
            "risk_class": pending.risk_class,
            "confirmation_policy": pending.confirmation_policy,
            "confirmation_token": pending.confirmation_token,
        }
    except (AttributeError, TypeError, ValueError):
        return metadata


def auto_approval_denial_reason(job: AgentJob, action: AgentAction, risk_class: str = "") -> str:
    if not job.autonomous:
        return "job no es autonomous"
    if action.action_type == "apply_patch":
        return "apply_patch nunca se autoaprueba"
    if str(risk_class or action.risk_class).upper() in {"SHELL_UNSAFE", "FILE_DELETE"}:
        return "riesgo no autoaprobable"
    if action.requires_confirmation:
        return "accion solicita confirmacion explicita"
    return "politica no autoaprobable"


def pause_for_action(
    job: AgentJob,
    actions: tuple[AgentAction, ...],
    action: AgentAction,
    reason: str,
    *,
    action_executor: Any,
) -> AgentJob:
    artifacts = dict(job.artifacts)
    artifacts["actions"] = [item.to_dict() for item in actions]
    approval_metadata = approval_metadata_for_action(action_executor, action)
    artifacts["pending_action"] = {
        "action_id": action.action_id,
        "action_type": action.action_type,
        "requires_confirmation": True,
        "risk_class": str(approval_metadata.get("risk_class", action.risk_class) or action.risk_class),
        "confirmation_policy": str(approval_metadata.get("confirmation_policy", "confirm") or "confirm"),
        "confirmation_token": str(approval_metadata.get("confirmation_token", "") or ""),
        "no_auto_approval_reason": auto_approval_denial_reason(job, action, action.risk_class),
    }
    paused = replace(job.with_runtime_payload(artifacts=artifacts), requires_approval=True)
    return transition_job(paused, JobStatus.AWAITING_APPROVAL.value, reason)


def approval_grant_for_action(job: AgentJob, action: AgentAction) -> dict[str, object] | None:
    raw_grants = job.artifacts.get("approval_grants")
    if not isinstance(raw_grants, list):
        return None
    fallback: dict[str, object] | None = None
    for item in reversed(raw_grants):
        grant = ApprovalGrant.from_dict(item)
        if grant is None or grant.consumed:
            continue
        if grant.job_id == job.job_id and grant.action_id == action.action_id:
            payload = grant.to_dict()
            from nexo.approval_grants import _is_expired

            if not _is_expired(grant.expires_at):
                return payload
            if fallback is None:
                fallback = payload
    return fallback


def consume_approval_grant(job: AgentJob, action: AgentAction) -> AgentJob:
    raw_grants = job.artifacts.get("approval_grants")
    if not isinstance(raw_grants, list):
        return job
    changed = False
    next_grants: list[object] = []
    for item in raw_grants:
        grant = ApprovalGrant.from_dict(item)
        if (
            grant is not None
            and not grant.consumed
            and grant.job_id == job.job_id
            and grant.action_id == action.action_id
        ):
            next_grants.append(grant.consumed_copy().to_dict())
            changed = True
        else:
            next_grants.append(item)
    if not changed:
        return job
    artifacts = dict(job.artifacts)
    artifacts["approval_grants"] = next_grants
    return job.with_runtime_payload(artifacts=artifacts)
