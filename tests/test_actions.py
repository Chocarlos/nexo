from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from nexo.actions import ActionRegistry, AgentExecutionContext
from nexo.contracts import AgentAction
from nexo.project_context import ProjectContextManager


class ActionRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"actions-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "app.py").write_text("VALUE = 'safe'\n", encoding="utf-8")
        self.project_context = ProjectContextManager.from_project_path(self.root, ".chatbot_data")
        self.context = AgentExecutionContext(project_context=self.project_context)
        self.registry = ActionRegistry()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_action_registry_executes_read_file(self) -> None:
        result = self.registry.execute(
            AgentAction(name="read_file", args={"path": "app.py"}),
            self.context,
        )

        self.assertEqual(result.status, "success")
        self.assertIn("VALUE", result.output)
        self.assertEqual(result.artifacts["path"], "app.py")

    def test_action_registry_blocks_unknown_action(self) -> None:
        result = self.registry.execute(
            AgentAction(name="unknown_action"),
            self.context,
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.error, "unknown_action")

    def test_public_filesystem_actions_use_conversation_tool_registry(self) -> None:
        class FakeToolRegistry:
            def __init__(self) -> None:
                self.calls = []

            def execute(self, name, **kwargs):
                self.calls.append((name, kwargs))
                return SimpleNamespace(
                    ok=True,
                    status="ok",
                    output="C:/Users/demo/config.py",
                    artifacts={"search_id": "search-1"},
                    requires_approval=False,
                    blocked_reason="",
                )

        tools = FakeToolRegistry()
        context = AgentExecutionContext(project_context=self.project_context, tool_registry=tools)

        result = self.registry.execute(
            AgentAction(name="search_files", args={"query": "config.py"}),
            context,
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.artifacts["search_id"], "search-1")
        self.assertEqual(tools.calls[0][0], "search_files")
        self.assertEqual(tools.calls[0][1]["_source"], "turn_prepass")

    def test_action_registry_blocks_confirmation_action(self) -> None:
        result = self.registry.execute(
            AgentAction(name="apply_patch", risk_level="high"),
            self.context,
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.error, "requires_confirmation")

    def test_generate_file_produces_pending_patch_without_writing(self) -> None:
        target = self.root / "generated.py"

        result = self.registry.execute(
            AgentAction(
                name="generate_file",
                args={"path": "generated.py", "content": "ANSWER = 42\n"},
                risk_level="medium",
            ),
            self.context,
        )

        self.assertEqual(result.status, "success")
        self.assertIn("pending_patch", result.artifacts)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
