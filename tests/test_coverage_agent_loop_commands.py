from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nexo.actions import AgentExecutionContext
from nexo.agent_action_commands import (
    _central_pending,
    _command_permission,
    approval_grant_allows,
    execute_run_read_only_command,
    execute_run_safe_command,
    execute_run_tests,
    resolve_test_pending,
)
from nexo.agent_action_patching import (
    assess_patch_permission,
    execute_apply_patch,
    execute_classify_patch_risk,
    execute_preview_patch,
    execute_propose_patch,
    execute_repair_patch,
    execute_rollback_patch,
    execute_verify_patch,
    has_workspace_write_access,
    rollback_failed_apply,
)
from nexo.agent_actions import AgentAction as RuntimeAction
from nexo.agent_loop import AgentLoop, _safe_trace_text
from nexo.contracts import ActionResult, AgentAction, AgentGoal, AgentRuntimeState
from nexo.patcher import PatchApplyResult, PatchOperation, PendingPatch, ProposedFileChange
from nexo.permission_policy import PermissionDecision, PermissionDisposition
from nexo.risk_policy import RiskClass, RiskDecision
from nexo.shell_runner import PendingAction, ShellExecutionResult

GOAL = AgentGoal("hazlo", "hazlo", "general")
CONTEXT = AgentExecutionContext(project_context=MagicMock())


class _Planner:
    def __init__(self, initial=(), revised=()) -> None:
        self.initial = tuple(initial)
        self.revised = tuple(revised)

    def create_plan(self, goal):
        return self.initial

    def revise_plan(self, goal, state, *, failed_result=None):
        return self.revised


class _Registry:
    def __init__(self, *results: ActionResult) -> None:
        self.results = list(results)

    def execute(self, action, context):
        return self.results.pop(0)


def _result(status: str, *, error: str = "", artifacts=None) -> ActionResult:
    return ActionResult("work", status, "output", artifacts or {}, error)


def test_loop_creates_plan_and_blocks_when_replanner_has_no_actions() -> None:
    loop = AgentLoop(planner=_Planner(initial=()), action_registry=_Registry(), max_iterations=2)

    result = loop.run(goal=GOAL, context=CONTEXT)

    assert result.status == "blocked"
    assert result.final_state.blocked_reason == "sin_acciones_para_continuar"


def test_loop_pauses_before_confirmable_action() -> None:
    action = AgentAction("write", requires_confirmation=True)

    result = AgentLoop(max_iterations=2).run(goal=GOAL, context=CONTEXT, plan=(action,))

    assert result.status == "awaiting_confirmation"
    assert result.final_state.pending_actions == (action,)


@pytest.mark.parametrize(
    ("observed", "reason", "expected"),
    [
        (_result("blocked", error="requires_confirmation"), "accion_requiere_confirmacion", "awaiting_confirmation"),
        (_result("blocked", error="policy"), "policy", "blocked"),
        (_result("failed", error="boom"), "boom", "blocked"),
    ],
)
def test_loop_maps_action_failures_to_terminal_state(observed, reason, expected) -> None:
    result = AgentLoop(planner=_Planner(), action_registry=_Registry(observed), max_iterations=2).run(
        goal=GOAL, context=CONTEXT, plan=(AgentAction("work"),)
    )

    assert result.status == expected
    assert result.final_state.blocked_reason == reason


def test_loop_replans_after_failure_then_hits_iteration_limit() -> None:
    repair = AgentAction("repair")
    loop = AgentLoop(
        planner=_Planner(revised=(repair,)),
        action_registry=_Registry(_result("failed"), _result("skipped")),
        max_iterations=2,
    )

    result = loop.run(goal=GOAL, context=CONTEXT, plan=(AgentAction("work"),))

    assert result.status == "blocked"
    assert result.final_state.blocked_reason == "max_iterations_reached"
    assert repair in result.final_state.current_plan


def test_loop_replans_empty_state_and_completes_general_goal() -> None:
    evaluate = AgentAction("evaluate_progress")
    result = AgentLoop(
        planner=_Planner(revised=(evaluate,)),
        action_registry=_Registry(ActionResult("evaluate_progress", "success", "done")),
        max_iterations=2,
    ).run(goal=GOAL, context=CONTEXT, state=AgentRuntimeState(goal=GOAL, status="acting"))
    assert result.status == "completed"
    assert result.final_state.confidence >= 0.75


def test_loop_resumes_empty_successful_state_and_trace_store_is_optional() -> None:
    state = AgentRuntimeState(
        goal=GOAL,
        completed_actions=(AgentAction("stop"),),
        confidence=0.2,
        status="acting",
    )
    context = AgentExecutionContext(project_context=MagicMock(), workflow_store=object())

    result = AgentLoop(max_iterations=1).run(goal=GOAL, context=context, state=state)

    assert result.status == "completed"
    assert result.final_state.confidence == 0.8


def test_loop_helpers_cover_goal_kinds_patch_scan_and_redaction() -> None:
    patch = PendingPatch((ProposedFileChange("x.py", "x = 1\n"),))
    patch_result = _result("success", artifacts={"pending_patch": patch.to_dict()})
    loop = AgentLoop()
    assert loop._patch_from_results([_result("failed"), patch_result]) == patch
    assert loop._patch_from_results([]) is None
    assert loop._next_confidence(0.1, _result("skipped")) == pytest.approx(0.07)
    assert loop._next_confidence(0.1, _result("failed")) == 0.0
    assert loop._next_confidence(0.95, _result("success")) == 1.0
    state = AgentRuntimeState(
        completed_actions=(AgentAction("x"),),
        observations=(ActionResult("analyze_risks", "success", ""), ActionResult("suggest_tests", "success", "")),
    )
    assert loop._success_criteria_met(AgentGoal("r", "r", "review"), state, None)
    assert not loop._success_criteria_met(AgentGoal("g", "g", "generate_module"), state, patch)
    debug_state = AgentRuntimeState(
        observations=(ActionResult("validate_patch", "success", ""),),
    )
    assert loop._success_criteria_met(AgentGoal("f", "f", "fix_request"), debug_state, patch)
    assert "[REDACTED" in _safe_trace_text("api_key=secret", 100)


def _pending(*, confirm: bool = False) -> PendingAction:
    return PendingAction(
        description="cmd",
        argv=["python", "-V"],
        cwd=".",
        requires_confirmation=confirm,
        confirmation_policy="confirm" if confirm else "auto_approve",
    )


def _executor(**kwargs):
    base = {"shell_runner": MagicMock(), "max_output_chars": 4, "permission_scope_resolver": None}
    base.update(kwargs)
    executor = MagicMock(**base)
    executor.shell_runner = base["shell_runner"]
    executor.max_output_chars = base["max_output_chars"]
    executor.permission_scope_resolver = base["permission_scope_resolver"]
    return executor


def test_command_permission_and_central_pending_without_scope() -> None:
    executor = SimpleNamespace(permission_scope_resolver=None)
    pending = _pending()
    assert _command_permission(executor, "run_tests") is None
    assert _central_pending(pending, None) is pending
    decision = PermissionDecision(PermissionDisposition.APPROVE)
    centralized = _central_pending(pending, decision)
    assert centralized.requires_confirmation
    assert centralized.confirmation_policy == "confirm"


def test_safe_command_validates_dependencies_and_approval() -> None:
    action = RuntimeAction(action_type="run_safe_command", args={"command": "python -V"})
    with pytest.raises(ValueError, match="Shell runner"):
        execute_run_safe_command(SimpleNamespace(shell_runner=None), action)

    executor = _executor()
    executor.shell_runner.prepare_command.return_value = _pending(confirm=True)
    executor._approval_grant_allows.return_value = (False, "missing")
    result = execute_run_safe_command(executor, action, job_id="job")
    assert result.action.status == "awaiting_approval"
    assert result.action.result["reason"] == "missing"


def test_safe_command_executes_and_truncates_streams() -> None:
    action = RuntimeAction(action_type="run_safe_command", args={"command": "python -V"})
    executor = _executor()
    executor.shell_runner.prepare_command.return_value = _pending()
    executor._approval_grant_allows.return_value = (True, "")
    executor.shell_runner.execute.return_value = ShellExecutionResult("python -V", "123456", "abcdef", 0)

    result = execute_run_safe_command(executor, action)

    assert result.action.status == "completed"
    assert result.action.result["stdout"] == "1234"
    assert result.action.result["stderr"] == "abcd"


@pytest.mark.parametrize(("ok", "status"), [(True, "completed"), (False, "failed")])
def test_automatic_mode_routes_commands_through_service(ok: bool, status: str) -> None:
    service = MagicMock()
    service.run_command.return_value = SimpleNamespace(
        ok=ok,
        command="python -V",
        output="long-output",
        returncode=0 if ok else 1,
        status="completed" if ok else "failed",
        requires_approval=False,
        artifacts={},
    )
    executor = _executor(run_command_service=service)
    executor.run_command_service = service
    # Informe #25 3.2: el bypass automatico exige un runner que confirme que el
    # repo no es untrusted sin aislamiento real.
    executor.shell_runner.untrusted_without_real_isolation.return_value = False
    executor.permission_scope_resolver = SimpleNamespace(
        conversation_scope=SimpleNamespace(permission_mode="automatic")
    )
    result = execute_run_read_only_command(
        executor, RuntimeAction(action_type="run_read_only_command", args={"command": "python -V"})
    )
    assert result.action.status == status
    assert result.action.result["stdout"] == "long"


def test_approval_wrapper_rejects_absent_grant() -> None:
    allowed, reason = approval_grant_allows(
        None,
        job_id="j",
        action=RuntimeAction(action_type="run_tests"),
        risk_class="SHELL_SAFE",
        confirmation_policy="confirm",
    )
    assert not allowed
    assert reason == "approval_grant_missing"


def test_test_pending_fallback_and_skip() -> None:
    shell = SimpleNamespace(prepare_internal_test_action=lambda: None, prepare_command=lambda command: _pending())
    executor = SimpleNamespace(shell_runner=shell)
    assert resolve_test_pending(executor, "") is None
    assert resolve_test_pending(executor, "pytest") is not None

    runtime = _executor()
    runtime._resolve_test_pending.return_value = None
    result = execute_run_tests(runtime, RuntimeAction(action_type="run_tests"))
    assert result.action.result["outcome"] == "skipped"
    with pytest.raises(ValueError, match="Shell runner"):
        resolve_test_pending(SimpleNamespace(shell_runner=None), "")
    prepared = MagicMock()
    prepared.prepare_test_command.return_value = _pending()
    assert resolve_test_pending(SimpleNamespace(shell_runner=prepared), "pytest") is not None


def test_run_tests_waits_for_central_approval() -> None:
    executor = _executor()
    executor._resolve_test_pending.return_value = _pending(confirm=True)
    executor._approval_grant_allows.return_value = (False, "missing")
    result = execute_run_tests(executor, RuntimeAction(action_type="run_tests"))
    assert result.requires_approval
    assert result.action.result["reason"] == "missing"


def test_run_tests_timeout_and_failure_result() -> None:
    action = RuntimeAction(action_type="run_tests")
    executor = _executor()
    executor._resolve_test_pending.return_value = _pending()
    executor._approval_grant_allows.return_value = (True, "")
    executor.shell_runner.execute.side_effect = subprocess.TimeoutExpired("pytest", 2)
    assert execute_run_tests(executor, action).blocked_reason == "tests_timeout"

    executor.shell_runner.execute.side_effect = None
    executor.shell_runner.execute.return_value = ShellExecutionResult("pytest", "out", "err", 2)
    result = execute_run_tests(executor, action)
    assert result.action.result["outcome"] == "fail"
    assert "FAIL" in result.message


@pytest.mark.parametrize(("ok", "outcome"), [(True, "pass"), (False, "fail")])
def test_automatic_mode_routes_tests_through_service(ok: bool, outcome: str) -> None:
    service = MagicMock()
    service.run_command.return_value = SimpleNamespace(
        ok=ok,
        command="pytest",
        output="output",
        returncode=0 if ok else 1,
        status="completed" if ok else "timed_out",
    )
    executor = _executor(run_command_service=service)
    executor.run_command_service = service
    executor.shell_runner.timeout_seconds = 9
    executor.shell_runner.untrusted_without_real_isolation.return_value = False
    executor._resolve_test_pending.return_value = _pending()
    executor.permission_scope_resolver = SimpleNamespace(
        conversation_scope=SimpleNamespace(permission_mode="automatic")
    )
    result = execute_run_tests(executor, RuntimeAction(action_type="run_tests"))
    assert result.action.result["outcome"] == outcome
    assert result.action.result["timed_out"] is (not ok)


def _patch(operation=PatchOperation.REPLACE, *, new_path="") -> PendingPatch:
    return PendingPatch((ProposedFileChange("x.py", "x", operation=operation, new_path=new_path),))


def _decision(policy="confirm") -> RiskDecision:
    return RiskDecision(RiskClass.FILE_WRITE, policy, "token", ())


def test_patch_permission_selects_delete_and_rename_overwrite(tmp_path: Path) -> None:
    scope = SimpleNamespace(permission_mode="auto")
    patcher = MagicMock()
    patcher.project_context.profile.root_path = tmp_path
    patcher.assess.return_value = _decision()
    patcher._canonicalize_patch.side_effect = lambda pending: pending
    resolver = SimpleNamespace(conversation_scope=scope)
    assert assess_patch_permission(patcher, _patch(PatchOperation.DELETE), resolver)[1] is not None
    (tmp_path / "dest.py").write_text("x", encoding="utf-8")
    assert assess_patch_permission(patcher, _patch(PatchOperation.RENAME, new_path="dest.py"), resolver)[1] is not None
    assert assess_patch_permission(patcher, _patch(), resolver)[1] is not None


def test_propose_patch_rejects_missing_patcher_and_returns_approval() -> None:
    action = RuntimeAction(action_type="propose_patch")
    with pytest.raises(ValueError, match="Patcher"):
        execute_propose_patch(SimpleNamespace(patcher=None), action)
    executor = _executor(patcher=MagicMock())
    executor._patch_from_action.return_value = _patch()
    executor.patcher.assess.return_value = _decision()
    result = execute_propose_patch(executor, action)
    assert result.requires_approval
    assert result.pending_patch.confirmation_token == "token"

    executor.permission_scope_resolver = SimpleNamespace(
        conversation_scope=SimpleNamespace(permission_mode="automatic")
    )
    automatic = execute_propose_patch(executor, action)
    assert automatic.action.status == "completed"
    assert not automatic.requires_approval


def test_apply_patch_policy_denied_and_missing_grant() -> None:
    action = RuntimeAction(action_type="apply_patch")
    executor = _executor(patcher=MagicMock())
    executor._patch_from_action.return_value = _patch()
    executor.patcher.assess.return_value = _decision("deny")
    denied = execute_apply_patch(executor, action)
    assert denied.blocked_reason == "policy_denied"

    executor.patcher.assess.return_value = _decision("confirm")
    executor._approval_grant_allows.return_value = (False, "missing")
    awaiting = execute_apply_patch(executor, action)
    assert awaiting.action.status == "awaiting_approval"


def test_apply_patch_lock_fence_and_success() -> None:
    action = RuntimeAction(action_type="apply_patch")
    executor = _executor(patcher=MagicMock(), verifier=None)
    executor._patch_from_action.return_value = _patch()
    executor.patcher.assess.return_value = _decision("confirm")
    executor._approval_grant_allows.return_value = (True, "")
    executor._has_workspace_write_access.return_value = False
    blocked = execute_apply_patch(executor, action, job_id="j", workspace_lock_required=True)
    assert blocked.blocked_reason == "workspace_lock_fence_required"

    executor.patcher.pre_hashes_for.return_value = {"x.py": "hash"}
    executor.patcher.apply.return_value = PatchApplyResult(("x.py",), (), ("x.py",))
    executor.patcher.record_apply.return_value = SimpleNamespace(patch_id="p1")
    completed = execute_apply_patch(executor, action, job_id="j")
    assert completed.action.status == "completed"
    assert completed.action.result["patch_id"] == "p1"


def test_apply_patch_verification_failure_rolls_back() -> None:
    action = RuntimeAction(action_type="apply_patch")
    verifier = MagicMock()
    verifier.verify.return_value = SimpleNamespace(passed=False)
    executor = _executor(patcher=MagicMock(), verifier=verifier)
    executor._patch_from_action.return_value = _patch()
    executor.patcher.assess.return_value = _decision("auto_approve")
    executor._approval_grant_allows.return_value = (True, "")
    executor.patcher.pre_hashes_for.return_value = {}
    executor.patcher.snapshot.return_value = "snapshot"
    executor.patcher.apply.return_value = PatchApplyResult(("x.py",), (), ("x.py",))
    executor.patcher.record_apply.return_value = SimpleNamespace(patch_id="p2")
    executor._rollback_failed_apply.return_value = True
    result = execute_apply_patch(executor, action)
    assert result.action.status == "failed"
    assert result.action.result["rolled_back"] is True
    executor.patcher.mark_record_validation.assert_called_once_with("FAIL")


def test_apply_patch_survives_snapshot_failure_and_permission_override() -> None:
    action = RuntimeAction(action_type="apply_patch")
    verifier = MagicMock()
    verifier.verify.return_value = SimpleNamespace(passed=True)
    executor = _executor(patcher=MagicMock(), verifier=verifier)
    executor.permission_scope_resolver = SimpleNamespace(conversation_scope=SimpleNamespace(permission_mode="ask"))
    executor._patch_from_action.return_value = _patch()
    executor.patcher.assess.return_value = _decision("auto_approve")
    executor._approval_grant_allows.return_value = (True, "")
    executor.patcher.pre_hashes_for.return_value = {}
    executor.patcher.snapshot.side_effect = OSError("snapshot")
    executor.patcher.apply.return_value = PatchApplyResult(("x.py",), (), ("x.py",))
    executor.patcher.record_apply.return_value = None
    result = execute_apply_patch(executor, action)
    assert result.action.status == "completed"
    assert result.action.result["verification_passed"] is True


def test_rollback_and_workspace_helpers() -> None:
    assert not rollback_failed_apply(SimpleNamespace(patcher=object()), None, report="x")
    patcher = MagicMock()
    patcher.restore.side_effect = RuntimeError("disk")
    assert not rollback_failed_apply(SimpleNamespace(patcher=patcher), object(), report="x")
    assert patcher.mark_record_rollback.call_args.kwargs["status"] == "rollback_failed"
    patcher.restore.side_effect = None
    assert rollback_failed_apply(SimpleNamespace(patcher=patcher), object(), report="x")
    assert patcher.mark_record_rollback.call_args.kwargs["status"] == "rolled_back"
    assert not has_workspace_write_access(
        SimpleNamespace(workspace_locks=None), job_id="", pending_patch=_patch(), workspace_lock_result=None
    )
    locks = MagicMock()
    locks.validate_write_access.return_value = True
    assert has_workspace_write_access(
        SimpleNamespace(workspace_locks=locks), job_id="j", pending_patch=_patch(), workspace_lock_result="f"
    )


def test_verify_preview_classify_and_rollback_error() -> None:
    action = RuntimeAction(action_type="verify_patch", args={"applied_paths": ["x.py"]})
    report = SimpleNamespace(
        passed=False,
        structural=SimpleNamespace(status="PASS"),
        semantic=SimpleNamespace(status="FAIL"),
    )
    executor = _executor(verifier=MagicMock(), patcher=MagicMock())
    executor.verifier.verify.return_value = report
    assert execute_verify_patch(executor, action).blocked_reason == "verify_patch_failed"

    executor._patch_from_action.return_value = _patch()
    executor.patcher.preview.return_value = "diff"
    assert (
        execute_preview_patch(executor, RuntimeAction(action_type="preview_patch")).action.result["preview"] == "diff"
    )
    executor.patcher.assess.return_value = _decision("confirm_strict")
    classified = execute_classify_patch_risk(executor, RuntimeAction(action_type="classify_patch_risk"))
    assert classified.action.result["confirmation_token"] == "token"
    with pytest.raises(ValueError, match="snapshot previo"):
        execute_rollback_patch(executor, RuntimeAction(action_type="rollback_patch"))
    repaired = execute_repair_patch(executor, RuntimeAction(action_type="repair_patch"))
    assert repaired.pending_patch is not None


@pytest.mark.parametrize(
    ("function", "dependency", "action_type"),
    [
        (execute_verify_patch, "Verifier", "verify_patch"),
        (execute_preview_patch, "Patcher", "preview_patch"),
        (execute_classify_patch_risk, "Patcher", "classify_patch_risk"),
    ],
)
def test_patch_helpers_validate_dependencies(function, dependency, action_type) -> None:
    executor = SimpleNamespace(patcher=None, verifier=None)
    with pytest.raises(ValueError, match=dependency):
        function(executor, RuntimeAction(action_type=action_type))
