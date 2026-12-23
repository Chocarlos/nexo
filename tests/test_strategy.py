from __future__ import annotations

import unittest

from nexo.contracts import ReasoningEffort
from nexo.learning import LearningProfile
from nexo.pipeline_types import PipelineInterpretation
from nexo.router import RouteDecision
from nexo.strategy import StrategySelector


class StrategySelectorTests(unittest.TestCase):
    def test_select_prioritizes_risky_debug_paths_and_diff_style(self) -> None:
        interpretation = PipelineInterpretation(
            raw_query="arregla el modulo chatbot/router.py",
            effective_query="arregla el modulo chatbot/router.py",
            kind="debug_fix",
            target_paths=("chatbot/router.py",),
            reference_paths=(),
            output_paths=(),
            expects_patch=True,
        )
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.HIGH,
        )
        profile = LearningProfile(
            cloud_threshold_override=900,
            prefer_dependencies_early=True,
            prefer_compact_responses=False,
            prefer_applicable_diffs=True,
            dominant_task_type="fix_request",
            module_risk_scores={"chatbot/router.py": 0.92, "chatbot/storage.py": 0.44},
            raw_pattern_lines=("Preferencia del usuario: priorizar cambios aplicables con diff o patch.",),
        )

        decision = StrategySelector().select(interpretation, route, profile)

        self.assertTrue(decision.expand_dependencies_immediately)
        self.assertTrue(decision.load_related_tests)
        self.assertEqual(decision.preferred_model_alias, "local_default")
        self.assertEqual(decision.response_style, "diff_first")
        self.assertIn("chatbot/router.py", decision.risk_paths)
        self.assertEqual(decision.max_loop_iterations, 3)

    def test_select_adds_iteration_for_regressive_module(self) -> None:
        interpretation = PipelineInterpretation(
            raw_query="arregla chatbot/router.py",
            effective_query="arregla chatbot/router.py",
            kind="debug_fix",
            target_paths=("chatbot/router.py",),
            reference_paths=(),
            output_paths=(),
            expects_patch=True,
        )
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.HIGH,
        )
        profile = LearningProfile(
            cloud_threshold_override=None,
            prefer_dependencies_early=False,
            prefer_compact_responses=False,
            prefer_applicable_diffs=False,
            dominant_task_type="general",
            module_risk_scores={},
            raw_pattern_lines=(),
            regression_flags=(("chatbot/router.py", 1),),
        )

        decision = StrategySelector().select(interpretation, route, profile)

        self.assertEqual(decision.max_loop_iterations, 3)
        self.assertTrue(decision.expand_dependencies_immediately)

    def test_select_propagates_xhigh_investigation_contract(self) -> None:
        interpretation = PipelineInterpretation(
            raw_query="corrige chatbot/agent_runtime.py sin romper nada",
            effective_query="corrige chatbot/agent_runtime.py sin romper nada",
            kind="debug_fix",
            target_paths=("chatbot/agent_runtime.py",),
            reference_paths=(),
            output_paths=(),
            expects_patch=True,
        )
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.XHIGH,
        )

        decision = StrategySelector().select(interpretation, route, LearningProfile.empty())

        self.assertEqual(decision.max_loop_iterations, 6)
        self.assertEqual(decision.conditional_dependency_depth, 4)
        self.assertEqual(decision.max_evidence_items, 32)
        self.assertEqual(decision.prepass_actions, 6)
        self.assertTrue(decision.requires_hypothesis_pass)
        self.assertTrue(decision.requires_adversarial_review)
        self.assertTrue(decision.requires_completion_checklist)
        self.assertTrue(decision.requires_test_mapping)
        self.assertTrue(decision.allow_multi_window_context)


if __name__ == "__main__":
    unittest.main()
