from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.execution_isolation import ExecutionIsolation
from nexo.job_memory import JobWorkingMemory
from nexo.mission_verification import MissionVerifier
from nexo.objective_evaluator import ObjectiveEvaluator
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import OperationalClaimGuard, ToolEvidenceLedger


class P0OutcomeSemanticsEndToEndTests(unittest.TestCase):
    """Regresión P0-2: un test fallido NUNCA debe leerse como éxito operativo a
    lo largo de toda la cadena: acción -> ejecución -> memoria -> persistencia ->
    ledger -> claim guard -> mission verifier / objective evaluator.

    Ejecuta un perfil de test REAL (`python -m pytest`) sobre un test que falla
    (returncode != 0) y verifica cada eslabón.
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="p0-e2e-"))
        (self.tmp / "tests").mkdir(parents=True, exist_ok=True)
        # Test deterministicamente fallido -> pytest devuelve returncode 1.
        (self.tmp / "test_fail.py").write_text("def test_falla():\n    assert False\n", encoding="utf-8")
        self.data = self.tmp / ".data"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_failed_run_tests_never_reads_as_success_across_chain(self) -> None:
        ctx = MagicMock()
        runner = SafeShellRunner(self.tmp, timeout_seconds=180, isolation=ExecutionIsolation())
        ledger = ToolEvidenceLedger.for_data_dir(self.data)
        executor = ActionExecutor(project_context=ctx, shell_runner=runner, tool_evidence_ledger=ledger)
        action = AgentAction(action_type="run_tests", args={"command": "python -m pytest -q test_fail.py"})

        result = executor.execute(action, job_id="job_e2e")

        # 1) Ejecución TERMINÓ, pero la validación FALLÓ (outcome=fail).
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["execution_status"], "completed")
        self.assertEqual(result.action.result["outcome"], "fail")
        self.assertNotEqual(result.action.result["returncode"], 0)

        # 2) La memoria registra FAIL (no PASS) y lo conserva al persistir.
        memory = JobWorkingMemory(job_id="job_e2e").add_action_result(action, result)
        observation = memory.observations[-1]
        self.assertEqual(observation.action_type, "run_tests")
        self.assertEqual(observation.status, "FAIL")
        reloaded = JobWorkingMemory.from_dict(memory.to_dict())
        self.assertEqual(reloaded.observations[-1].status, "FAIL")

        # 3) El ledger no marca ok ni autoriza el claim de éxito.
        run_records = [r for r in ledger.recent(limit=10, job_id="job_e2e") if r.tool_name == "run_tests"]
        self.assertTrue(run_records, "debe existir evidencia de run_tests")
        record = run_records[-1]
        self.assertFalse(record.ok)
        self.assertEqual(record.outcome, "fail")
        self.assertFalse(record.authorizes_operational_claim)
        self.assertFalse(ledger.has_authorized_evidence(["run_tests"], job_id="job_e2e"))
        # Pero SÍ hay evidencia de que los tests corrieron (para "ejecuté tests").
        self.assertTrue(ledger.has_test_execution_evidence(job_id="job_e2e"))

        # 4) Claim guard: "los tests pasaron" se bloquea; "ejecuté tests" se permite.
        guard = OperationalClaimGuard()
        passed_claim = guard.validate("Los tests pasaron.", ledger, job_id="job_e2e")
        self.assertFalse(passed_claim.allowed)
        self.assertTrue(any("tests" in item for item in passed_claim.missing_claims))
        executed_claim = guard.validate("Ejecute los tests del proyecto.", ledger, job_id="job_e2e")
        self.assertTrue(executed_claim.allowed)

        # 5) Mission verifier / objective evaluator no ven éxito.
        self.assertFalse(MissionVerifier._tests_passed(reloaded))
        self.assertTrue(ObjectiveEvaluator._test_failure(reloaded.observations))
        self.assertEqual(ObjectiveEvaluator._passed_tests(reloaded.observations), ())

    def test_passing_run_tests_authorizes_success_claim(self) -> None:
        # Control positivo: cuando los tests PASAN, la cadena sí autoriza el éxito.
        (self.tmp / "test_fail.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        ctx = MagicMock()
        runner = SafeShellRunner(self.tmp, timeout_seconds=180, isolation=ExecutionIsolation())
        ledger = ToolEvidenceLedger.for_data_dir(self.data)
        executor = ActionExecutor(project_context=ctx, shell_runner=runner, tool_evidence_ledger=ledger)
        action = AgentAction(action_type="run_tests", args={"command": "python -m pytest -q test_fail.py"})

        result = executor.execute(action, job_id="job_ok")

        self.assertEqual(result.action.result["outcome"], "pass")
        self.assertEqual(result.action.result["returncode"], 0)
        memory = JobWorkingMemory(job_id="job_ok").add_action_result(action, result)
        self.assertEqual(memory.observations[-1].status, "PASS")
        self.assertTrue(ledger.has_authorized_evidence(["run_tests"], job_id="job_ok"))
        guard = OperationalClaimGuard()
        self.assertTrue(guard.validate("Los tests pasaron.", ledger, job_id="job_ok").allowed)
        self.assertTrue(MissionVerifier._tests_passed(memory))


if __name__ == "__main__":
    unittest.main()
