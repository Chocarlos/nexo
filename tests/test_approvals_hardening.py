from __future__ import annotations

from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.approvals import ApprovalGate


def _job_with_pending_action(pending_action: dict, actions: list[dict]) -> AgentJob:
    """Construye un job que llega a AWAITING_APPROVAL con las acciones dadas."""
    job = AgentJob.create(
        kind="task",
        objective="approve",
        input_query="approve",
        requires_approval=True,
        artifacts={"pending_action": pending_action, "actions": actions},
    )
    return job.transition_to(JobStatus.PLANNING.value).transition_to(
        JobStatus.AWAITING_APPROVAL.value, reason="awaiting"
    )


def test_empty_action_id_approves_only_one_action_not_all() -> None:
    """Regresion: un pending_action sin action_id (p. ej. shell) no debe
    aprobar en bloque TODAS las acciones encoladas. Solo la awaiting_approval."""
    gate = ApprovalGate()
    # pending_action sin action_id, como el que produce un comando de shell.
    pending_action = {
        "description": "rm -rf build",
        "argv": ["rm", "-rf", "build"],
        "requires_confirmation": True,
        "risk_class": "SHELL_SAFE",
        "confirmation_policy": "confirm",
    }
    actions = [
        # La accion realmente confirmada por el operador.
        {
            "action_id": "shell-1",
            "action_type": "run_safe_command",
            "args": {},
            "requires_confirmation": True,
            "status": "awaiting_approval",
        },
        # Una accion sensible distinta que el operador nunca vio: NO debe quedar aprobada.
        {
            "action_id": "patch-2",
            "action_type": "apply_patch",
            "args": {},
            "requires_confirmation": True,
            "status": "pending",
        },
    ]
    job = _job_with_pending_action(pending_action, actions)

    approved = gate.approve(job)
    result_actions = approved.artifacts["actions"]

    # La accion awaiting_approval queda aprobada y desbloqueada.
    assert "approved" not in result_actions[0]["args"]
    assert result_actions[0]["requires_confirmation"] is False
    assert result_actions[0]["status"] == "pending"
    assert len(approved.artifacts["approval_grants"]) == 1
    assert approved.artifacts["approval_grants"][0]["action_id"] == "shell-1"

    # La OTRA accion sensible NO debe haber sido autoaprobada por arrastre.
    assert "approved" not in result_actions[1]["args"]
    assert result_actions[1]["requires_confirmation"] is True


def test_empty_action_id_does_not_clear_confirmation_on_unrelated_actions() -> None:
    """Aunque ninguna accion este en awaiting_approval, solo se aprueba una."""
    gate = ApprovalGate()
    pending_action = {"description": "shell", "requires_confirmation": True}
    actions = [
        {
            "action_id": "a",
            "args": {},
            "requires_confirmation": True,
            "status": "pending",
        },
        {
            "action_id": "b",
            "args": {},
            "requires_confirmation": True,
            "status": "pending",
        },
        {
            "action_id": "c",
            "args": {},
            "requires_confirmation": True,
            "status": "pending",
        },
    ]
    job = _job_with_pending_action(pending_action, actions)

    approved = gate.approve(job)
    result_actions = approved.artifacts["actions"]

    approved_count = len(approved.artifacts["approval_grants"])
    cleared_count = sum(1 for item in result_actions if item.get("requires_confirmation") is False)

    # Como mucho una accion aprobada / desbloqueada, nunca las tres.
    assert approved_count == 1
    assert cleared_count == 1


def test_matching_action_id_still_approves_targeted_action() -> None:
    """No regresar el caso contractual: con action_id concreto se aprueba el objetivo."""
    gate = ApprovalGate()
    pending_action = {"action_id": "a1", "requires_confirmation": True}
    actions = [
        {"action_id": "a1", "args": {}, "requires_confirmation": True, "status": "awaiting_approval"},
        {"action_id": "a2", "args": {}, "requires_confirmation": True, "status": "pending"},
    ]
    job = _job_with_pending_action(pending_action, actions)

    approved = gate.approve(job)
    result_actions = approved.artifacts["actions"]

    assert approved.status == JobStatus.RUNNING.value
    assert "approved" not in result_actions[0]["args"]
    assert approved.artifacts["approval_grants"][0]["action_id"] == "a1"
    assert result_actions[0]["requires_confirmation"] is False
    # La accion no objetivo permanece sin aprobar.
    assert "approved" not in result_actions[1]["args"]
    assert result_actions[1]["requires_confirmation"] is True


def test_single_pending_action_with_empty_id_still_approved() -> None:
    """Caso legitimo de una sola accion pendiente: debe seguir aprobandose."""
    gate = ApprovalGate()
    pending_action = {"description": "shell", "requires_confirmation": True}
    actions = [
        {
            "action_id": "only",
            "args": {},
            "requires_confirmation": True,
            "status": "awaiting_approval",
        },
    ]
    job = _job_with_pending_action(pending_action, actions)

    approved = gate.approve(job)
    result_actions = approved.artifacts["actions"]

    assert approved.status == JobStatus.RUNNING.value
    assert "approved" not in result_actions[0]["args"]
    assert approved.artifacts["approval_grants"][0]["action_id"] == "only"
    assert result_actions[0]["requires_confirmation"] is False


def test_pending_patch_unknown_confirmation_policy_fails_closed() -> None:
    job = AgentJob.create(
        kind="patch",
        objective="x",
        input_query="x",
    )
    job = job.with_runtime_payload(pending_patch={"changes": [], "confirmation_policy": "typo_policy"})
    gate = ApprovalGate()

    try:
        gate.requires_approval(job)
    except ValueError as exc:
        assert "confirmation_policy invalida" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("confirmation_policy invalida no fallo cerrado")
