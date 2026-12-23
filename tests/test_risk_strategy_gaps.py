from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexo.contracts import ReasoningEffort
from nexo.learning import LearningProfile
from nexo.pipeline_types import PipelineInterpretation
from nexo.strategy import StrategySelector


def _make_profile(**overrides) -> LearningProfile:
    defaults = {
        "cloud_threshold_override": None,
        "prefer_dependencies_early": False,
        "prefer_compact_responses": False,
        "prefer_applicable_diffs": False,
        "dominant_task_type": "review",
        "module_risk_scores": {},
        "raw_pattern_lines": (),
    }
    defaults.update(overrides)
    return LearningProfile(**defaults)


def _make_interpretation(**overrides) -> PipelineInterpretation:
    defaults = {
        "raw_query": "test",
        "effective_query": "test",
        "kind": "review",
        "target_paths": (),
        "reference_paths": (),
        "output_paths": (),
        "expects_patch": False,
    }
    defaults.update(overrides)
    return PipelineInterpretation(**defaults)


class TestStrategyResponseStyle(unittest.TestCase):
    def test_prefer_compact_responses_returns_compact(self) -> None:
        interp = _make_interpretation()
        profile = _make_profile(prefer_compact_responses=True)
        # medium reasoning effort so it doesn't hit the NONE/LOW case first
        result = StrategySelector._response_style(interp, profile, ReasoningEffort.MEDIUM)
        self.assertEqual(result, "compact")

    def test_low_reasoning_effort_returns_compact(self) -> None:
        interp = _make_interpretation()
        profile = _make_profile()
        result = StrategySelector._response_style(interp, profile, ReasoningEffort.LOW)
        self.assertEqual(result, "compact")

    def test_default_returns_explain_first(self) -> None:
        interp = _make_interpretation()
        profile = _make_profile()
        result = StrategySelector._response_style(interp, profile, ReasoningEffort.MEDIUM)
        self.assertEqual(result, "explain_first")


class TestStrategyPreferredModelAlias(unittest.TestCase):
    def _make_route(self, prefer_cloud=False, model_alias="local_default"):
        route = MagicMock()
        route.prefer_cloud_fallback = prefer_cloud
        route.model_alias = model_alias
        return route

    def test_debug_fix_kind_returns_local_default(self) -> None:
        interp = _make_interpretation(kind="debug_fix")
        profile = _make_profile()
        route = self._make_route(model_alias="cloud")
        result = StrategySelector._preferred_model_alias(interp, route, profile, ())
        self.assertEqual(result, "local_default")

    def test_risk_paths_with_debug_dominant_task(self) -> None:
        interp = _make_interpretation(kind="review")
        profile = _make_profile(dominant_task_type="debug_fix")
        route = self._make_route(model_alias="cloud")
        result = StrategySelector._preferred_model_alias(interp, route, profile, ("risky/module.py",))
        self.assertEqual(result, "local_default")

    def test_prefer_cloud_returns_route_alias(self) -> None:
        interp = _make_interpretation(kind="review")
        profile = _make_profile()
        route = self._make_route(prefer_cloud=True, model_alias="cloud_fallback")
        result = StrategySelector._preferred_model_alias(interp, route, profile, ())
        self.assertEqual(result, "cloud_fallback")


class TestStrategyRiskPaths(unittest.TestCase):
    def test_no_module_risk_scores_returns_empty(self) -> None:
        interp = _make_interpretation()
        profile = _make_profile(module_risk_scores={})
        result = StrategySelector._risk_paths(interp, profile)
        self.assertEqual(result, ())

    def test_scores_with_zero_skipped(self) -> None:
        interp = _make_interpretation()
        profile = _make_profile(module_risk_scores={"file.py": 0.0, "other.py": 0.8})
        result = StrategySelector._risk_paths(interp, profile)
        self.assertNotIn("file.py", result)

    def test_matches_hints_and_breaks_at_3(self) -> None:
        interp = _make_interpretation(target_paths=("a.py", "b.py", "c.py", "d.py"))
        profile = _make_profile(module_risk_scores={"a.py": 0.9, "b.py": 0.8, "c.py": 0.7, "d.py": 0.6})
        result = StrategySelector._risk_paths(interp, profile)
        self.assertLessEqual(len(result), 3)

    def test_no_hint_match_returns_top_scores(self) -> None:
        interp = _make_interpretation(target_paths=("unrelated.py",))
        profile = _make_profile(module_risk_scores={"risky.py": 0.9, "also_risky.py": 0.8})
        result = StrategySelector._risk_paths(interp, profile)
        # no hint matches, returns top 2 with score >= 0.5
        self.assertIn("risky.py", result)


class TestStrategyRegressionPaths(unittest.TestCase):
    def _make_profile_with_flags(self, flags: dict[str, int]) -> LearningProfile:
        regression_flags = tuple((path, count) for path, count in flags.items())
        return _make_profile(regression_flags=regression_flags)

    def test_empty_regression_map_returns_empty(self) -> None:
        interp = _make_interpretation()
        profile = _make_profile(regression_flags=())
        result = StrategySelector._regression_paths(interp, profile)
        self.assertEqual(result, ())

    def test_zero_count_skipped(self) -> None:
        interp = _make_interpretation()
        profile = self._make_profile_with_flags({"bad.py": 0, "good.py": 3})
        result = StrategySelector._regression_paths(interp, profile)
        self.assertNotIn("bad.py", result)

    def test_hint_mismatch_skipped(self) -> None:
        interp = _make_interpretation(target_paths=("target.py",))
        profile = self._make_profile_with_flags({"unrelated.py": 5})
        result = StrategySelector._regression_paths(interp, profile)
        self.assertEqual(result, ())

    def test_breaks_at_3_matches(self) -> None:
        interp = _make_interpretation(target_paths=("a.py", "b.py", "c.py", "d.py"))
        profile = self._make_profile_with_flags({"a.py": 4, "b.py": 3, "c.py": 2, "d.py": 1})
        result = StrategySelector._regression_paths(interp, profile)
        self.assertLessEqual(len(result), 3)


# ---------------------------------------------------------------------------
# chatbot/risk_policy.py
# ---------------------------------------------------------------------------


class TestRiskPolicyRequiresStrictCreate(unittest.TestCase):
    def test_sensitive_path_returns_true(self) -> None:
        from nexo.risk_policy import ProjectRiskPolicy

        result = ProjectRiskPolicy._requires_strict_create_confirmation(".env")
        self.assertTrue(result)

    def test_non_sensitive_path_returns_false(self) -> None:
        from nexo.risk_policy import ProjectRiskPolicy

        result = ProjectRiskPolicy._requires_strict_create_confirmation("src/regular_module.py")
        self.assertFalse(result)


class TestLoadYamlFallback(unittest.TestCase):
    def test_fallback_parser_parses_basic_yaml(self) -> None:
        import nexo.risk_policy as rp

        with tempfile.TemporaryDirectory() as tmp:
            yaml_file = Path(tmp) / "test.yaml"
            yaml_file.write_text("key:\n  - value1\n  - value2\n", encoding="utf-8")
            with patch.object(rp, "yaml", None):
                result = rp._load_yaml(yaml_file)
        self.assertIn("key", result)
        self.assertIsInstance(result["key"], list)

    def test_fallback_parser_key_value_pairs(self) -> None:
        import nexo.risk_policy as rp

        with tempfile.TemporaryDirectory() as tmp:
            yaml_file = Path(tmp) / "test.yaml"
            yaml_file.write_text("section:\n  field: value\n", encoding="utf-8")
            with patch.object(rp, "yaml", None):
                result = rp._load_yaml(yaml_file)
        self.assertIn("section", result)

    def test_fallback_parser_skips_comments(self) -> None:
        import nexo.risk_policy as rp

        with tempfile.TemporaryDirectory() as tmp:
            yaml_file = Path(tmp) / "test.yaml"
            yaml_file.write_text("# This is a comment\nkey:\n  - item\n", encoding="utf-8")
            with patch.object(rp, "yaml", None):
                result = rp._load_yaml(yaml_file)
        self.assertIn("key", result)

    def test_fallback_parser_missing_file_returns_empty(self) -> None:
        import nexo.risk_policy as rp

        with patch.object(rp, "yaml", None):
            result = rp._load_yaml(Path("/nonexistent/path.yaml"))
        self.assertEqual(result, {})


if __name__ == "__main__":
    unittest.main()
