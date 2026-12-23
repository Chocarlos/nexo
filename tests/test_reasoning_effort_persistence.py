from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nexo.commands.base import CommandContext
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.contracts import ReasoningEffort
from nexo.core_turns import CoreTurnProcessingMixin
from nexo.inventory import ProjectInventory
from nexo.operational_memory import OperationalMemory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.user_config import UserConfigManager


class ReasoningEffortPersistenceTests(unittest.TestCase):
    def test_effort_project_scope_persists_in_operational_memory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            context = ProjectContextManager(root, ".chatbot_data")
            inventory = ProjectInventory(
                project_context=context, index_file=context.profile.index_file, max_file_chars=1000
            )
            memory = OperationalMemory.for_data_dir(context.profile.data_dir)
            command_context = CommandContext(
                project_context=context,
                inventory=inventory,
                activity_logger=SimpleNamespace(),
                shell_runner=SimpleNamespace(),
                patcher=RepoPatcher(context),
                current_mode="programacion",
                last_task_state=None,
                pending_action=None,
                pending_patch=None,
                max_file_read_chars=1000,
                max_command_output_chars=1000,
                operational_memory=memory,
            )

            result = BuiltinCommandPlugin().handle("/effort high --project", command_context)
            reloaded = OperationalMemory.for_data_dir(context.profile.data_dir)

            self.assertTrue(result.handled)
            self.assertIn("default del proyecto", result.user_message or "")
            self.assertEqual(reloaded.snapshot().preferences.preferred_effort, "high")

    def test_effort_without_scope_remains_turn_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            context = ProjectContextManager(root, ".chatbot_data")
            inventory = ProjectInventory(
                project_context=context, index_file=context.profile.index_file, max_file_chars=1000
            )
            memory = OperationalMemory.for_data_dir(context.profile.data_dir)
            command_context = CommandContext(
                project_context=context,
                inventory=inventory,
                activity_logger=SimpleNamespace(),
                shell_runner=SimpleNamespace(),
                patcher=RepoPatcher(context),
                current_mode="programacion",
                last_task_state=None,
                pending_action=None,
                pending_patch=None,
                max_file_read_chars=1000,
                max_command_output_chars=1000,
                operational_memory=memory,
            )

            result = BuiltinCommandPlugin().handle("/effort low", command_context)

            self.assertEqual(result.reasoning_effort_override, "low")
            self.assertEqual(memory.snapshot().preferences.preferred_effort, "")

    def test_effort_global_scope_persists_in_user_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            context = ProjectContextManager(root, ".chatbot_data")
            inventory = ProjectInventory(
                project_context=context, index_file=context.profile.index_file, max_file_chars=1000
            )
            user_config = UserConfigManager(root / "user_config.json")
            command_context = CommandContext(
                project_context=context,
                inventory=inventory,
                activity_logger=SimpleNamespace(),
                shell_runner=SimpleNamespace(),
                patcher=RepoPatcher(context),
                current_mode="programacion",
                last_task_state=None,
                pending_action=None,
                pending_patch=None,
                max_file_read_chars=1000,
                max_command_output_chars=1000,
                user_config_manager=user_config,
            )

            result = BuiltinCommandPlugin().handle("/effort xhigh --global", command_context)
            reloaded = UserConfigManager(root / "user_config.json")

            self.assertTrue(result.handled)
            self.assertIn("default global", result.user_message or "")
            self.assertEqual(reloaded.snapshot().preferences.default_reasoning_effort, "xhigh")

    def test_configured_effort_priority_is_turn_project_global(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            context = ProjectContextManager(root, ".chatbot_data")
            memory = OperationalMemory.for_data_dir(context.profile.data_dir)
            user_config = UserConfigManager(root / "user_config.json")
            user_config.set_default_reasoning_effort("low")

            engine = SimpleNamespace(
                reasoning_effort_override="",
                operational_memory=memory,
                user_config_manager=user_config,
            )
            self.assertEqual(CoreTurnProcessingMixin._configured_reasoning_effort(engine), ReasoningEffort.LOW)

            memory.set_preferred_effort("high")
            self.assertEqual(CoreTurnProcessingMixin._configured_reasoning_effort(engine), ReasoningEffort.HIGH)

            engine.reasoning_effort_override = "medium"
            self.assertEqual(CoreTurnProcessingMixin._configured_reasoning_effort(engine), ReasoningEffort.MEDIUM)


if __name__ == "__main__":
    unittest.main()
