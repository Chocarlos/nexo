from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from nexo.commands.base import (
    OLLAMA_STATUS_TIMEOUT_SECONDS,
    CommandContext,
    CommandPlugin,
    CommandResult,
)


class TestCommandResult(unittest.TestCase):
    def test_handled_true(self) -> None:
        result = CommandResult(handled=True)
        self.assertTrue(result.handled)

    def test_handled_false(self) -> None:
        result = CommandResult(handled=False)
        self.assertFalse(result.handled)

    def test_default_user_message_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.user_message)

    def test_default_memory_note_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.memory_note)

    def test_default_context_note_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.context_note)

    def test_default_new_mode_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.new_mode)

    def test_default_open_project_path_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.open_project_path)

    def test_default_clear_memory_is_false(self) -> None:
        result = CommandResult(handled=True)
        self.assertFalse(result.clear_memory)

    def test_default_pending_action_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.pending_action)

    def test_default_clear_pending_action_is_false(self) -> None:
        result = CommandResult(handled=True)
        self.assertFalse(result.clear_pending_action)

    def test_default_pending_patch_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.pending_patch)

    def test_default_pending_plan_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.pending_plan)

    def test_default_task_state_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.task_state)

    def test_default_clear_pending_patch_is_false(self) -> None:
        result = CommandResult(handled=True)
        self.assertFalse(result.clear_pending_patch)

    def test_default_clear_pending_plan_is_false(self) -> None:
        result = CommandResult(handled=True)
        self.assertFalse(result.clear_pending_plan)

    def test_default_refresh_inventory_is_false(self) -> None:
        result = CommandResult(handled=True)
        self.assertFalse(result.refresh_inventory)

    def test_default_invalidate_paths_is_empty_tuple(self) -> None:
        result = CommandResult(handled=True)
        self.assertEqual(result.invalidate_paths, ())

    def test_default_inject_followup_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.inject_followup)

    def test_default_followup_progress_message_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.followup_progress_message)

    def test_default_preserve_patch_retry_count_is_false(self) -> None:
        result = CommandResult(handled=True)
        self.assertFalse(result.preserve_patch_retry_count)

    def test_default_patch_retry_count_is_zero(self) -> None:
        result = CommandResult(handled=True)
        self.assertEqual(result.patch_retry_count, 0)

    def test_default_show_reasoning_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.show_reasoning)

    def test_default_reasoning_effort_override_is_none(self) -> None:
        result = CommandResult(handled=True)
        self.assertIsNone(result.reasoning_effort_override)

    def test_full_construction(self) -> None:
        result = CommandResult(
            handled=True,
            user_message="hola",
            memory_note="recuerda esto",
            context_note="contexto",
            new_mode="debug",
            clear_memory=True,
            clear_pending_action=True,
            clear_pending_patch=True,
            refresh_inventory=True,
            invalidate_paths=("a.py", "b.py"),
            inject_followup="siguiente turno",
            patch_retry_count=2,
            show_reasoning=True,
            reasoning_effort_override="high",
        )
        self.assertTrue(result.handled)
        self.assertEqual(result.user_message, "hola")
        self.assertEqual(result.memory_note, "recuerda esto")
        self.assertEqual(result.new_mode, "debug")
        self.assertTrue(result.clear_memory)
        self.assertEqual(result.invalidate_paths, ("a.py", "b.py"))
        self.assertEqual(result.patch_retry_count, 2)
        self.assertTrue(result.show_reasoning)
        self.assertEqual(result.reasoning_effort_override, "high")

    def test_is_frozen_dataclass(self) -> None:
        result = CommandResult(handled=True)
        with self.assertRaises((AttributeError, TypeError)):
            result.handled = False  # type: ignore[misc]


class TestCommandContext(unittest.TestCase):
    def _make_context(self, **overrides) -> CommandContext:
        defaults = {
            "project_context": MagicMock(),
            "inventory": MagicMock(),
            "activity_logger": MagicMock(),
            "shell_runner": MagicMock(),
            "patcher": MagicMock(),
            "current_mode": "programacion",
            "last_task_state": None,
            "pending_action": None,
            "pending_patch": None,
            "max_file_read_chars": 4000,
            "max_command_output_chars": 2000,
        }
        defaults.update(overrides)
        return CommandContext(**defaults)

    def test_required_fields_set(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.current_mode, "programacion")
        self.assertIsNone(ctx.last_task_state)
        self.assertIsNone(ctx.pending_action)
        self.assertIsNone(ctx.pending_patch)
        self.assertEqual(ctx.max_file_read_chars, 4000)
        self.assertEqual(ctx.max_command_output_chars, 2000)

    def test_optional_pending_plan_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.pending_plan)

    def test_optional_embedding_status_defaults_to_empty_string(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.embedding_status, "")

    def test_optional_model_status_defaults_to_empty_string(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.model_status, "")

    def test_optional_dream_status_defaults_to_empty_string(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.dream_status, "")

    def test_optional_patch_retry_count_defaults_to_zero(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.patch_retry_count, 0)

    def test_optional_pipeline_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.pipeline)

    def test_optional_context_drift_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.context_drift)

    def test_optional_workflow_store_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.workflow_store)

    def test_optional_learning_runtime_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.learning_runtime)

    def test_optional_session_turn_count_defaults_to_zero(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.session_turn_count, 0)

    def test_optional_show_reasoning_defaults_to_false(self) -> None:
        ctx = self._make_context()
        self.assertFalse(ctx.show_reasoning)

    def test_optional_reasoning_effort_override_defaults_to_empty(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.reasoning_effort_override, "")

    def test_optional_safety_monitor_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.safety_monitor)

    def test_optional_agent_runtime_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.agent_runtime)

    def test_optional_event_bus_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.event_bus)

    def test_optional_operational_memory_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.operational_memory)

    def test_optional_repair_callback_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.repair_callback)

    def test_optional_live_benchmark_callback_defaults_to_none(self) -> None:
        ctx = self._make_context()
        self.assertIsNone(ctx.live_benchmark_callback)

    def test_optional_command_plugin_diagnostics_defaults_to_empty_tuple(self) -> None:
        ctx = self._make_context()
        self.assertEqual(ctx.command_plugin_diagnostics, ())

    def test_is_frozen_dataclass(self) -> None:
        ctx = self._make_context()
        with self.assertRaises((AttributeError, TypeError)):
            ctx.current_mode = "otro"  # type: ignore[misc]

    def test_custom_optional_fields(self) -> None:
        mock_bus = MagicMock()
        ctx = self._make_context(
            event_bus=mock_bus,
            session_turn_count=5,
            show_reasoning=True,
            reasoning_effort_override="high",
            embedding_status="activo",
            model_status="llama3",
            patch_retry_count=3,
        )
        self.assertIs(ctx.event_bus, mock_bus)
        self.assertEqual(ctx.session_turn_count, 5)
        self.assertTrue(ctx.show_reasoning)
        self.assertEqual(ctx.reasoning_effort_override, "high")
        self.assertEqual(ctx.embedding_status, "activo")
        self.assertEqual(ctx.model_status, "llama3")
        self.assertEqual(ctx.patch_retry_count, 3)


class TestCommandPlugin(unittest.TestCase):
    def test_handle_raises_not_implemented(self) -> None:
        plugin = CommandPlugin()
        ctx = MagicMock(spec=CommandContext)
        with self.assertRaises(NotImplementedError):
            plugin.handle("cualquier cosa", ctx)

    def test_can_subclass_and_override_handle(self) -> None:
        class MyPlugin(CommandPlugin):
            def handle(self, user_input: str, context: CommandContext) -> CommandResult:
                return CommandResult(handled=True, user_message=f"eco: {user_input}")

        plugin = MyPlugin()
        ctx = MagicMock(spec=CommandContext)
        result = plugin.handle("hola", ctx)
        self.assertTrue(result.handled)
        self.assertEqual(result.user_message, "eco: hola")

    def test_subclass_can_return_not_handled(self) -> None:
        class PassthroughPlugin(CommandPlugin):
            def handle(self, user_input: str, context: CommandContext) -> CommandResult:
                return CommandResult(handled=False)

        plugin = PassthroughPlugin()
        ctx = MagicMock(spec=CommandContext)
        result = plugin.handle("no reconocido", ctx)
        self.assertFalse(result.handled)


class TestOllamaStatusTimeout(unittest.TestCase):
    def test_constant_is_positive_float(self) -> None:
        self.assertIsInstance(OLLAMA_STATUS_TIMEOUT_SECONDS, float)
        self.assertGreater(OLLAMA_STATUS_TIMEOUT_SECONDS, 0.0)


if __name__ == "__main__":
    unittest.main()
