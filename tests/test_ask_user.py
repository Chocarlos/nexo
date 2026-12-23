from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.ask_user import (
    AskOption,
    AskUserRequest,
    pending_request,
    store_decision,
    store_pending,
)
from nexo.jobs import JobStatus
from nexo.project_context import ProjectContextManager


class AskUserRequestTests(unittest.TestCase):
    def _request(self) -> AskUserRequest:
        return AskUserRequest(
            question="¿Actualizar también los tests?",
            options=(
                AskOption("yes", "Sí, actualizar tests"),
                AskOption("no", "No, solo código"),
                AskOption("plan", "Muéstrame el plan"),
            ),
            default="plan",
            blocking=True,
            recommended_option="yes",
            reason="Mantener la suite alineada con el fix.",
        )

    def test_requires_non_empty_question(self) -> None:
        with self.assertRaises(ValueError):
            AskUserRequest(question="   ")

    def test_default_must_be_a_valid_option(self) -> None:
        with self.assertRaises(ValueError):
            AskUserRequest(
                question="q",
                options=(AskOption("a", "A"),),
                default="z",
            )

    def test_resolve_valid_choice(self) -> None:
        decision = self._request().resolve("yes")
        self.assertEqual(decision.chosen, "yes")
        self.assertFalse(decision.was_default)

    def test_resolve_falls_back_to_default(self) -> None:
        decision = self._request().resolve("")
        self.assertEqual(decision.chosen, "plan")
        self.assertTrue(decision.was_default)

    def test_resolve_rejects_invalid_choice(self) -> None:
        with self.assertRaises(ValueError):
            self._request().resolve("maybe")

    def test_question_is_redacted_in_dict(self) -> None:
        req = AskUserRequest(question="usa api_key=sk-abcdefgh12345678 ?")
        self.assertNotIn("sk-abcdefgh12345678", str(req.to_dict()))

    def test_artifact_roundtrip(self) -> None:
        req = self._request()
        artifacts = store_pending({}, req)
        restored = pending_request(artifacts)
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(restored.question, req.question)
        decision = restored.resolve("no")
        artifacts = store_decision(artifacts, decision)
        self.assertIsNone(pending_request(artifacts))
        self.assertEqual(len(artifacts["ask_user_history"]), 1)


class AskUserActionTests(unittest.TestCase):
    def test_executor_returns_awaiting_with_structured_request(self) -> None:
        project_context = ProjectContextManager(__import__("pathlib").Path("."), ".chatbot_data")
        executor = ActionExecutor(project_context=project_context)
        action = AgentAction(
            action_type="ask_user",
            args={
                "question": "¿Aplico el cambio a los tests?",
                "options": [{"id": "yes", "label": "Sí"}, {"id": "no", "label": "No"}],
                "default": "no",
                "blocking": True,
                "recommended_option": "yes",
            },
        )
        result = executor.execute(action)
        self.assertTrue(result.requires_approval)
        self.assertEqual(result.action.status, "awaiting_approval")
        payload = (result.action.result or {}).get("ask_user")
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["default"], "no")


class AskUserRuntimeRoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"ask-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")
        self.runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_answer_user_decision_resumes_mission(self) -> None:
        job = self.runtime.create_job(kind="patch", objective="ask test", input_query="ask")
        request = AskUserRequest(
            question="¿Aplico a tests?",
            options=(AskOption("yes", "Sí"), AskOption("no", "No")),
            default="no",
        )
        artifacts = store_pending(dict(job.artifacts), request)
        paused = job.with_runtime_payload(artifacts=artifacts)
        paused = paused.transition_to(JobStatus.PLANNING.value, reason="t")
        paused = paused.transition_to(JobStatus.AWAITING_USER_DECISION.value, reason="ask")
        self.store.save(paused)

        answered = self.runtime.answer_user_decision(job.job_id, "yes")
        self.assertEqual(answered.status, JobStatus.RUNNING.value)
        history = answered.artifacts.get("ask_user_history")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["chosen"], "yes")
        self.assertIsNone(pending_request(answered.artifacts))

    def test_answer_rejects_when_not_awaiting(self) -> None:
        job = self.runtime.create_job(kind="patch", objective="x", input_query="x")
        with self.assertRaises(ValueError):
            self.runtime.answer_user_decision(job.job_id, "yes")


if __name__ == "__main__":
    unittest.main()
