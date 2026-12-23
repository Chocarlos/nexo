from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.agent_runtime import AgentRuntime
from nexo.event_bus import AgentEvent, EventBus
from nexo.jobs import JobStatus
from nexo.operational_memory import OperationalMemory
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner


class AutonomousJobFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"autonomous-flow-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text("print('flow')\n", encoding="utf-8")
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.event_bus = EventBus.for_data_dir(self.project_context.profile.data_dir)
        self.operational_memory = OperationalMemory.for_data_dir(self.project_context.profile.data_dir)
        self.runtime = AgentRuntime.for_project(
            project_root=self.project_context.profile.root_path,
            data_dir=self.project_context.profile.data_dir,
            event_bus=self.event_bus,
            operational_memory=self.operational_memory,
            action_executor=ActionExecutor(
                project_context=self.project_context,
                shell_runner=SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=5),
            ),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_create_persist_resume_and_execute_simple_job(self) -> None:
        read_action = AgentAction(action_type="read_file", args={"path": "app.py"})
        close_action = AgentAction(action_type="close_job", args={"final_result": "done"})
        job = self.runtime.create_job(
            kind="inspection",
            objective="Read app file",
            input_query="read app",
            artifacts={"actions": [read_action.to_dict(), close_action.to_dict()]},
            affected_paths=("app.py",),
        )

        reloaded = AgentRuntime.for_project(
            project_root=self.project_context.profile.root_path,
            data_dir=self.project_context.profile.data_dir,
            event_bus=EventBus.for_data_dir(self.project_context.profile.data_dir),
            operational_memory=OperationalMemory.for_data_dir(self.project_context.profile.data_dir),
            action_executor=ActionExecutor(project_context=self.project_context),
        )
        self.assertEqual(reloaded.get_job(job.job_id).objective, "Read app file")

        first = self.runtime.run_next()
        executed = self.runtime.run_next()

        self.assertIsNotNone(first)
        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.COMPLETED.value)
        self.assertEqual(executed.final_result, "done")
        self.assertIn("app.py", executed.artifacts["actions"][0]["result"]["path"])

    def test_job_pauses_for_approval_and_approval_event_resumes(self) -> None:
        action = AgentAction(action_type="request_approval", args={"reason": "review required"})
        job = self.runtime.create_job(
            kind="patch",
            objective="Need approval",
            input_query="patch",
            artifacts={"actions": [action.to_dict()]},
        )

        paused = self.runtime.run_next()
        self.assertIsNotNone(paused)
        self.assertEqual(paused.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual([item.job_id for item in self.runtime.pending_approvals()], [job.job_id])

        self.event_bus.emit(AgentEvent(event_type="approval_received", source="test", job_id=job.job_id))

        approved = self.runtime.get_job(job.job_id)
        self.assertEqual(approved.status, JobStatus.RUNNING.value)
        self.assertIsNotNone(approved.approved_at)

    def test_patch_failure_links_job_event_and_operational_memory(self) -> None:
        job = self.runtime.create_job(
            kind="patch", objective="Patch app", input_query="patch", affected_paths=("app.py",)
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.runtime.job_store.save(job)

        failed = self.runtime.record_patch_result(
            job.job_id,
            passed=False,
            applied_paths=("app.py",),
            task_state={"status": "rolled_back"},
            message="FAIL: test_app",
        )

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertIn("patch_failed", [event["event_type"] for event in failed.execution_trace])
        self.assertIn("app.py", self.operational_memory.render_failures())
        self.assertEqual(self.event_bus.replay("patch_failed")[-1].job_id, job.job_id)


if __name__ == "__main__":
    unittest.main()
