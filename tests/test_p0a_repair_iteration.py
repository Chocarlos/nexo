"""Regresiones P0-A: diagnose_test_failure, rollback en apply fallido, budget.

Cubre los huecos reales del loop autonomo patch->test->diagnose->repair:
- apply_patch que rompe la verificacion ahora REVIERTE el disco (no deja estado
  "parcheado" falso);
- accion diagnose_test_failure lee salida REAL y produce diagnostico estructurado;
- el runtime adjunta el diagnostico al job y el reporte lo muestra;
- el presupuesto (max_retries) se respeta: una reparacion imposible bloquea/falla
  sin confabular exito.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction
from nexo.jobs import AgentJob
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.reporting import _test_diagnosis_lines
from nexo.risk_policy import RiskClass, RiskDecision
from nexo.runtime.execution import JobExecutor
from nexo.test_diagnosis import diagnose_test_output

PYTEST_FAIL = """================================== FAILURES ===================================
________________________________ test_add _____________________________________

>       assert add(2, 2) == 5
E       assert 4 == 5

tests/test_calc.py:8: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_calc.py::test_add - assert 4 == 5
============================== 1 failed in 0.02s ===============================
"""


def _tmp_workspace() -> Path:
    root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"p0a-{uuid4().hex}"
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(parents=True, exist_ok=True)
    (root / "sample.py").write_text("print('ok')\n", encoding="utf-8")
    return root


def _apply_action(content: str) -> AgentAction:
    return AgentAction(
        action_type="apply_patch",
        args={"approved": True, "changes": [{"path": "sample.py", "content": content}]},
    )


def _failing_verifier() -> MagicMock:
    verifier = MagicMock()
    verification = MagicMock()
    verification.passed = False
    verifier.verify.return_value = verification
    return verifier


def _passing_verifier() -> MagicMock:
    verifier = MagicMock()
    verification = MagicMock()
    verification.passed = True
    verifier.verify.return_value = verification
    return verifier


class ApplyPatchRollbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _tmp_workspace()
        self.ctx = ProjectContextManager(self.root, ".chatbot_data")
        self.patcher = RepoPatcher(self.ctx)
        # Aprobacion determinista para aislar la logica de rollback (no el gate).
        self.patcher.assess = lambda pending: RiskDecision(RiskClass.FILE_WRITE, "auto_approve")  # type: ignore[assignment]

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_failed_verification_rolls_back_disk(self) -> None:
        executor = ActionExecutor(project_context=self.ctx, patcher=self.patcher, verifier=_failing_verifier())
        result = executor.execute(_apply_action("print('broken')\n"))

        self.assertEqual(result.action.status, "failed")
        self.assertEqual(result.blocked_reason, "verify_patch_failed")
        self.assertTrue(result.action.result["rolled_back"])
        # El estado "parcheado" falso queda revertido en disco.
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "print('ok')\n")

    def test_passing_verification_keeps_change(self) -> None:
        executor = ActionExecutor(project_context=self.ctx, patcher=self.patcher, verifier=_passing_verifier())
        result = executor.execute(_apply_action("print('fixed')\n"))

        self.assertEqual(result.action.status, "completed")
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "print('fixed')\n")


class DiagnoseActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _tmp_workspace()
        self.ctx = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_diagnose_from_captured_output_is_dispatchable(self) -> None:
        executor = ActionExecutor(project_context=self.ctx)
        action = AgentAction(
            action_type="diagnose_test_failure",
            args={"stdout": PYTEST_FAIL, "returncode": 1, "command": "pytest"},
        )
        result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")
        payload = result.action.result
        self.assertEqual(payload["diagnosis_outcome"], "fail")
        self.assertFalse(payload["ran_tests"])
        failures = payload["diagnosis"]["failures"]
        self.assertTrue(failures)
        self.assertEqual(failures[0]["error_type"], "AssertionError")
        self.assertEqual(failures[0]["probable_file"], "tests/test_calc.py")

    def test_diagnose_does_not_authorize_success_claim(self) -> None:
        # El diagnostico NO usa la clave reservada 'outcome' (esa es de run_tests),
        # asi que jamas puede autorizar por si mismo un claim de tests en verde.
        executor = ActionExecutor(project_context=self.ctx)
        action = AgentAction(
            action_type="diagnose_test_failure",
            args={"stdout": PYTEST_FAIL, "returncode": 1},
        )
        result = executor.execute(action)
        self.assertNotIn("outcome", result.action.result)


class AttachDiagnosisTests(unittest.TestCase):
    def _run_tests_result(self, *, outcome: str) -> ActionExecutionResult:
        action = AgentAction(action_type="run_tests").with_status(
            "completed",
            result={
                "command": "pytest",
                "outcome": outcome,
                "returncode": 1 if outcome == "fail" else 0,
                "stdout": PYTEST_FAIL if outcome == "fail" else "1 passed",
                "stderr": "",
            },
        )
        return ActionExecutionResult(action, "tests")

    def test_failing_run_tests_attaches_structured_diagnosis(self) -> None:
        executor = JobExecutor()
        job = AgentJob.create(kind="debug", objective="fix", input_query="fix", autonomous=True)
        updated = executor._attach_test_diagnosis(job, self._run_tests_result(outcome="fail"))

        diag = updated.artifacts.get("last_test_diagnosis")
        self.assertIsInstance(diag, dict)
        self.assertEqual(diag["outcome"], "fail")
        self.assertTrue(diag["failures"])
        # Emite evento auditable en el execution_trace del job.
        self.assertTrue(any("test_failure_diagnosed" in str(ev) for ev in updated.execution_trace))

    def test_passing_run_tests_attaches_nothing(self) -> None:
        executor = JobExecutor()
        job = AgentJob.create(kind="debug", objective="fix", input_query="fix", autonomous=True)
        updated = executor._attach_test_diagnosis(job, self._run_tests_result(outcome="pass"))
        self.assertNotIn("last_test_diagnosis", updated.artifacts)


class BudgetAndReportTests(unittest.TestCase):
    def test_impossible_repair_exhausts_budget_without_false_success(self) -> None:
        # retry_count ya en el maximo: una nueva falla de apply NO se recupera
        # (devuelve None) -> el runtime cae a block/fail, nunca a exito.
        executor = JobExecutor(step_decider=MagicMock())
        from dataclasses import replace

        job = AgentJob.create(kind="debug", objective="x", input_query="x", autonomous=True, max_retries=1)
        job = replace(job, retry_count=1)
        failed_action = AgentAction(action_type="apply_patch").with_status("failed", result={"error": "boom"})
        result = ActionExecutionResult(failed_action, "fallo", blocked_reason="verify_patch_failed")

        recovered = executor._recover_after_action_failure(job, result, MagicMock(), ())
        self.assertIsNone(recovered)

    def test_report_renders_diagnosis_section(self) -> None:
        report = diagnose_test_output(stdout=PYTEST_FAIL, stderr="", command="pytest", returncode=1)
        lines = _test_diagnosis_lines({"last_test_diagnosis": report.to_dict()})
        text = "\n".join(lines)
        self.assertIn("AssertionError", text)
        self.assertIn("tests/test_calc.py", text)

    def test_report_handles_missing_diagnosis(self) -> None:
        lines = _test_diagnosis_lines({})
        self.assertEqual(len(lines), 1)
        self.assertIn("Sin diagnostico", lines[0])


if __name__ == "__main__":
    unittest.main()
