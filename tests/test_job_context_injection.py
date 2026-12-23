"""Tests: el context_preview adjunto a la mision llega al prompt del job (GAP-003 3b)."""

from __future__ import annotations

import unittest

from nexo.job_decider import JobStepDecider
from nexo.job_memory import JobWorkingMemory
from nexo.job_planner import JobPlanner
from nexo.jobs import AgentJob, attached_context_block


class FakeModelCaller:
    def __init__(self, response: str) -> None:
        self.responses = [response]
        self.messages: list[list[dict[str, str]]] = []
        self.aliases: list[str] = []

    def call_model(self, messages, alias, **kwargs):
        self.messages.append(messages)
        self.aliases.append(alias)
        response = self.responses.pop(0) if self.responses else "no-json"
        return type("Result", (), {"response": response})()


def _job(preview: str | None = None) -> AgentJob:
    artifacts = {"context_preview": preview} if preview is not None else {}
    return AgentJob.create(kind="debug", objective="arregla X", input_query="arregla X", artifacts=artifacts)


class TestAttachedContextBlock(unittest.TestCase):
    def test_empty_when_no_preview(self) -> None:
        self.assertEqual(attached_context_block(_job(), max_chars=4000), "")
        self.assertEqual(attached_context_block(_job(""), max_chars=4000), "")

    def test_block_when_preview(self) -> None:
        block = attached_context_block(_job("MI_CONTEXTO"), max_chars=4000)
        self.assertIn("MI_CONTEXTO", block)
        self.assertIn("Contexto adjunto", block)

    def test_clip(self) -> None:
        block = attached_context_block(_job("x" * 5000), max_chars=100)
        self.assertIn("[contexto truncado]", block)
        self.assertLess(len(block), 400)


class TestDeciderInjection(unittest.TestCase):
    def test_preview_in_decider_prompt(self) -> None:
        decider = JobStepDecider(model_caller=FakeModelCaller('{"status":"COMPLETE","completion_summary":"ok"}'))
        decider.decide_next(_job("ADJUNTO_DECIDER"), JobWorkingMemory(job_id="job_1"))
        user = decider.model_caller.messages[0][1]["content"]
        self.assertIn("ADJUNTO_DECIDER", user)
        self.assertLess(user.index("ADJUNTO_DECIDER"), user.index("Formato CONTINUE:"))

    def test_no_preview_no_block(self) -> None:
        decider = JobStepDecider(model_caller=FakeModelCaller('{"status":"COMPLETE","completion_summary":"ok"}'))
        decider.decide_next(_job(), JobWorkingMemory(job_id="job_2"))
        user = decider.model_caller.messages[0][1]["content"]
        self.assertNotIn("Contexto adjunto", user)


class TestPlannerInjection(unittest.TestCase):
    def test_preview_in_planner_prompt(self) -> None:
        planner = JobPlanner(
            model_caller=FakeModelCaller('{"rationale":"x","confidence":0.5,"actions":[]}'), inventory=None
        )
        msgs = planner._messages(_job("ADJUNTO_PLANNER"), working_memory=None, max_actions=5)
        user = msgs[1]["content"]
        self.assertIn("ADJUNTO_PLANNER", user)
        self.assertLess(user.index("ADJUNTO_PLANNER"), user.index("Formato:"))

    def test_no_preview_planner_unchanged(self) -> None:
        planner = JobPlanner(
            model_caller=FakeModelCaller('{"rationale":"x","confidence":0.5,"actions":[]}'), inventory=None
        )
        user = planner._messages(_job(), working_memory=None, max_actions=5)[1]["content"]
        self.assertNotIn("Contexto adjunto", user)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
