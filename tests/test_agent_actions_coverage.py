"""Cobertura de las ramas nuevas de ActionExecutor (P0-A/P1-B): diagnose internal-suite,
SKIP/NEEDS_OUTPUT/timeout y rollback de apply fallido. Restaura la cobertura critica de
agent_actions.py tras anadir esas acciones.
"""

from __future__ import annotations

import subprocess
import unittest
from unittest.mock import MagicMock

from nexo.agent_actions import (
    ActionExecutor,
    AgentAction,
    _compatible_patch_changes,
    _files_to_modify,
    _normalize_patch_change_item,
)
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.shell_runner import PendingAction, ShellExecutionResult

PYTEST_FAIL = (
    "================================== FAILURES ===================================\n"
    "________________________________ test_x _______________________________________\n"
    ">       assert add(1, 1) == 3\n"
    "E       assert 2 == 3\n\n"
    "tests/test_x.py:5: AssertionError\n"
    "FAILED tests/test_x.py::test_x - assert 2 == 3\n"
    "============================== 1 failed in 0.01s ===============================\n"
)


class _FakeShell:
    def __init__(self, *, pending, result=None, raise_timeout=False) -> None:
        self.timeout_seconds = 20
        self._pending = pending
        self._result = result
        self._raise = raise_timeout

    def prepare_internal_test_action(self):
        return self._pending

    def prepare_test_command(self, command_text: str):
        return self._pending

    def prepare_command(self, command_text: str):
        return self._pending

    def execute(self, action):
        if self._raise:
            raise subprocess.TimeoutExpired(cmd="pytest", timeout=self.timeout_seconds)
        return self._result


class _FallbackShell:
    timeout_seconds = 20

    def __init__(self, pending) -> None:
        self._pending = pending
        self.prepared_commands: list[str] = []

    def prepare_internal_test_action(self):
        return self._pending

    def prepare_command(self, command_text: str):
        self.prepared_commands.append(command_text)
        return self._pending


def _auto_pending() -> PendingAction:
    return PendingAction(
        description="tests",
        argv=["python", "-m", "pytest", "-q"],
        cwd=".",
        requires_confirmation=False,
        confirmation_policy="auto_approve",
    )


class DiagnoseInternalSuiteTests(unittest.TestCase):
    def test_runs_internal_suite_and_diagnoses_failure(self) -> None:
        result = ShellExecutionResult("python -m pytest -q", PYTEST_FAIL, "", 1)
        executor = ActionExecutor(
            project_context=MagicMock(), shell_runner=_FakeShell(pending=_auto_pending(), result=result)
        )
        res = executor.execute(AgentAction(action_type="diagnose_test_failure", args={}))
        self.assertEqual(res.action.status, "completed")
        self.assertTrue(res.action.result["ran_tests"])
        self.assertEqual(res.action.result["diagnosis_outcome"], "fail")
        self.assertTrue(res.action.result["diagnosis"]["failures"])

    def test_skip_when_no_internal_suite(self) -> None:
        executor = ActionExecutor(project_context=MagicMock(), shell_runner=_FakeShell(pending=None))
        res = executor.execute(AgentAction(action_type="diagnose_test_failure", args={}))
        self.assertEqual(res.action.result["status"], "SKIP")
        self.assertEqual(res.action.result["diagnosis_outcome"], "skipped")

    def test_needs_output_when_command_requires_grant(self) -> None:
        pending = PendingAction(
            description="tests", argv=["pytest"], cwd=".", requires_confirmation=True, confirmation_policy="confirm"
        )
        executor = ActionExecutor(project_context=MagicMock(), shell_runner=_FakeShell(pending=pending))
        res = executor.execute(AgentAction(action_type="diagnose_test_failure", args={}))
        self.assertEqual(res.action.result["status"], "NEEDS_OUTPUT")

    def test_timeout_is_reported_not_swallowed(self) -> None:
        executor = ActionExecutor(
            project_context=MagicMock(), shell_runner=_FakeShell(pending=_auto_pending(), raise_timeout=True)
        )
        res = executor.execute(AgentAction(action_type="diagnose_test_failure", args={}))
        self.assertEqual(res.action.status, "failed")
        self.assertEqual(res.blocked_reason, "tests_timeout")

    def test_no_shell_runner_raises_cleanly(self) -> None:
        executor = ActionExecutor(project_context=MagicMock(), shell_runner=None)
        # execute() captura la excepcion del handler -> accion failed (no crash del runtime).
        res = executor.execute(AgentAction(action_type="diagnose_test_failure", args={}))
        self.assertEqual(res.action.status, "failed")

    def test_diagnose_handles_non_int_returncode(self) -> None:
        executor = ActionExecutor(project_context=MagicMock())
        res = executor.execute(
            AgentAction(action_type="diagnose_test_failure", args={"stdout": PYTEST_FAIL, "returncode": "oops"})
        )
        self.assertEqual(res.action.status, "completed")
        self.assertEqual(res.action.result["returncode"], 1)  # coercion defensiva a 1


class RunTestsTimeoutTests(unittest.TestCase):
    def test_run_tests_timeout_is_failed_unknown_not_pass(self) -> None:
        executor = ActionExecutor(
            project_context=MagicMock(), shell_runner=_FakeShell(pending=_auto_pending(), raise_timeout=True)
        )
        res = executor.execute(AgentAction(action_type="run_tests", args={}), job_id="j")
        self.assertEqual(res.action.status, "failed")
        self.assertEqual(res.action.result["outcome"], "unknown")  # jamas 'pass' por timeout
        self.assertEqual(res.blocked_reason, "tests_timeout")


class RollbackFailedApplyTests(unittest.TestCase):
    def test_no_snapshot_means_no_rollback(self) -> None:
        executor = ActionExecutor(project_context=MagicMock(), patcher=MagicMock())
        self.assertFalse(executor._rollback_failed_apply(None, report="x"))

    def test_successful_restore_records_rollback(self) -> None:
        patcher = MagicMock()
        executor = ActionExecutor(project_context=MagicMock(), patcher=patcher)
        self.assertTrue(executor._rollback_failed_apply(object(), report="verify_patch_failed"))
        patcher.restore.assert_called_once()
        patcher.mark_record_rollback.assert_called_once()
        self.assertEqual(patcher.mark_record_rollback.call_args.kwargs["status"], "rolled_back")

    def test_restore_failure_records_rollback_failed_and_returns_false(self) -> None:
        patcher = MagicMock()
        patcher.restore.side_effect = RuntimeError("disco incierto")
        executor = ActionExecutor(project_context=MagicMock(), patcher=patcher)
        self.assertFalse(executor._rollback_failed_apply(object(), report="verify_patch_failed"))
        self.assertEqual(patcher.mark_record_rollback.call_args.kwargs["status"], "rollback_failed")

    def test_snapshot_without_restore_is_not_rollback(self) -> None:
        executor = ActionExecutor(project_context=MagicMock(), patcher=object())  # type: ignore[arg-type]
        self.assertFalse(executor._rollback_failed_apply(object(), report="verify_patch_failed"))

    def test_restore_without_marker_still_succeeds(self) -> None:
        class _Patcher:
            def restore(self, snapshot):
                self.snapshot = snapshot

        patcher = _Patcher()
        executor = ActionExecutor(project_context=MagicMock(), patcher=patcher)  # type: ignore[arg-type]
        snapshot = object()
        self.assertTrue(executor._rollback_failed_apply(snapshot, report="verify_patch_failed"))
        self.assertIs(patcher.snapshot, snapshot)


class RunTestsPendingResolutionTests(unittest.TestCase):
    def test_explicit_test_command_falls_back_to_prepare_command(self) -> None:
        pending = _auto_pending()
        shell = _FallbackShell(pending)
        executor = ActionExecutor(project_context=MagicMock(), shell_runner=shell)  # type: ignore[arg-type]

        resolved = executor._resolve_test_pending("python -m pytest tests/test_x.py -q")

        self.assertIs(resolved, pending)
        self.assertEqual(shell.prepared_commands, ["python -m pytest tests/test_x.py -q"])


class PatchCompatibilityHelperTests(unittest.TestCase):
    def test_patch_from_action_accepts_pending_patch_dict(self) -> None:
        pending = PendingPatch(changes=(ProposedFileChange(path="sample.py", content="print('ok')\n"),))
        executor = ActionExecutor(project_context=MagicMock(), patcher=MagicMock())

        parsed = executor._patch_from_action(
            AgentAction(action_type="apply_patch", args={"pending_patch": pending.to_dict()})
        )

        self.assertEqual(parsed.paths, ("sample.py",))

    def test_patch_from_action_uses_extracted_response_text(self) -> None:
        pending = PendingPatch(changes=(ProposedFileChange(path="sample.py", content="print('ok')\n"),))
        patcher = MagicMock()
        patcher.extract.return_value = pending
        executor = ActionExecutor(project_context=MagicMock(), patcher=patcher)

        parsed = executor._patch_from_action(AgentAction(action_type="apply_patch", args={"response_text": "```py```"}))

        self.assertIs(parsed, pending)

    def test_compatible_patch_changes_handles_nested_dict_and_alternate_content(self) -> None:
        changes = _compatible_patch_changes(
            {"modifications": {"a.py": {"replacement": "print('a')\n"}}, "files_to_modify": ["fallback.py"]}
        )

        self.assertEqual(changes[0]["path"], "a.py")
        self.assertEqual(changes[0]["content"], "print('a')\n")

    def test_compatible_patch_changes_handles_list_and_file_fallback(self) -> None:
        changes = _compatible_patch_changes(
            {"modifications": [{"new_content": "print('a')\n"}], "files": ["fallback.py"]}
        )

        self.assertEqual(changes[0]["path"], "fallback.py")
        self.assertEqual(changes[0]["content"], "print('a')\n")

    def test_compatible_patch_changes_rejects_invalid_container(self) -> None:
        with self.assertRaises(ValueError):
            _compatible_patch_changes({"modifications": "nope"})

    def test_normalize_patch_change_item_supports_file_alias_and_delete_without_content(self) -> None:
        normalized = _normalize_patch_change_item({"file": "old.py", "operation": "delete"})

        self.assertEqual(normalized["path"], "old.py")

    def test_files_to_modify_handles_scalar_list_and_empty_values(self) -> None:
        self.assertEqual(_files_to_modify("a.py"), ["a.py"])
        self.assertEqual(_files_to_modify(["a.py", "", "b.py"]), ["a.py", "b.py"])
        self.assertEqual(_files_to_modify(None), [])


if __name__ == "__main__":
    unittest.main()
