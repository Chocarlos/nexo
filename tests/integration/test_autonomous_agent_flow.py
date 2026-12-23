from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.actions import ActionRegistry, AgentExecutionContext
from nexo.agent_loop import AgentLoop
from nexo.planner import AgentPlanner
from nexo.project_context import ProjectContextManager
from nexo.storage import JsonlStore


class AutonomousAgentFlowIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"autonomous-agent-flow-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "router.py").write_text("def route(value):\n    return value\n", encoding="utf-8")
        self.project_context = ProjectContextManager.from_project_path(self.root, ".chatbot_data")
        self.workflow_store = JsonlStore(self.project_context.profile.workflow_file)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_autonomous_basic_goal_to_plan_actions_observations_trace(self) -> None:
        planner = AgentPlanner()
        goal = planner.build_goal("revisa router", active_mode="programacion")
        plan = planner.create_plan(goal)
        context = AgentExecutionContext(
            project_context=self.project_context,
            workflow_store=self.workflow_store,
        )

        result = AgentLoop(
            planner=planner,
            action_registry=ActionRegistry(),
            max_iterations=3,
        ).run(goal=goal, context=context, plan=plan)

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.action_results)
        rows = self.workflow_store.read_all()
        self.assertTrue(rows)
        latest = rows[-1]
        self.assertIn("agent_goal", latest)
        self.assertIn("agent_plan", latest)
        self.assertIn("agent_observations", latest)
        self.assertEqual(latest["agent_final_status"], "completed")


if __name__ == "__main__":
    unittest.main()
