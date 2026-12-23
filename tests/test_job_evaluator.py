from __future__ import annotations

import unittest

from nexo.agent_actions import AgentAction
from nexo.job_evaluator import JobObjectiveEvaluator
from nexo.job_memory import JobWorkingMemory
from nexo.jobs import AgentJob


class FakeModelCaller:
    def __init__(self, response: str | list[str]) -> None:
        self.responses = list(response if isinstance(response, list) else [response])
        self.messages: list[list[dict[str, str]]] = []
        self.aliases: list[str] = []

    def call_model(self, messages, alias, **kwargs):
        self.messages.append(messages)
        self.aliases.append(alias)
        response = self.responses.pop(0) if self.responses else "no-json"
        return type("Result", (), {"response": response})()


class JobObjectiveEvaluatorTests(unittest.TestCase):
    def test_objective_evaluator_marks_complete_when_tests_pass(self) -> None:
        action = AgentAction(action_type="run_tests")
        completed = action.with_status("completed", result={"returncode": 0, "stdout": "OK"})
        memory = JobWorkingMemory(job_id="job_1").add_action_result(completed)

        result = JobObjectiveEvaluator().evaluate(
            AgentJob.create(kind="debug", objective="test", input_query="test"),
            memory,
        )

        self.assertEqual(result.status, "COMPLETE")

    def test_failed_tests_prevent_completion(self) -> None:
        action = AgentAction(action_type="run_tests")
        completed = action.with_status("completed", result={"returncode": 1, "stdout": "FAIL"})
        memory = JobWorkingMemory(job_id="job_1").add_action_result(completed)

        result = JobObjectiveEvaluator().evaluate(
            AgentJob.create(kind="debug", objective="test", input_query="test"),
            memory,
        )

        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("tests_failed", result.missing_items)

    def test_objective_evaluator_recommends_more_actions_when_incomplete(self) -> None:
        evaluator = JobObjectiveEvaluator(
            model_caller=FakeModelCaller(
                '{"status":"INCOMPLETE","confidence":0.62,"summary":"faltan tests","missing_items":["tests"],'
                '"recommended_actions":[{"action_type":"run_tests","args":{"target":"tests"}}]}'
            )
        )

        result = evaluator.evaluate(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"),
            JobWorkingMemory(job_id="job_1"),
        )

        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.recommended_actions[0].action_type, "run_tests")
        self.assertIn("Working memory", evaluator.model_caller.messages[0][1]["content"])

    def test_evaluator_retries_invalid_json_then_completes(self) -> None:
        # Evidencia objetiva real (run_tests verde) para que el COMPLETE del LLM se
        # acepte (NEXO-AUDIT-014); el foco del test es el retry de JSON invalido.
        action = AgentAction(action_type="run_tests").with_status("completed", result={"returncode": 0, "stdout": "OK"})
        memory = JobWorkingMemory(job_id="job_1").add_action_result(action)
        evaluator = JobObjectiveEvaluator(
            model_caller=FakeModelCaller(
                [
                    "texto libre",
                    '{"status":"COMPLETE","confidence":0.7,"summary":"hecho","missing_items":[],"recommended_actions":[]}',
                ]
            )
        )

        result = evaluator.evaluate(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"),
            memory,
        )

        self.assertEqual(result.status, "COMPLETE")
        self.assertEqual(result.attempts, 2)
        self.assertGreater(result.estimated_tokens, 0)

    def test_llm_complete_without_evidence_is_downgraded(self) -> None:
        # NEXO-AUDIT-014: el evaluador LLM no cierra (COMPLETE) sin evidencia objetiva;
        # una afirmacion del modelo sin respaldo se degrada a INCOMPLETE.
        evaluator = JobObjectiveEvaluator(
            model_caller=FakeModelCaller(
                '{"status":"COMPLETE","confidence":0.9,"summary":"listo","missing_items":[],"recommended_actions":[]}'
            )
        )

        result = evaluator.evaluate(
            AgentJob.create(kind="debug", objective="implementa feature", input_query="feature"),
            JobWorkingMemory(job_id="job_1"),  # sin observaciones -> sin evidencia
        )

        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("objective_evidence", result.missing_items)

    def test_evaluator_uses_job_model_route_hint(self) -> None:
        caller = FakeModelCaller(
            '{"status":"INCOMPLETE","confidence":0.5,"summary":"falta evidencia","missing_items":["tests"],"recommended_actions":[]}'
        )
        evaluator = JobObjectiveEvaluator(model_caller=caller)
        job = AgentJob.create(
            kind="debug",
            objective="fix",
            input_query="fix",
            artifacts={"model_route_hint": "local_default"},
        )

        evaluator.evaluate(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(caller.aliases[0], "local_default")


if __name__ == "__main__":
    unittest.main()
