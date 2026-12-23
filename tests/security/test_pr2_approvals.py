from __future__ import annotations

from pathlib import Path
from types import MethodType

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.approval_grants import ApprovalGrant, validate_approval_grant
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager


def _executor(root: Path) -> ActionExecutor:
    (root / ".git").mkdir()
    context = ProjectContextManager(root, ".nexo_data")
    return ActionExecutor(project_context=context, patcher=RepoPatcher(context))


def _patch_action(content: str) -> AgentAction:
    return AgentAction(
        action_type="apply_patch",
        action_id="patch-1",
        args={"changes": [{"path": ".env", "content": content, "operation": "create"}]},
    )


def _grant(executor: ActionExecutor, action: AgentAction, job_id: str) -> dict[str, object]:
    assert executor.patcher is not None
    decision = executor.patcher.assess(executor._patch_from_action(action))
    return ApprovalGrant.create(
        job_id=job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class=decision.risk_class.value,
        confirmation_policy=decision.confirmation_policy,
        confirmation_token=decision.confirmation_token,
    ).to_dict()


def test_grant_rejects_other_job_one_byte_change_and_different_action() -> None:
    action = _patch_action("API_KEY=approved\n")
    grant = ApprovalGrant.create(
        job_id="job-approved",
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class="FILE_WRITE",
        confirmation_policy="confirm_strict",
        confirmation_token=".env",
    ).to_dict()
    base = {
        "action_id": action.action_id,
        "action_type": action.action_type,
        "args": action.args,
        "risk_class": "FILE_WRITE",
        "confirmation_policy": "confirm_strict",
        "confirmation_token": ".env",
    }
    assert validate_approval_grant(grant, job_id="job-replay", **base)[0] is False
    changed = _patch_action("API_KEY=approved!\n")
    assert (
        validate_approval_grant(
            grant, job_id="job-approved", args=changed.args, **{k: v for k, v in base.items() if k != "args"}
        )[0]
        is False
    )
    assert (
        validate_approval_grant(
            grant,
            job_id="job-approved",
            action_id="another-patch-action",
            action_type=action.action_type,
            args=action.args,
            risk_class="FILE_WRITE",
            confirmation_policy="confirm_strict",
            confirmation_token=".env",
        )[0]
        is False
    )


def test_patch_toctou_does_not_apply_content_changed_after_patch_parse(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    approved = _patch_action("API_KEY=approved\n")
    grant = _grant(executor, approved, "job-1")
    action = _patch_action("API_KEY=approved\n")
    original_check = executor._approval_grant_allows

    def change_payload_before_validation(_self, approval_grant, **kwargs):
        # Simula una mutacion concurrente entre el parseo del patch y el check
        # del grant: la accion valida como aprobada mientras el patch ya parseado
        # conserva el contenido no aprobado.
        action.args["changes"][0]["content"] = "API_KEY=unapproved\n"
        return original_check(
            approval_grant,
            job_id=kwargs["job_id"],
            action=kwargs["action"],
            risk_class=kwargs["risk_class"],
            confirmation_policy=kwargs["confirmation_policy"],
            confirmation_token=kwargs["confirmation_token"],
        )

    executor._approval_grant_allows = MethodType(change_payload_before_validation, executor)  # type: ignore[method-assign]
    result = executor.execute(action, job_id="job-1", approval_grant=grant)
    assert result.action.status == "completed"
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "API_KEY=approved\n"
