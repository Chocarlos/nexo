"""Regresion C1: confirm_strict NO se satisface con approved=True en la ruta de jobs.

Antes, ActionExecutor._execute_apply_patch aplicaba un patch confirm_strict (p.ej.
crear .env / .github/workflows / FILE_DELETE) con solo approved=True, mientras la
CLI interactiva si exige el token exacto. Estas pruebas fijan que la ruta de jobs/
HTTP exige el confirmation_token correcto; sin el, vuelve a awaiting_approval.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.approval_grants import ApprovalGrant
from nexo.approval_tokens import matches_strict_token
from nexo.jobs import AgentJob, JobStatus
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.runtime.approvals import ApprovalGate


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    (root / "example.py").write_text("print('hola')\n", encoding="utf-8")
    return root


def _executor(root: Path) -> ActionExecutor:
    context = ProjectContextManager(root, ".chatbot_data")
    return ActionExecutor(project_context=context, patcher=RepoPatcher(context))


def _grant_for(executor: ActionExecutor, action: AgentAction, *, job_id: str = "job-test") -> dict[str, object]:
    pending = executor._patch_from_action(action)
    assert executor.patcher is not None
    decision = executor.patcher.assess(pending)
    return ApprovalGrant.create(
        job_id=job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class=decision.risk_class.value,
        confirmation_policy=decision.confirmation_policy,
        confirmation_token=decision.confirmation_token if decision.confirmation_policy == "confirm_strict" else "",
    ).to_dict()


def test_confirm_strict_not_applied_without_token(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={"approved": True, "changes": [{"path": ".env", "content": "API_KEY=secreto\n", "operation": "create"}]},
    )
    result = executor.execute(action)
    assert result.action.status == "awaiting_approval"
    assert result.requires_approval is True
    assert not (root / ".env").exists()  # no se aplico sin el token estricto


def test_first_apply_patch_pause_carries_strict_token_metadata(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={"changes": [{"path": ".env", "content": "API_KEY=secreto\n", "operation": "create"}]},
    )

    result = executor.execute(action)

    assert result.action.status == "awaiting_approval"
    assert result.action.result["confirmation_policy"] == "confirm_strict"
    assert result.action.result["confirmation_token"] == ".env"
    assert not (root / ".env").exists()


def test_confirm_strict_not_applied_with_wrong_token(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={
            "approved": True,
            "confirmation_token": "otra-cosa",
            "changes": [{"path": ".env", "content": "API_KEY=secreto\n", "operation": "create"}],
        },
    )
    result = executor.execute(action)
    assert result.action.status == "awaiting_approval"
    assert not (root / ".env").exists()


def test_confirm_strict_applied_with_approval_grant(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={
            "changes": [{"path": ".env", "content": "API_KEY=secreto\n", "operation": "create"}],
        },
    )
    grant = _grant_for(executor, action)
    result = executor.execute(action, job_id="job-test", approval_grant=grant)
    assert result.action.status == "completed"
    assert (root / ".env").read_text(encoding="utf-8") == "API_KEY=secreto\n"


@pytest.mark.parametrize("approved", ["false", "true", 1, 0, None, []])
def test_apply_patch_rejects_non_boolean_approved_without_side_effects(tmp_path: Path, approved: object) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={
            "approved": approved,
            "changes": [{"path": "created.py", "content": "x = 1\n", "operation": "create"}],
        },
    )

    result = executor.execute(action)

    assert result.action.status == "awaiting_approval"
    assert result.action.result["reason"] == "approval_grant_missing"
    assert not (root / "created.py").exists()


def test_apply_patch_false_approval_pauses_safely(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={"approved": False, "changes": [{"path": "created.py", "content": "x = 1\n", "operation": "create"}]},
    )

    result = executor.execute(action)

    assert result.action.status == "awaiting_approval"
    assert not (root / "created.py").exists()


def test_apply_patch_self_declared_read_only_risk_is_reclassified(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    executor = _executor(root)
    action = AgentAction.from_dict(
        {
            "action_type": "apply_patch",
            "risk_class": "READ_ONLY",
            "args": {"changes": [{"path": "created.py", "content": "x = 1\n", "operation": "create"}]},
        }
    )

    result = executor.execute(action)

    assert result.action.status == "awaiting_approval"
    assert result.action.result["risk_class"] == "FILE_CREATE"
    assert not (root / "created.py").exists()


def test_approved_string_false_delete_chain_is_rejected_before_filesystem(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    target = root / "example.py"
    before = target.read_text(encoding="utf-8")
    executor = _executor(root)
    action = AgentAction(
        action_type="apply_patch",
        args={
            "approved": "false",
            "changes": [{"path": "example.py", "content": "", "operation": "DELETE"}],
        },
    )

    result = executor.execute(action)

    assert result.action.status == "awaiting_approval"
    assert target.exists()
    assert target.read_text(encoding="utf-8") == before


def test_approval_gate_emits_grant_without_mutating_action_args() -> None:
    action = AgentAction(
        action_type="apply_patch",
        args={"changes": [{"path": ".env", "content": "x\n", "operation": "create"}]},
        requires_confirmation=True,
        status="awaiting_approval",
    )
    job = AgentJob.create(kind="patch", objective="x", input_query="x", artifacts={"actions": [action.to_dict()]})
    job = job.transition_to(JobStatus.PLANNING.value).transition_to(
        JobStatus.AWAITING_APPROVAL.value, reason="patch sensible"
    )
    job = job.with_runtime_payload(
        artifacts={
            **job.artifacts,
            "pending_action": {
                "requires_confirmation": True,
                "risk_class": "FILE_CREATE",
                "confirmation_policy": "confirm_strict",
                "confirmation_token": ".env",
            },
        }
    )

    approved = ApprovalGate().approve(job, confirmation_token=".env")
    approved_action = approved.artifacts["actions"][0]
    assert "approved" not in approved_action["args"]
    assert "confirmation_token" not in approved_action["args"]
    assert approved.artifacts["approval_grants"][0]["action_id"] == action.action_id
    assert approved.artifacts["approval_grants"][0]["confirmation_token_hash"]


def test_approval_gate_rejects_strict_action_without_human_token() -> None:
    action = AgentAction(
        action_type="apply_patch",
        args={"changes": [{"path": ".env", "content": "x\n", "operation": "create"}]},
        requires_confirmation=True,
        status="awaiting_approval",
    )
    job = AgentJob.create(kind="patch", objective="x", input_query="x", artifacts={"actions": [action.to_dict()]})
    job = job.transition_to(JobStatus.PLANNING.value).transition_to(
        JobStatus.AWAITING_APPROVAL.value, reason="patch sensible"
    )
    job = job.with_runtime_payload(
        artifacts={
            **job.artifacts,
            "pending_action": {
                "requires_confirmation": True,
                "confirmation_policy": "confirm_strict",
                "confirmation_token": ".env",
            },
        }
    )

    try:
        ApprovalGate().approve(job)
    except ValueError as exc:
        assert "confirmation_token exacto" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("ApprovalGate aprobo una accion estricta sin token humano")


def test_matches_strict_token_helper() -> None:
    assert matches_strict_token(".env", ".env") is True
    assert matches_strict_token(".ENV", ".env") is True  # case-insensitive (Windows paths)
    assert matches_strict_token("", ".env") is False
    assert matches_strict_token(".env", "") is False  # token esperado vacio nunca satisface
    assert matches_strict_token("otro", ".env") is False
