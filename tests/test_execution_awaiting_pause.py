"""Regresion NX-01: una accion cuyo RESULTADO exige confirmacion explicita debe
pausar el job en awaiting_approval, aunque la ACCION sea auto-aprobable (preview).

Bug original: propose_patch (PATCH_PREVIEW_ACTIONS, auto-aprobable) devolvia el
action en 'awaiting_approval' con pending_patch policy=confirm; el loop reactivo
lo auto-aprobaba, re-ejecutaba la MISMA accion cada tick, quemaba el presupuesto
de pasos y el job terminaba 'completed' sin exponer nunca la aprobacion.
"""

import unittest

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.jobs import AgentJob, JobStatus
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.runtime.execution import JobExecutor


def _pending_patch(policy: str) -> PendingPatch:
    return PendingPatch(
        changes=(ProposedFileChange(path="src/app.py", content="x = 1\n"),),
    ).with_confirmation(
        risk_class="FILE_WRITE",
        confirmation_policy=policy,
        confirmation_token="",
    )


class _ProposePatchExecutor:
    """Reproduce el contrato real de execute_propose_patch (agent_action_patching)."""

    patcher = None
    shell_runner = None

    def __init__(self, policy: str = "confirm") -> None:
        self.policy = policy
        self.calls = 0

    def execute(self, action, **kwargs):
        self.calls += 1
        pending = _pending_patch(self.policy)
        if self.policy == "auto_approve":
            done = action.with_status("completed", result={"pending_patch": pending.to_dict()})
            return ActionExecutionResult(done, "Patch aplicable sin confirmacion.", requires_approval=False)
        awaiting = action.with_status(
            "awaiting_approval",
            result={"pending_patch": pending.to_dict(), "paths": list(pending.paths)},
        )
        return ActionExecutionResult(
            awaiting,
            "Patch propuesto y pendiente de aprobacion.",
            requires_approval=True,
            pending_patch=pending,
        )


class _ConfirmResultExecutor:
    """Accion auto-aprobable (run_tests) cuyo resultado exige confirm explicito.

    Cubre la segunda rama del bug (result.requires_approval sin pending_patch):
    p.ej. perfil untrusted_repo elevando TEST_EXECUTION a confirm.
    """

    patcher = None
    shell_runner = None

    def __init__(self) -> None:
        self.calls = 0

    def execute(self, action, **kwargs):
        self.calls += 1
        awaiting = action.with_status(
            "awaiting_approval",
            result={"confirmation_policy": "confirm", "outcome": "pending"},
        )
        return ActionExecutionResult(
            awaiting,
            "Ejecucion de tests requiere confirmacion del operador.",
            requires_approval=True,
        )


def _job_with_action(action: AgentAction, max_steps: int = 5) -> AgentJob:
    job = AgentJob.create(
        kind="mission",
        objective="regresion NX-01",
        input_query="regresion NX-01",
        autonomous=True,
        artifacts={"actions": [action.to_dict()], "max_decision_steps": max_steps},
    )
    return job.transition_to(JobStatus.PLANNING.value, reason="test")


class ProposePatchConfirmPausesTests(unittest.TestCase):
    def test_confirm_result_pauses_on_first_tick(self) -> None:
        action = AgentAction(
            action_id="act_1",
            action_type="propose_patch",
            args={"changes": [{"path": "src/app.py", "content": "x = 1\n"}]},
        )
        stub = _ProposePatchExecutor(policy="confirm")
        executor = JobExecutor(action_executor=stub)
        job = _job_with_action(action)

        job = executor.execute(job)

        self.assertEqual(job.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(stub.calls, 1)
        self.assertEqual(job.artifacts.get("executed_step_count"), 1)
        pending = job.artifacts.get("pending_action") or {}
        self.assertEqual(pending.get("action_id"), "act_1")
        # El patch queda expuesto para el flujo de aprobacion, no auto-aprobado.
        self.assertIsNotNone(job.pending_patch)

    def test_confirm_result_never_completes_by_budget_exhaustion(self) -> None:
        action = AgentAction(
            action_id="act_1",
            action_type="propose_patch",
            args={"changes": [{"path": "src/app.py", "content": "x = 1\n"}]},
        )
        stub = _ProposePatchExecutor(policy="confirm")
        executor = JobExecutor(action_executor=stub)
        job = _job_with_action(action, max_steps=5)

        for _ in range(8):
            job = executor.execute(job)
            if job.status != JobStatus.RUNNING.value:
                break

        self.assertNotEqual(job.status, JobStatus.COMPLETED.value)
        self.assertEqual(job.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(stub.calls, 1, "la accion no debe re-ejecutarse en bucle")

    def test_auto_approve_policy_does_not_pause(self) -> None:
        action = AgentAction(
            action_id="act_1",
            action_type="propose_patch",
            args={"changes": [{"path": "src/app.py", "content": "x = 1\n"}]},
        )
        stub = _ProposePatchExecutor(policy="auto_approve")
        executor = JobExecutor(action_executor=stub)
        job = _job_with_action(action)

        job = executor.execute(job)

        self.assertNotEqual(job.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(stub.calls, 1)

    def test_non_preview_awaiting_action_pauses_without_reexecution(self) -> None:
        action = AgentAction(
            action_id="act_1",
            action_type="apply_patch",
            args={},
            status="awaiting_approval",
        )
        stub = _ProposePatchExecutor(policy="confirm")
        executor = JobExecutor(action_executor=stub)
        job = _job_with_action(action)

        job = executor.execute(job)

        self.assertEqual(job.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(stub.calls, 0, "una accion sensible awaiting no debe re-ejecutarse")

    def test_confirm_result_without_pending_patch_pauses(self) -> None:
        action = AgentAction(action_id="act_1", action_type="run_tests", args={})
        stub = _ConfirmResultExecutor()
        executor = JobExecutor(action_executor=stub)
        job = _job_with_action(action)

        job = executor.execute(job)

        self.assertEqual(job.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(stub.calls, 1)


if __name__ == "__main__":
    unittest.main()
