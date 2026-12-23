from __future__ import annotations

import unittest

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.job_memory import JobWorkingMemory
from nexo.jobs import AgentJob, JobStatus
from nexo.objective_evaluator import ObjectiveEvaluator


class ObjectiveEvaluatorTests(unittest.TestCase):
    def test_completed_with_structured_evidence(self) -> None:
        # NEXO-AUDIT-014: COMPLETE en completion_evaluation cierra SOLO si hay evidencia
        # objetiva real (aqui un run_tests verde corrobora), no solo el texto del LLM.
        action = AgentAction(action_type="run_tests").with_status("completed", result={"returncode": 0, "stdout": "OK"})
        result = ActionExecutionResult(action=action, message="Tests ejecutados.")
        memory = JobWorkingMemory(job_id="job_evid").add_action_result(action, result)
        job = AgentJob.create(
            kind="mission",
            objective="deja tests pasando",
            input_query="tests",
            artifacts={
                "completion_evaluation": {
                    "status": "COMPLETE",
                    "confidence": 0.91,
                    "summary": "tests ok",
                    "evidence": ["run_tests OK"],
                }
            },
        )

        evaluation = ObjectiveEvaluator().evaluate_job(job, memory)

        self.assertEqual(evaluation.status, "completed")
        self.assertGreaterEqual(evaluation.confidence, 0.9)
        self.assertIn("run_tests OK", evaluation.evidence)

    def test_complete_without_objective_evidence_is_partial(self) -> None:
        # NEXO-AUDIT-014: una afirmacion COMPLETE sin ninguna observacion/evidencia
        # objetiva NO cierra; queda partially_completed pidiendo evidencia verificable.
        job = AgentJob.create(
            kind="mission",
            objective="implementa feature",
            input_query="feature",
            artifacts={
                "completion_evaluation": {
                    "status": "COMPLETE",
                    "confidence": 0.99,
                    "summary": "todo listo",
                    "evidence": ["lo hice"],
                }
            },
        )

        evaluation = ObjectiveEvaluator().evaluate_job(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(evaluation.status, "partially_completed")
        self.assertTrue(evaluation.should_continue)

    def test_broad_objective_not_closed_by_generic_green_tests(self) -> None:
        # NEXO-AUDIT-015: tests genericos verdes no cierran un objetivo amplio sin foco
        # en tests ni patch aplicado.
        action = AgentAction(action_type="run_tests").with_status("completed", result={"returncode": 0, "stdout": "OK"})
        result = ActionExecutionResult(action=action, message="Tests ejecutados.")
        memory = JobWorkingMemory(job_id="job_broad").add_action_result(action, result)
        job = AgentJob.create(kind="mission", objective="audita el runtime completo", input_query="audita")

        evaluation = ObjectiveEvaluator().evaluate_job(job, memory)

        self.assertEqual(evaluation.status, "partially_completed")
        self.assertTrue(evaluation.should_continue)

    def test_read_only_observation_is_not_objective_evidence(self) -> None:
        # Regresion (verificacion adversarial P1): una observacion de SOLO LECTURA
        # (read_file) no es evidencia objetiva; un COMPLETE del LLM respaldado solo por
        # lectura de contexto NO cierra un objetivo de implementacion.
        action = ActionExecutionResult(
            action=AgentAction(action_type="read_file").with_status("completed", result={"content": "x"}),
            message="leido",
        )
        memory = JobWorkingMemory(job_id="job_ro").add_action_result(action.action, action)
        job = AgentJob.create(
            kind="mission",
            objective="implementa el parser JSON",
            input_query="impl",
            artifacts={
                "completion_evaluation": {
                    "status": "COMPLETE",
                    "confidence": 0.95,
                    "summary": "hecho",
                    "evidence": ["lo hice"],
                }
            },
        )

        evaluation = ObjectiveEvaluator().evaluate_job(job, memory)

        self.assertEqual(evaluation.status, "partially_completed")

    def test_final_report_closes_report_objective_after_real_context(self) -> None:
        read = ActionExecutionResult(
            action=AgentAction(action_type="read_file").with_status("completed", result={"content": "README"}),
            message="leido",
        )
        report = ActionExecutionResult(
            action=AgentAction(action_type="final_report").with_status("completed", result={"report": "resumen"}),
            message="reporte",
        )
        memory = JobWorkingMemory(job_id="job_report")
        memory = memory.add_action_result(read.action, read)
        memory = memory.add_action_result(report.action, report)
        job = AgentJob.create(
            kind="debug",
            objective="Inspecciona README.md y cierra con un reporte breve.",
            input_query="README",
        )

        evaluation = ObjectiveEvaluator().evaluate_job(job, memory)

        self.assertEqual(evaluation.status, "completed")
        self.assertIn("final_report ejecutado", evaluation.evidence)

    def test_awaiting_approval_blocks_completion(self) -> None:
        job = AgentJob.create(kind="mission", objective="modifica .env", input_query="env", requires_approval=True)
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)

        evaluation = ObjectiveEvaluator().evaluate_job(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(evaluation.status, "awaiting_approval")
        self.assertTrue(evaluation.should_request_approval)

    def test_failed_by_new_test_failure(self) -> None:
        action = AgentAction(action_type="run_tests").with_status(
            "completed",
            result={"returncode": 1, "stdout": "FAIL"},
        )
        result = ActionExecutionResult(action=action, message="Tests ejecutados.")
        memory = JobWorkingMemory(job_id="job_test").add_action_result(action, result)
        job = AgentJob.create(kind="mission", objective="valida", input_query="test")

        evaluation = ObjectiveEvaluator().evaluate_job(job, memory)

        self.assertEqual(evaluation.status, "failed")
        self.assertTrue(evaluation.should_repair)

    def test_partially_completed_by_budget_without_closure_evidence(self) -> None:
        job = AgentJob.create(kind="mission", objective="analiza repo", input_query="analiza")
        memory = JobWorkingMemory(job_id=job.job_id)

        evaluation = ObjectiveEvaluator().evaluate_job(job, memory)

        self.assertEqual(evaluation.status, "partially_completed")
        self.assertIn("evidencia estructurada suficiente", evaluation.missing_requirements)

    def test_no_completed_with_patch_pending(self) -> None:
        job = AgentJob.create(kind="mission", objective="aplica patch", input_query="patch")
        job = job.with_runtime_payload(pending_patch={"changes": []})

        evaluation = ObjectiveEvaluator().evaluate_job(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(evaluation.status, "partially_completed")
        self.assertIn("patch aplicado y validado", evaluation.missing_requirements)

    def test_no_completed_with_rollback_final(self) -> None:
        job = AgentJob.create(
            kind="mission",
            objective="repara",
            input_query="repair",
            artifacts={"last_repair": {"status": "FAIL"}},
        )

        evaluation = ObjectiveEvaluator().evaluate_job(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(evaluation.status, "failed")
        self.assertIn("repair exitoso", evaluation.missing_requirements)

    def test_no_completed_without_validation(self) -> None:
        job = AgentJob.create(
            kind="mission", objective="haz cambios", input_query="haz cambios", affected_paths=("app.py",)
        )

        evaluation = ObjectiveEvaluator().evaluate_job(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(evaluation.status, "partially_completed")
        self.assertTrue(evaluation.should_continue)


if __name__ == "__main__":
    unittest.main()
