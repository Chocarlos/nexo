from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.agent_actions import AgentAction
from nexo.agent_runtime import AgentRuntime, JobStore
from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.approvals import ApprovalGate, can_auto_approve_action


class CoreCompatibilityCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"core-helper-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_session_backed_properties_roundtrip_through_core(self) -> None:
        self.engine.mode = "revision"
        self.engine.active_context = "ctx"
        self.engine.turn_count = 7
        self.engine.last_reflection_turn = 3
        self.engine.last_dream_turn = 2
        self.engine.deep_analysis_enabled = True
        self.engine.pending_action = None
        self.engine.pending_patch = None
        self.engine.pending_plan = None
        self.engine.learning_context = "learned"
        self.engine.learning_profile = self.engine.learning_profile
        self.engine.last_model_alias_used = "local_fast"
        self.engine.model_notice = "notice"
        self.engine.last_task_state = None
        self.engine.patch_retry_count = 4
        self.engine.show_reasoning = True
        self.engine.reasoning_effort_override = "high"

        self.assertEqual(self.engine.session.mode, "revision")
        self.assertEqual(self.engine.session.active_context, "ctx")
        self.assertEqual(self.engine.session.turn_count, 7)
        self.assertEqual(self.engine.session.last_reflection_turn, 3)
        self.assertEqual(self.engine.session.last_dream_turn, 2)
        self.assertTrue(self.engine.session.deep_analysis_enabled)
        self.assertEqual(self.engine.session.learning_context, "learned")
        self.assertEqual(self.engine.session.last_model_alias_used, "local_fast")
        self.assertEqual(self.engine.session.model_notice, "notice")
        self.assertEqual(self.engine.session.patch_retry_count, 4)
        self.assertTrue(self.engine.session.show_reasoning)
        self.assertEqual(self.engine.session.reasoning_effort_override, "high")

    def test_create_classmethod_uses_default_settings_workspace(self) -> None:
        fake_settings = MagicMock()
        fake_settings.workspace_path = Path("C:/tmp/demo")
        fake_engine = object()
        with patch("nexo.engine_creation.Settings", return_value=fake_settings) as mocked_settings:
            with patch.object(ChatbotEngine, "_create_for_project", return_value=fake_engine) as mocked_create:
                created = ChatbotEngine.create()

        self.assertIs(created, fake_engine)
        mocked_settings.assert_called_once_with()
        mocked_create.assert_called_once_with(fake_settings, fake_settings.workspace_path)

    def test_open_project_adopts_settings_and_collaborators_for_new_project(self) -> None:
        other = self.root.parent / f"{self.root.name}-other"
        other.mkdir(parents=True)
        (other / ".git").mkdir()
        (other / "app.py").write_text("print('other')\n", encoding="utf-8")

        result = self.engine._open_project(other)

        self.assertIn("Proyecto abierto", result)
        self.assertEqual(self.engine.settings.workspace_path, other.resolve())
        self.assertEqual(self.engine.project_context.profile.root_path, other.resolve())
        self.assertIs(self.engine.pipeline.project_context, self.engine.project_context)
        self.assertIs(self.engine.tool_registry.project_context, self.engine.project_context)
        self.assertEqual(self.engine.agent_runtime.project_root, other.resolve())
        self.assertIs(self.engine.response_cycle.pipeline, self.engine.pipeline)
        self.assertIs(self.engine.exchange_recorder.session, self.engine.session)


class RuntimeHelperCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"runtime-helper-{uuid4().hex}"
        self.jobs_dir = self.root / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.jobs_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_configure_reasoning_without_model_leaves_executor_untouched(self) -> None:
        runtime = AgentRuntime(job_store=self.store)
        planner = runtime.executor.planner
        decider = runtime.executor.step_decider
        evaluator = runtime.executor.objective_evaluator

        runtime.configure_reasoning(model_caller=None)

        self.assertIs(runtime.executor.planner, planner)
        self.assertIs(runtime.executor.step_decider, decider)
        self.assertIs(runtime.executor.objective_evaluator, evaluator)

    def test_approval_gate_and_auto_approve_helpers_cover_pending_paths(self) -> None:
        gate = ApprovalGate()
        blocked = AgentJob.create(
            kind="patch",
            objective="approve",
            input_query="approve",
            requires_approval=True,
            artifacts={
                "pending_action": {"action_id": "a1", "requires_confirmation": True},
                "actions": [
                    {"action_id": "a1", "args": {}, "requires_confirmation": True, "status": "awaiting_approval"}
                ],
            },
        )
        blocked = blocked.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.BLOCKED.value, reason="awaiting"
        )
        self.assertTrue(gate.requires_approval(blocked))

        approved = gate.approve(blocked)
        self.assertEqual(approved.status, JobStatus.RUNNING.value)
        self.assertFalse(approved.requires_approval)
        self.assertNotIn("approved", approved.artifacts["actions"][0]["args"])
        self.assertEqual(approved.artifacts["approval_grants"][0]["action_id"], "a1")
        self.assertFalse(approved.artifacts["actions"][0]["requires_confirmation"])

        patch_job = AgentJob.create(kind="patch", objective="patch", input_query="patch").with_runtime_payload(
            pending_patch={"confirmation_policy": "confirm_strict"}
        )
        self.assertTrue(gate.requires_approval(patch_job))

        action = AgentAction(action_type="capture_observation", args={"source": "note"})
        auto_job = AgentJob.create(
            kind="task",
            objective="observe",
            input_query="observe",
            autonomous=True,
            artifacts={"autonomy_profile": "safe_auto"},
        )
        self.assertTrue(can_auto_approve_action(auto_job, action))
        self.assertFalse(can_auto_approve_action(patch_job, action))

    def test_job_store_handles_non_dict_payloads_and_event_history(self) -> None:
        (self.jobs_dir / "bad.json").write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Job corrupto"):
            self.store.get("bad")

        job = self.store.create(AgentJob.create(kind="task", objective="events", input_query="events"))
        updated = self.store.append_event(job.job_id, "phase_changed", reason="updated", metadata={"step": 1})
        self.assertEqual(updated.execution_trace[-1]["event_type"], "phase_changed")
        self.assertEqual(len(self.store.recent_events(limit=1)), 1)

        with self.assertRaisesRegex(ValueError, "job_id invalido"):
            self.store._path_for("!!!")


if __name__ == "__main__":
    unittest.main()
