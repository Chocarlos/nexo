from __future__ import annotations

import unittest

from nexo.action_bridge import job_action_to_turn_action, turn_action_to_job_action
from nexo.agent_actions import AgentAction as PersistentJobAction
from nexo.contracts import (
    ActionResult,
    AgentAction,
    AgentDecision,
    AgentGoal,
    AgentRuntimeState,
    ReasoningEffort,
    effort_to_budget,
)


class AgentContractsTests(unittest.TestCase):
    def test_agent_goal_serializes_roundtrip(self) -> None:
        goal = AgentGoal(
            raw_user_input="corrige router",
            normalized_goal="corrige router",
            kind="debug_fix",
            success_criteria=("patch propuesto",),
            constraints=("local-first",),
            risk_level="medium",
        )

        loaded = AgentGoal.from_dict(goal.to_dict())

        self.assertEqual(loaded, goal)

    def test_high_risk_action_forces_confirmation(self) -> None:
        action = AgentAction(name="apply_patch", risk_level="high")

        self.assertTrue(action.requires_confirmation)

    def test_turn_and_persistent_job_actions_have_explicit_bridge(self) -> None:
        turn_action = AgentAction(
            name="search_code",
            args={"query": "router"},
            expected_output="paths",
            risk_level="low",
        )

        job_action = turn_action_to_job_action(turn_action)
        roundtrip = job_action_to_turn_action(job_action)

        self.assertIsInstance(job_action, PersistentJobAction)
        self.assertEqual(job_action.action_type, "retrieve_context")
        self.assertEqual(roundtrip.name, "search_code")
        self.assertEqual(roundtrip.args, {"query": "router"})

    def test_agent_runtime_state_roundtrip(self) -> None:
        goal = AgentGoal("revisa", "revisa", "review")
        action = AgentAction(name="search_code", args={"query": "router"})
        result = ActionResult("search_code", "success", "ok", {"paths": ["chatbot/router.py"]})
        state = AgentRuntimeState(
            goal=goal,
            current_plan=(action,),
            completed_actions=(action,),
            observations=(result,),
            confidence=0.7,
            loop_iteration=1,
            status="completed",
        )

        loaded = AgentRuntimeState.from_dict(state.to_dict())

        self.assertEqual(loaded, state)

    def test_agent_decision_roundtrip(self) -> None:
        decision = AgentDecision(
            next_action=AgentAction(name="read_file", args={"path": "chatbot/core.py"}),
            stop=False,
            reason="necesita leer",
            confidence=0.9,
        )

        loaded = AgentDecision.from_dict(decision.to_dict())

        self.assertEqual(loaded, decision)

    def test_effort_to_budget_centralizes_execution_limits(self) -> None:
        budget = effort_to_budget(ReasoningEffort.XHIGH)

        self.assertEqual(budget.max_loop_iterations, 6)
        self.assertEqual(budget.max_dependency_depth, 3)
        self.assertEqual(budget.conditional_dependency_depth, 4)
        self.assertEqual(budget.max_file_budget, 24)
        self.assertEqual(budget.max_evidence_items, 32)
        self.assertEqual(budget.prepass_actions, 6)
        self.assertTrue(budget.requires_hypothesis_pass)
        self.assertTrue(budget.requires_adversarial_review)
        self.assertTrue(budget.requires_completion_checklist)
        self.assertTrue(budget.requires_test_mapping)
        self.assertTrue(budget.allow_multi_window_context)
        self.assertAlmostEqual(budget.early_stop_confidence, 0.86)
        self.assertEqual(budget.repair_attempts, 4)
        self.assertEqual(budget.reasoning_token_fraction, 1.0)
        self.assertEqual(ReasoningEffort.XHIGH.max_repair_iterations, budget.repair_attempts)

    def test_effort_budgets_keep_mode_progression_compatible(self) -> None:
        none_budget = effort_to_budget(ReasoningEffort.NONE)
        low_budget = effort_to_budget(ReasoningEffort.LOW)
        medium_budget = effort_to_budget(ReasoningEffort.MEDIUM)
        high_budget = effort_to_budget(ReasoningEffort.HIGH)
        xhigh_budget = effort_to_budget(ReasoningEffort.XHIGH)

        self.assertEqual(none_budget.max_loop_iterations, 0)
        self.assertEqual(none_budget.max_dependency_depth, 0)
        self.assertEqual(none_budget.max_file_budget, 4)
        self.assertEqual(low_budget.max_loop_iterations, 1)
        self.assertEqual(low_budget.max_dependency_depth, 1)
        self.assertEqual(low_budget.max_file_budget, 8)
        self.assertEqual(medium_budget.max_loop_iterations, 2)
        self.assertEqual(medium_budget.max_dependency_depth, 2)
        self.assertEqual(medium_budget.max_file_budget, 12)
        self.assertEqual(high_budget.max_loop_iterations, 3)
        self.assertEqual(high_budget.max_dependency_depth, 3)
        self.assertEqual(high_budget.max_file_budget, 16)
        self.assertEqual(high_budget.prepass_actions, 2)
        self.assertFalse(high_budget.requires_adversarial_review)
        self.assertGreater(xhigh_budget.max_loop_iterations, high_budget.max_loop_iterations)
        self.assertGreater(xhigh_budget.max_file_budget, high_budget.max_file_budget)


if __name__ == "__main__":
    unittest.main()
