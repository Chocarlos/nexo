from __future__ import annotations

import unittest

from nexo.contracts import PendingPlan, PipelineSubtask, TaskRuntimeState
from nexo.jobs import AgentJob, JobStatus, can_transition
from nexo.patcher import PendingPatch, ProposedFileChange


class AgentJobTests(unittest.TestCase):
    def test_agent_job_serializes_roundtrip(self) -> None:
        job = AgentJob.create(
            kind="debug_fix",
            objective="Fix storage bug",
            input_query="fix bug",
            priority=2,
            autonomous=True,
        )

        restored = AgentJob.from_dict(job.to_dict())

        self.assertEqual(restored.job_id, job.job_id)
        self.assertEqual(restored.kind, "debug_fix")
        self.assertEqual(restored.status, JobStatus.QUEUED.value)
        self.assertEqual(restored.priority, 2)
        self.assertTrue(restored.autonomous)

    def test_agent_job_valid_transitions(self) -> None:
        self.assertTrue(can_transition("queued", "planning"))
        self.assertTrue(can_transition("planning", "awaiting_approval"))
        self.assertTrue(can_transition("awaiting_approval", "running"))
        self.assertTrue(can_transition("running", "awaiting_approval"))
        self.assertTrue(can_transition("running", "validating"))
        self.assertTrue(can_transition("validating", "repairing"))
        self.assertTrue(can_transition("repairing", "validating"))
        self.assertTrue(can_transition("validating", "completed"))

    def test_agent_job_rejects_invalid_transition(self) -> None:
        job = AgentJob.create(kind="general", objective="Answer", input_query="hello")
        completed = (
            job.transition_to("planning")
            .transition_to("running")
            .transition_to("validating")
            .transition_to("completed")
        )

        with self.assertRaises(ValueError):
            completed.transition_to("running")

    def test_agent_job_can_hold_pending_plan_patch_and_task_state(self) -> None:
        plan = PendingPlan(
            original_input="genera modulo",
            effective_query="genera modulo",
            summary="Crear modulo cache",
            kind="generate_module",
            output_paths=("chatbot/cache.py",),
        )
        patch = PendingPatch(
            changes=(ProposedFileChange(path="chatbot/cache.py", content="# cache\n", language="python"),)
        )
        task_state = TaskRuntimeState(
            status="awaiting_patch_confirmation",
            current_step="review",
            loop_iteration=1,
            subtasks=(PipelineSubtask(key="inspect", objective="Inspeccionar contexto", status="completed"),),
        )
        job = AgentJob.create(kind="generate_module", objective="Crear cache", input_query="genera modulo")
        job = job.with_runtime_payload(
            plan=plan.to_dict(),
            pending_patch=patch.to_dict(),
            task_state=task_state.to_dict(),
        )

        restored = AgentJob.from_dict(job.to_dict())

        self.assertEqual(restored.plan["summary"], "Crear modulo cache")
        self.assertEqual(restored.pending_patch["changes"][0]["path"], "chatbot/cache.py")
        self.assertEqual(restored.task_state["current_step"], "review")


if __name__ == "__main__":
    unittest.main()
