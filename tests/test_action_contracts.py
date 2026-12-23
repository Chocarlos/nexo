from __future__ import annotations

import unittest

from nexo.action_contracts import (
    ACTION_KIND_EXECUTOR_ONLY,
    ACTION_KIND_TOOL_MAP,
    PREPASS_ACTION_TYPES,
    RUNTIME_ACTION_TYPES,
    ActionKind,
    normalize_action_kind,
    tool_for_action_kind,
)
from nexo.agent_actions import ACTION_TYPES
from nexo.tools import ACTION_REGISTRY, LEGACY_TOOL_EQUIVALENTS, legacy_action_kind


class ActionContractTests(unittest.TestCase):
    def test_all_action_kinds_have_tool_or_executor(self) -> None:
        covered = set(ACTION_KIND_TOOL_MAP) | set(ACTION_KIND_EXECUTOR_ONLY)

        for action_kind in ActionKind:
            with self.subTest(action_kind=action_kind.value):
                self.assertIn(action_kind.value, covered)

    def test_runtime_action_types_use_shared_contract(self) -> None:
        self.assertIs(ACTION_TYPES, RUNTIME_ACTION_TYPES)
        for action_type in ACTION_TYPES:
            with self.subTest(action_type=action_type):
                self.assertTrue(normalize_action_kind(action_type))

    def test_prepass_action_types_map_to_canonical_contract(self) -> None:
        for action_type in PREPASS_ACTION_TYPES:
            with self.subTest(action_type=action_type):
                self.assertIn(
                    tool_for_action_kind(action_type),
                    set(ACTION_KIND_TOOL_MAP.values()) | set(ACTION_KIND_EXECUTOR_ONLY),
                )

    def test_unknown_action_is_rejected_by_contract(self) -> None:
        with self.assertRaises(ValueError):
            normalize_action_kind("invented_action")

    def test_legacy_equivalence_map_points_to_action_contract(self) -> None:
        for command, metadata in LEGACY_TOOL_EQUIVALENTS.items():
            if metadata.get("status") not in {"dev_only", "public"}:
                continue
            with self.subTest(command=command):
                if metadata.get("action_kind"):
                    self.assertTrue(legacy_action_kind(command))

    def test_tool_map_points_to_registered_tools(self) -> None:
        # The registry is instance-bound; assert against the stable public spec names instead.
        expected_tools = {
            "inspect_project",
            "refresh_inventory",
            "retrieve_context",
            "search_repo",
            "list_roots",
            "search_files",
            "read_file",
            "read_many_files",
            "list_dir",
            "expand_dependencies",
            "read_related_tests",
            "run_tests",
            "run_read_only_command",
            "run_command",
            "write_file",
            "apply_file_diff",
            "move_path",
            "rename_path",
            "delete_path",
            "add_working_directory",
            "open_as_project",
            "propose_patch",
            "preview_patch",
            "classify_patch_risk",
            "apply_patch",
            "verify_patch",
            "rollback_patch",
            "repair_patch",
            "final_report",
        }
        for tool in ACTION_KIND_TOOL_MAP.values():
            with self.subTest(tool=tool):
                self.assertIn(tool, expected_tools)

    def test_tool_backed_action_kinds_have_callable_registry_entries(self) -> None:
        for action_kind in ActionKind:
            if action_kind.value in ACTION_KIND_EXECUTOR_ONLY:
                continue
            with self.subTest(action_kind=action_kind.value):
                self.assertTrue(callable(ACTION_REGISTRY.get(action_kind)))


if __name__ == "__main__":
    unittest.main()
