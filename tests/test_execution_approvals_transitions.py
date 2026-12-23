"""Cobertura de ramas de error para runtime/execution_approvals y
runtime/execution_transitions (NX-12): fallos, grants consumidos, metadatos
de aprobacion degradados y transiciones invalidas.
"""

import unittest

from nexo.agent_actions import AgentAction
from nexo.approval_grants import ApprovalGrant
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.execution_approvals import (
    approval_grant_for_action,
    approval_metadata_for_action,
    auto_approval_denial_reason,
    consume_approval_grant,
    pause_for_action,
)
from nexo.runtime.execution_transitions import legacy_complete, transition_job

_DEFAULT_METADATA = {"confirmation_policy": "confirm", "confirmation_token": ""}


def _job(status: str = JobStatus.PLANNING.value, *, autonomous: bool = True, **artifacts) -> AgentJob:
    job = AgentJob.create(
        kind="mission",
        objective="cobertura approvals",
        input_query="cobertura approvals",
        autonomous=autonomous,
        artifacts=artifacts or None,
    )
    if status != job.status:
        job = job.transition_to(status, reason="test setup")
    return job


def _action(action_type: str = "apply_patch", **kwargs) -> AgentAction:
    return AgentAction(action_id="act_1", action_type=action_type, args=kwargs.pop("args", {}), **kwargs)


class _PendingCommand:
    risk_class = "SHELL_GIT_WRITE"
    confirmation_policy = "confirm_strict"
    confirmation_token = "tok-123"


class _ShellRunnerStub:
    def __init__(self, pending=None, raises: bool = False) -> None:
        self._pending = pending
        self._raises = raises

    def prepare_command(self, command: str):
        if self._raises:
            raise ValueError("comando invalido")
        return self._pending

    def prepare_internal_test_action(self):
        if self._raises:
            raise ValueError("perfil invalido")
        return self._pending


class ApprovalMetadataTests(unittest.TestCase):
    def test_none_executor_returns_default(self) -> None:
        self.assertEqual(approval_metadata_for_action(None, _action()), _DEFAULT_METADATA)

    def test_apply_patch_without_patcher_returns_default(self) -> None:
        executor = type("E", (), {"patcher": None, "_patch_from_action": None})()
        self.assertEqual(approval_metadata_for_action(executor, _action("apply_patch")), _DEFAULT_METADATA)

    def test_shell_command_propagates_risk_decision(self) -> None:
        executor = type("E", (), {"shell_runner": _ShellRunnerStub(pending=_PendingCommand())})()
        metadata = approval_metadata_for_action(executor, _action("run_safe_command", args={"command": "git add ."}))
        self.assertEqual(metadata["risk_class"], "SHELL_GIT_WRITE")
        self.assertEqual(metadata["confirmation_policy"], "confirm_strict")
        self.assertEqual(metadata["confirmation_token"], "tok-123")

    def test_run_tests_uses_internal_test_profile(self) -> None:
        executor = type("E", (), {"shell_runner": _ShellRunnerStub(pending=_PendingCommand())})()
        metadata = approval_metadata_for_action(executor, _action("run_tests"))
        self.assertEqual(metadata["confirmation_policy"], "confirm_strict")

    def test_unknown_action_type_returns_default(self) -> None:
        executor = type("E", (), {"shell_runner": _ShellRunnerStub(pending=_PendingCommand())})()
        self.assertEqual(approval_metadata_for_action(executor, _action("read_file")), _DEFAULT_METADATA)

    def test_shell_runner_error_degrades_to_default(self) -> None:
        executor = type("E", (), {"shell_runner": _ShellRunnerStub(raises=True)})()
        metadata = approval_metadata_for_action(executor, _action("run_safe_command", args={"command": "x"}))
        self.assertEqual(metadata, _DEFAULT_METADATA)

    def test_missing_shell_runner_returns_default(self) -> None:
        executor = type("E", (), {"shell_runner": None})()
        self.assertEqual(
            approval_metadata_for_action(executor, _action("run_safe_command", args={"command": "x"})),
            _DEFAULT_METADATA,
        )


class DenialReasonTests(unittest.TestCase):
    def test_non_autonomous_job(self) -> None:
        self.assertEqual(auto_approval_denial_reason(_job(autonomous=False), _action()), "job no es autonomous")

    def test_apply_patch_never_auto(self) -> None:
        self.assertEqual(
            auto_approval_denial_reason(_job(), _action("apply_patch")), "apply_patch nunca se autoaprueba"
        )

    def test_unsafe_risk_class(self) -> None:
        reason = auto_approval_denial_reason(_job(), _action("run_safe_command"), risk_class="SHELL_UNSAFE")
        self.assertEqual(reason, "riesgo no autoaprobable")

    def test_requires_confirmation_flag(self) -> None:
        action = _action("run_safe_command", requires_confirmation=True)
        self.assertEqual(auto_approval_denial_reason(_job(), action), "accion solicita confirmacion explicita")

    def test_default_policy_reason(self) -> None:
        self.assertEqual(auto_approval_denial_reason(_job(), _action("run_safe_command")), "politica no autoaprobable")


class PauseForActionTests(unittest.TestCase):
    def test_pause_populates_pending_action_and_transitions(self) -> None:
        action = _action("apply_patch")
        job = pause_for_action(_job(), (action,), action, "requiere aprobacion", action_executor=None)
        self.assertEqual(job.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertTrue(job.requires_approval)
        pending = job.artifacts.get("pending_action") or {}
        self.assertEqual(pending.get("action_id"), "act_1")
        self.assertEqual(pending.get("confirmation_policy"), "confirm")
        self.assertEqual(pending.get("no_auto_approval_reason"), "apply_patch nunca se autoaprueba")
        self.assertEqual(len(job.artifacts.get("actions") or []), 1)


class ApprovalGrantLookupTests(unittest.TestCase):
    def _grant(self, *, job_id: str, action_id: str = "act_1", consumed: bool = False) -> dict:
        grant = ApprovalGrant.create(
            job_id=job_id,
            action_id=action_id,
            action_type="apply_patch",
            args={},
            risk_class="FILE_WRITE",
            confirmation_policy="confirm",
        )
        if consumed:
            grant = grant.consumed_copy()
        return grant.to_dict()

    def test_without_grants_artifact_returns_none(self) -> None:
        job = _job()
        self.assertIsNone(approval_grant_for_action(job, _action()))

    def test_malformed_grants_are_ignored(self) -> None:
        job = _job(approval_grants=["no-un-dict", 42])
        self.assertIsNone(approval_grant_for_action(job, _action()))

    def test_consumed_grant_is_skipped(self) -> None:
        job = _job()
        job = job.with_runtime_payload(
            artifacts={**job.artifacts, "approval_grants": [self._grant(job_id=job.job_id, consumed=True)]}
        )
        self.assertIsNone(approval_grant_for_action(job, _action()))

    def test_grant_for_other_action_is_skipped(self) -> None:
        job = _job()
        job = job.with_runtime_payload(
            artifacts={**job.artifacts, "approval_grants": [self._grant(job_id=job.job_id, action_id="otro")]}
        )
        self.assertIsNone(approval_grant_for_action(job, _action()))

    def test_matching_grant_is_returned(self) -> None:
        job = _job()
        job = job.with_runtime_payload(artifacts={**job.artifacts, "approval_grants": [self._grant(job_id=job.job_id)]})
        found = approval_grant_for_action(job, _action())
        self.assertIsNotNone(found)
        self.assertEqual(found["action_id"], "act_1")

    def test_consume_marks_only_matching_grant(self) -> None:
        job = _job()
        grants = [self._grant(job_id=job.job_id), self._grant(job_id=job.job_id, action_id="otro")]
        job = job.with_runtime_payload(artifacts={**job.artifacts, "approval_grants": grants})
        consumed = consume_approval_grant(job, _action())
        stored = consumed.artifacts["approval_grants"]
        by_action = {item["action_id"]: item for item in stored}
        self.assertTrue(by_action["act_1"]["consumed"])
        self.assertFalse(by_action["otro"]["consumed"])

    def test_consume_without_grants_is_noop(self) -> None:
        job = _job()
        self.assertIs(consume_approval_grant(job, _action()), job)


class TransitionTests(unittest.TestCase):
    def test_legacy_complete_from_running_reaches_completed(self) -> None:
        job = _job(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value, reason="test")
        done = legacy_complete(job)
        self.assertEqual(done.status, JobStatus.COMPLETED.value)

    def test_legacy_complete_from_other_status_is_unchanged(self) -> None:
        job = _job(JobStatus.PLANNING.value)
        self.assertEqual(legacy_complete(job).status, JobStatus.PLANNING.value)

    def test_transition_to_same_status_records_checkpoint(self) -> None:
        job = _job(JobStatus.PLANNING.value)
        same = transition_job(job, JobStatus.PLANNING.value, "sin cambio")
        self.assertEqual(same.status, JobStatus.PLANNING.value)
        self.assertEqual(same.execution_trace[-1]["event_type"], "checkpoint")

    def test_invalid_transition_records_blocked_event(self) -> None:
        job = _job(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value, reason="test")
        job = legacy_complete(job)
        result = transition_job(job, JobStatus.RUNNING.value, "no permitido")
        self.assertEqual(result.status, JobStatus.COMPLETED.value)
        self.assertEqual(result.execution_trace[-1]["event_type"], "transition_blocked")


if __name__ == "__main__":
    unittest.main()
