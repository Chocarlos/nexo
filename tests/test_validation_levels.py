from __future__ import annotations

import unittest

from nexo.contracts import ReasoningEffort
from nexo.validation_levels import (
    ValidationLevel,
    ValidationLevelSelector,
    _is_critical_path,
    level_from_value,
)


class ValidationLevelSelectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sel = ValidationLevelSelector()

    def test_explanation_is_level_0(self) -> None:
        d = self.sel.select(task_kind="explicacion")
        self.assertEqual(d.level, ValidationLevel.LEVEL_0)
        self.assertFalse(d.run_focused_tests)
        self.assertFalse(d.require_policy_check)

    def test_patch_simple_is_level_1(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("app/x.py",))
        self.assertEqual(d.level, ValidationLevel.LEVEL_1)
        self.assertTrue(d.require_structural)
        self.assertTrue(d.require_policy_check)
        self.assertFalse(d.run_focused_tests)

    def test_bugfix_is_level_2_runs_focused(self) -> None:
        d = self.sel.select(task_kind="bugfix", modified_paths=("app/x.py",))
        self.assertEqual(d.level, ValidationLevel.LEVEL_2)
        self.assertTrue(d.run_focused_tests)
        self.assertFalse(d.run_full_suite)

    def test_refactor_is_level_3_runs_full_suite(self) -> None:
        d = self.sel.select(task_kind="refactor")
        self.assertEqual(d.level, ValidationLevel.LEVEL_3)
        self.assertTrue(d.run_full_suite)

    def test_general_task_with_and_without_paths(self) -> None:
        self.assertEqual(self.sel.select(task_kind="otra").level, ValidationLevel.LEVEL_0)
        self.assertEqual(self.sel.select(task_kind="otra", modified_paths=("a.py",)).level, ValidationLevel.LEVEL_1)

    def test_multifile_change_escalates_to_level_3(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("a.py", "b.py", "c.py", "d.py"))
        self.assertGreaterEqual(d.level, ValidationLevel.LEVEL_3)
        self.assertIn("multiarchivo", d.reason)

    def test_large_diff_escalates_to_level_3(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("a.py",), diff_line_count=300)
        self.assertGreaterEqual(d.level, ValidationLevel.LEVEL_3)
        self.assertIn("diff grande", d.reason)

    def test_critical_module_forces_level_4(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("chatbot/patcher.py",))
        self.assertEqual(d.level, ValidationLevel.LEVEL_4)
        self.assertTrue(d.require_semantic_review)
        self.assertTrue(d.requires_lsp)
        self.assertIn("modulo critico", d.reason)

    def test_sensitive_override_forces_level_4(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("app/x.py",), sensitive_override=True)
        self.assertEqual(d.level, ValidationLevel.LEVEL_4)
        self.assertIn("sensible", d.reason)

    def test_high_risk_forces_level_4(self) -> None:
        d = self.sel.select(task_kind="patch", risk_level="dangerous")
        self.assertEqual(d.level, ValidationLevel.LEVEL_4)

    def test_failure_history_escalates_to_level_3(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("a.py",), failure_history=("a.py",))
        self.assertGreaterEqual(d.level, ValidationLevel.LEVEL_3)

    def test_effort_xhigh_forces_level_4(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("a.py",), effort=ReasoningEffort.XHIGH)
        self.assertEqual(d.level, ValidationLevel.LEVEL_4)

    def test_effort_high_escalates_to_level_3_with_paths(self) -> None:
        d = self.sel.select(task_kind="patch", modified_paths=("a.py",), effort="high")
        self.assertGreaterEqual(d.level, ValidationLevel.LEVEL_3)

    def test_agent_profile_floor_raises_level(self) -> None:
        d = self.sel.select(task_kind="explicacion", agent_profile_floor=ValidationLevel.LEVEL_2)
        self.assertGreaterEqual(d.level, ValidationLevel.LEVEL_2)
        self.assertIn("perfil de agente", d.reason)

    def test_decision_to_dict_shape(self) -> None:
        payload = self.sel.select(task_kind="refactor").to_dict()
        self.assertEqual(payload["level"], 3)
        self.assertEqual(payload["level_label"], "VALIDATION_LEVEL_3")
        self.assertTrue(payload["run_full_suite"])


class LevelFromValueTests(unittest.TestCase):
    def test_int_value(self) -> None:
        self.assertEqual(level_from_value(2), ValidationLevel.LEVEL_2)

    def test_label_string(self) -> None:
        self.assertEqual(level_from_value("VALIDATION_LEVEL_4"), ValidationLevel.LEVEL_4)

    def test_invalid_returns_default(self) -> None:
        self.assertEqual(level_from_value("basura"), ValidationLevel.LEVEL_1)
        self.assertEqual(level_from_value(None, default=ValidationLevel.LEVEL_0), ValidationLevel.LEVEL_0)


class CriticalPathTests(unittest.TestCase):
    def test_marker_detection_is_case_and_sep_insensitive(self) -> None:
        self.assertTrue(_is_critical_path("chatbot\\Risk_Policy.py"))
        self.assertTrue(_is_critical_path("chatbot/agent_runtime.py"))
        self.assertFalse(_is_critical_path("app/ui/button.py"))


if __name__ == "__main__":
    unittest.main()
