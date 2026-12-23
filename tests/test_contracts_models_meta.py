from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# chatbot/contracts.py
# ---------------------------------------------------------------------------


class TestReasoningEffortProperties(unittest.TestCase):
    def test_from_value_none_returns_none(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.from_value(None)
        self.assertIsNone(result)

    def test_max_loop_iterations_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.HIGH.max_loop_iterations
        self.assertIsInstance(result, int)
        self.assertGreater(result, 0)

    def test_max_dependency_depth_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.MEDIUM.max_dependency_depth
        self.assertIsInstance(result, int)

    def test_max_dependency_files_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.LOW.max_dependency_files
        self.assertIsInstance(result, int)

    def test_reasoning_budget_ratio_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.HIGH.reasoning_budget_ratio
        self.assertIsInstance(result, float)

    def test_conditional_dependency_depth_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.XHIGH.conditional_dependency_depth
        self.assertIsInstance(result, int)

    def test_max_evidence_items_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.HIGH.max_evidence_items
        self.assertIsInstance(result, int)

    def test_requires_hypothesis_pass_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.XHIGH.requires_hypothesis_pass
        self.assertIsInstance(result, bool)

    def test_requires_adversarial_review_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.XHIGH.requires_adversarial_review
        self.assertIsInstance(result, bool)

    def test_requires_completion_checklist_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.XHIGH.requires_completion_checklist
        self.assertIsInstance(result, bool)

    def test_requires_test_mapping_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.HIGH.requires_test_mapping
        self.assertIsInstance(result, bool)

    def test_early_stop_confidence_property(self) -> None:
        from nexo.contracts import ReasoningEffort

        result = ReasoningEffort.MEDIUM.early_stop_confidence
        self.assertIsInstance(result, float)


class TestProgressUpdateFromDict(unittest.TestCase):
    def test_from_dict_creates_instance(self) -> None:
        from nexo.contracts import ProgressUpdate

        update = ProgressUpdate.from_dict({"stage": "gather", "message": "reading files", "iteration": 2})
        self.assertEqual(update.stage, "gather")
        self.assertEqual(update.iteration, 2)

    def test_from_dict_defaults(self) -> None:
        from nexo.contracts import ProgressUpdate

        update = ProgressUpdate.from_dict({})
        self.assertEqual(update.stage, "")
        self.assertEqual(update.iteration, 0)


class TestPendingPlanFromDict(unittest.TestCase):
    def test_none_returns_none(self) -> None:
        from nexo.contracts import PendingPlan

        result = PendingPlan.from_dict(None)
        self.assertIsNone(result)

    def test_missing_summary_returns_none(self) -> None:
        from nexo.contracts import PendingPlan

        result = PendingPlan.from_dict({"original_input": "test"})
        self.assertIsNone(result)

    def test_missing_original_input_returns_none(self) -> None:
        from nexo.contracts import PendingPlan

        result = PendingPlan.from_dict({"summary": "test"})
        self.assertIsNone(result)

    def test_valid_dict_creates_plan(self) -> None:
        from nexo.contracts import PendingPlan

        result = PendingPlan.from_dict({"summary": "do the task", "original_input": "user query"})
        self.assertIsNotNone(result)
        self.assertEqual(result.summary, "do the task")


class TestAgentDecisionFromDict(unittest.TestCase):
    def test_none_returns_none(self) -> None:
        from nexo.contracts import AgentDecision

        result = AgentDecision.from_dict(None)
        self.assertIsNone(result)

    def test_valid_dict_creates_decision(self) -> None:
        from nexo.contracts import AgentDecision

        result = AgentDecision.from_dict({"stop": True, "reason": "done"})
        self.assertIsNotNone(result)
        self.assertTrue(result.stop)


class TestBoundedConfidence(unittest.TestCase):
    def test_invalid_value_returns_zero(self) -> None:
        from nexo.contracts import _bounded_confidence

        result = _bounded_confidence("not_a_float")
        self.assertEqual(result, 0.0)

    def test_none_returns_zero(self) -> None:
        from nexo.contracts import _bounded_confidence

        result = _bounded_confidence(None)
        self.assertEqual(result, 0.0)

    def test_valid_float(self) -> None:
        from nexo.contracts import _bounded_confidence

        result = _bounded_confidence(0.75)
        self.assertAlmostEqual(result, 0.75)


# ---------------------------------------------------------------------------
# chatbot/models.py
# ---------------------------------------------------------------------------


class TestModelProfileReasoningBudgetNoContextTokens(unittest.TestCase):
    def test_no_max_context_tokens_returns_budget(self) -> None:
        from nexo.contracts import ReasoningEffort
        from nexo.models import ModelProfile

        p = ModelProfile(provider="ollama", model="llama3", max_context_tokens=0)
        budget = p.reasoning_budget_tokens(ReasoningEffort.HIGH)
        self.assertIsInstance(budget, int)

    def test_with_max_context_tokens_clamps_budget(self) -> None:
        from nexo.contracts import ReasoningEffort
        from nexo.models import ModelProfile

        p = ModelProfile(provider="ollama", model="llama3", max_context_tokens=8000)
        budget = p.reasoning_budget_tokens(ReasoningEffort.HIGH)
        self.assertLessEqual(budget, 8000 // 3)


class TestModelConfigValidatorPreferCloud(unittest.TestCase):
    def test_prefer_cloud_not_tuple_adds_issue(self) -> None:
        from nexo.models import ModelConfigValidator, ModelProfile

        p = ModelProfile(provider="ollama", model="llama3", prefer_cloud_for_tasks="not_a_tuple")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p)
        self.assertTrue(any("prefer_cloud_for_tasks" in i.field for i in issues))


class TestModelsYamlParserEdgeCases(unittest.TestCase):
    def test_non_section_top_level_raises(self) -> None:
        import nexo.models as m

        with patch.object(m, "yaml", None):
            with self.assertRaisesRegex(ValueError, "secciones top-level"):
                m._load_yaml_like("local_default\n  provider: ollama\n")

    def test_empty_top_level_section_raises(self) -> None:
        import nexo.models as m

        with patch.object(m, "yaml", None):
            with self.assertRaises(ValueError):
                m._load_yaml_like(":  \n")


# ---------------------------------------------------------------------------
# chatbot/meta_reflector.py
# ---------------------------------------------------------------------------


class TestMetaReflectorPatternLines(unittest.TestCase):
    def _make_reflector(self):
        import tempfile
        from pathlib import Path

        from nexo.meta_reflector import MetaReflector

        inventory = MagicMock()
        inventory.snapshot.by_path.return_value = {}
        with tempfile.TemporaryDirectory() as tmp:
            target_file = Path(tmp) / "reflection.json"
            reflector = MetaReflector(inventory=inventory, target_file=target_file)
        return reflector, inventory

    def test_user_preference_adds_spanish_note(self) -> None:
        reflector, _ = self._make_reflector()
        memory_rows = [{"user": "responde en espanol"}]
        result = reflector.analyze_traces(
            workflow_rows=[],
            reflection_rows=[],
            memory_rows=memory_rows,
        )
        self.assertTrue(any("espanol" in line for line in result.pattern_lines))

    def test_reflection_routes_repeated_adds_note(self) -> None:
        reflector, _ = self._make_reflector()
        reflection_rows = [
            {"route_reason": "debug_fix"},
            {"route_reason": "debug_fix"},
            {"route_reason": "debug_fix"},
        ]
        result = reflector.analyze_traces(
            workflow_rows=[],
            reflection_rows=reflection_rows,
            memory_rows=[],
        )
        self.assertTrue(any("persistente" in line for line in result.pattern_lines))

    def test_load_non_dict_payload_returns_none(self) -> None:
        import tempfile
        from pathlib import Path

        from nexo.meta_reflector import MetaReflector

        with tempfile.TemporaryDirectory() as tmp:
            target_file = Path(tmp) / "reflection.json"
            target_file.write_text('"not_a_dict"', encoding="utf-8")
            reflector = MetaReflector(inventory=MagicMock(), target_file=target_file)
            result = reflector.load()
        self.assertIsNone(result)

    def test_weight_adjustments_path_not_found_returns_empty(self) -> None:
        reflector, inventory = self._make_reflector()
        # by_path returns {} so no entry found → continue → category_scores empty → ()
        inventory.snapshot.by_path.return_value = {}
        result = reflector._category_weight_overrides((("nonexistent.py", 0.9),))
        self.assertEqual(result, ())

    def test_weight_adjustments_empty_input_returns_empty(self) -> None:
        reflector, _ = self._make_reflector()
        result = reflector._category_weight_overrides(())
        self.assertEqual(result, ())


if __name__ == "__main__":
    unittest.main()
