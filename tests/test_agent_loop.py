from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.actions import ActionRegistry, AgentExecutionContext
from nexo.agent_loop import AgentLoop
from nexo.contracts import AgentAction, AgentGoal
from nexo.project_context import ProjectContextManager
from nexo.storage import JsonlStore


class AgentLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"agent-loop-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.project_context = ProjectContextManager.from_project_path(self.root, ".chatbot_data")
        self.workflow_store = JsonlStore(self.project_context.profile.workflow_file)
        self.context = AgentExecutionContext(
            project_context=self.project_context,
            workflow_store=self.workflow_store,
        )
        self.goal = AgentGoal(
            raw_user_input="lee app",
            normalized_goal="lee app",
            kind="general",
            success_criteria=("leer evidencia",),
            constraints=("local-first",),
            risk_level="low",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_agent_loop_executes_read_observe_and_stop(self) -> None:
        loop = AgentLoop(action_registry=ActionRegistry(), max_iterations=3)
        plan = (
            AgentAction(name="read_file", args={"path": "app.py"}),
            AgentAction(name="evaluate_progress"),
        )

        result = loop.run(goal=self.goal, context=self.context, plan=plan)

        self.assertEqual(result.status, "completed")
        self.assertIn("VALUE", result.gathered_context)
        self.assertEqual(result.action_results[0].action_name, "read_file")

    def test_agent_loop_replans_when_action_fails_for_context(self) -> None:
        loop = AgentLoop(action_registry=ActionRegistry(), max_iterations=3)

        result = loop.run(
            goal=self.goal,
            context=self.context,
            plan=(AgentAction(name="read_file", args={"path": "missing.py"}),),
        )

        names = [action.name for action in result.final_state.current_plan]
        self.assertIn("search_code", names)
        self.assertIn(result.status, {"completed", "blocked"})

    def test_agent_loop_generates_pending_patch_without_applying(self) -> None:
        goal = AgentGoal("genera archivo", "genera archivo", "generate_module")
        loop = AgentLoop(action_registry=ActionRegistry(), max_iterations=3)
        plan = (
            AgentAction(name="generate_file", args={"path": "new_module.py", "content": "VALUE = 2\n"}),
            AgentAction(name="validate_generated_code"),
        )

        result = loop.run(goal=goal, context=self.context, plan=plan)

        self.assertEqual(result.status, "completed")
        self.assertIsNotNone(result.pending_patch)
        self.assertFalse((self.root / "new_module.py").exists())

    def test_agent_loop_writes_agentic_workflow_trace(self) -> None:
        loop = AgentLoop(action_registry=ActionRegistry(), max_iterations=2)

        loop.run(
            goal=self.goal,
            context=self.context,
            plan=(AgentAction(name="read_file", args={"path": "app.py"}), AgentAction(name="evaluate_progress")),
        )

        rows = self.workflow_store.read_all()
        self.assertTrue(rows)
        self.assertIn("agent_goal", rows[-1])
        self.assertIn("agent_plan", rows[-1])
        self.assertEqual(rows[-1]["agent_final_status"], "completed")

    def test_general_goal_does_not_complete_on_skipped_observation(self) -> None:
        loop = AgentLoop(action_registry=ActionRegistry(), max_iterations=1)

        result = loop.run(
            goal=self.goal,
            context=self.context,
            plan=(AgentAction(name="search_code", args={"query": "missing inventory"}),),
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.final_state.status, "blocked")

    def test_agentic_trace_redacts_secret_values_and_high_entropy_tokens(self) -> None:
        secret_token = "abcDEF1234567890abcDEF1234567890abcDEF12"
        (self.root / "secret.py").write_text(
            f"api_key = 'sk-test-secret-value'\nTOKEN = '{secret_token}'\n",
            encoding="utf-8",
        )
        loop = AgentLoop(action_registry=ActionRegistry(), max_iterations=2)

        loop.run(
            goal=self.goal,
            context=self.context,
            plan=(AgentAction(name="read_file", args={"path": "secret.py"}), AgentAction(name="evaluate_progress")),
        )

        rendered = str(self.workflow_store.read_all()[-1])
        self.assertNotIn("sk-test-secret-value", rendered)
        self.assertNotIn(secret_token, rendered)
        self.assertIn("[REDACTED", rendered)


if __name__ == "__main__":
    unittest.main()
