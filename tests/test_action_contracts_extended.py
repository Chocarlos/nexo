from __future__ import annotations

import unittest

from nexo.action_contracts import (
    ACTION_ALIASES,
    ACTION_KIND_EXECUTOR_ONLY,
    ActionKind,
    is_known_action,
    normalize_action_kind,
    tool_for_action_kind,
)


class TestNormalizeActionKind(unittest.TestCase):
    def test_known_action_kind_value(self) -> None:
        result = normalize_action_kind("read_file")
        self.assertEqual(result, "read_file")

    def test_alias_maps_to_canonical(self) -> None:
        result = normalize_action_kind("inspect_inventory")
        self.assertEqual(result, ActionKind.INSPECT_PROJECT.value)

    def test_case_normalized_alias(self) -> None:
        result = normalize_action_kind("INSPECT_INVENTORY")
        self.assertEqual(result, ActionKind.INSPECT_PROJECT.value)

    def test_hyphen_normalized_to_underscore(self) -> None:
        result = normalize_action_kind("read-file")
        self.assertEqual(result, "read_file")

    def test_unknown_action_raises(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            normalize_action_kind("completely_unknown_xyz")
        self.assertIn("Accion agentic desconocida", str(ctx.exception))

    def test_empty_string_raises(self) -> None:
        with self.assertRaises(ValueError):
            normalize_action_kind("")

    def test_none_raises(self) -> None:
        with self.assertRaises(ValueError):
            normalize_action_kind(None)

    def test_alias_with_space_normalized(self) -> None:
        result = normalize_action_kind("inspect project")
        self.assertEqual(result, ActionKind.INSPECT_PROJECT.value)

    def test_exact_value_not_in_normalized_but_in_values(self) -> None:
        result = normalize_action_kind("propose_patch")
        self.assertEqual(result, ActionKind.PROPOSE_PATCH.value)

    def test_all_aliases_resolve(self) -> None:
        for alias, expected in ACTION_ALIASES.items():
            result = normalize_action_kind(alias)
            self.assertEqual(result, expected, f"Alias {alias!r} should map to {expected!r}")


class TestToolForActionKind(unittest.TestCase):
    def test_known_tool_action(self) -> None:
        result = tool_for_action_kind("read_file")
        self.assertEqual(result, "read_file")

    def test_executor_only_action_returns_kind(self) -> None:
        result = tool_for_action_kind("request_approval")
        self.assertEqual(result, "request_approval")

    def test_close_mission_executor_only(self) -> None:
        result = tool_for_action_kind("close_mission")
        self.assertEqual(result, "close_mission")

    def test_capture_observation_executor_only(self) -> None:
        result = tool_for_action_kind("capture_observation")
        self.assertEqual(result, "capture_observation")

    def test_unknown_raises(self) -> None:
        with self.assertRaises(ValueError):
            tool_for_action_kind("totally_unknown_xyz")

    def test_alias_resolves_to_tool(self) -> None:
        result = tool_for_action_kind("inspect_inventory")
        self.assertEqual(result, "inspect_project")


class TestIsKnownAction(unittest.TestCase):
    def test_known_action_returns_true(self) -> None:
        self.assertTrue(is_known_action("read_file"))

    def test_alias_returns_true(self) -> None:
        self.assertTrue(is_known_action("inspect_inventory"))

    def test_unknown_returns_false(self) -> None:
        self.assertFalse(is_known_action("not_a_real_action_xyz"))

    def test_empty_returns_false(self) -> None:
        self.assertFalse(is_known_action(""))

    def test_none_returns_false(self) -> None:
        self.assertFalse(is_known_action(None))

    def test_all_action_kind_values_are_known(self) -> None:
        for action in ActionKind:
            self.assertTrue(is_known_action(action.value), f"{action.value} should be known")


class TestActionKindExecutorOnly(unittest.TestCase):
    def test_request_approval_is_executor_only(self) -> None:
        self.assertIn("request_approval", ACTION_KIND_EXECUTOR_ONLY)

    def test_close_mission_is_executor_only(self) -> None:
        self.assertIn("close_mission", ACTION_KIND_EXECUTOR_ONLY)

    def test_capture_observation_is_executor_only(self) -> None:
        self.assertIn("capture_observation", ACTION_KIND_EXECUTOR_ONLY)

    def test_read_file_not_executor_only(self) -> None:
        self.assertNotIn("read_file", ACTION_KIND_EXECUTOR_ONLY)


if __name__ == "__main__":
    unittest.main()
