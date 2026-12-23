from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.contracts import ActionResult, AgentAction, AgentGoal, AgentRuntimeState
from nexo.project_context import ProjectContextManager
from nexo.session import SessionManager


class SessionManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"session-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.project_context = ProjectContextManager.from_project_path(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_session_loads_old_state_without_agent_fields(self) -> None:
        self.project_context.profile.state_file.write_text(
            '{"mode":"programacion","messages":[]}',
            encoding="utf-8",
        )

        artifacts = SessionManager.create_for_project(
            self.project_context,
            default_mode="programacion",
            max_messages=10,
            summary_max_chars=1000,
        )

        self.assertIsNone(artifacts.session.last_agent_goal)
        self.assertIsNone(artifacts.session.last_agent_state)
        self.assertEqual(artifacts.session.last_agent_plan, ())
        self.assertEqual(artifacts.session.last_action_results, ())

    def test_session_persists_agentic_state_roundtrip(self) -> None:
        artifacts = SessionManager.create_for_project(
            self.project_context,
            default_mode="programacion",
            max_messages=10,
            summary_max_chars=1000,
        )
        session = artifacts.session
        goal = AgentGoal("revisa", "revisa", "review")
        action = AgentAction(name="search_code", args={"query": "router"})
        result = ActionResult("search_code", "success", "ok", {})
        session.last_agent_goal = goal
        session.last_agent_state = AgentRuntimeState(
            goal=goal,
            current_plan=(action,),
            completed_actions=(action,),
            observations=(result,),
            status="completed",
            confidence=0.8,
        )
        session.last_agent_plan = (action,)
        session.last_action_results = (result,)
        session.save()

        reloaded = SessionManager.create_for_project(
            self.project_context,
            default_mode="programacion",
            max_messages=10,
            summary_max_chars=1000,
        ).session

        self.assertEqual(reloaded.last_agent_goal, goal)
        self.assertEqual(reloaded.last_agent_state.status, "completed")
        self.assertEqual(reloaded.last_agent_plan, (action,))
        self.assertEqual(reloaded.last_action_results, (result,))

    def test_session_resets_corrupt_agentic_state_without_breaking_load(self) -> None:
        self.project_context.profile.state_file.write_text(
            (
                '{"mode":"programacion","messages":[],'
                '"last_agent_goal":{"raw_user_input":"x","normalized_goal":"x","kind":"general"},'
                '"last_agent_state":{"status":"future_status"},'
                '"last_agent_plan":[{"name":""}],'
                '"last_action_results":[{"action_name":"x","status":"future","output":""}]}'
            ),
            encoding="utf-8",
        )

        artifacts = SessionManager.create_for_project(
            self.project_context,
            default_mode="programacion",
            max_messages=10,
            summary_max_chars=1000,
        )

        self.assertIsNotNone(artifacts.session.last_agent_goal)
        self.assertIsNone(artifacts.session.last_agent_state)
        self.assertEqual(artifacts.session.last_agent_plan, ())
        self.assertEqual(artifacts.session.last_action_results, ())


if __name__ == "__main__":
    unittest.main()
