from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from nexo.activity import ActivityLogger
from nexo.contracts import PendingPlan, PipelineSubtask
from nexo.pipeline_types import GatheredFile, PipelineInterpretation, PipelinePlan
from nexo.plan_engine import PlanEngine
from nexo.router import RouteDecision


def _make_interpretation(
    kind: str,
    query: str = "consulta de prueba",
    output_paths: tuple[str, ...] = (),
    target_paths: tuple[str, ...] = (),
    reference_paths: tuple[str, ...] = (),
) -> PipelineInterpretation:
    return PipelineInterpretation(
        raw_query=query,
        effective_query=query,
        kind=kind,
        target_paths=target_paths,
        reference_paths=reference_paths,
        output_paths=output_paths,
        expects_patch=False,
    )


def _make_plan(*, should_validate: bool = False, needs_deep_analysis: bool = False) -> PipelinePlan:
    return PipelinePlan(
        steps=("interpret", "plan", "gather", "execute", "validate", "respond"),
        read_targets=(),
        subtasks=(),
        response_contract="",
        should_validate=should_validate,
        needs_deep_analysis=needs_deep_analysis,
    )


def _make_route(reason: str = "general") -> RouteDecision:
    return RouteDecision(
        mode_override="",
        model_alias="local_default",
        requires_retrieval=True,
        deep_analysis=False,
        deterministic_response=None,
        reason=reason,
    )


class PlanEngineSubtasksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = PlanEngine(activity_logger=MagicMock(spec=ActivityLogger))

    def test_generate_module_returns_four_subtasks(self) -> None:
        interpretation = _make_interpretation("generate_module")
        subtasks = self.engine.plan_subtasks(interpretation)
        self.assertEqual(len(subtasks), 4)
        keys = {s.key for s in subtasks}
        self.assertIn("inspect_targets", keys)
        self.assertIn("prepare_patch", keys)

    def test_debug_fix_returns_four_subtasks(self) -> None:
        interpretation = _make_interpretation("debug_fix")
        subtasks = self.engine.plan_subtasks(interpretation)
        self.assertEqual(len(subtasks), 4)
        self.assertEqual(subtasks[0].key, "locate_failure")

    def test_review_returns_three_subtasks(self) -> None:
        interpretation = _make_interpretation("review")
        subtasks = self.engine.plan_subtasks(interpretation)
        self.assertEqual(len(subtasks), 3)
        self.assertEqual(subtasks[-1].key, "report_findings")

    def test_general_returns_two_subtasks(self) -> None:
        interpretation = _make_interpretation("general")
        subtasks = self.engine.plan_subtasks(interpretation)
        self.assertEqual(len(subtasks), 2)

    def test_code_edit_returns_three_subtasks(self) -> None:
        subtasks = self.engine.plan_subtasks(_make_interpretation("code_edit"))
        self.assertEqual(len(subtasks), 3)

    def test_refactor_global_returns_four_subtasks(self) -> None:
        subtasks = self.engine.plan_subtasks(_make_interpretation("refactor_global"))
        self.assertEqual(len(subtasks), 4)


class PlanEnginePlanApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = PlanEngine(activity_logger=MagicMock(spec=ActivityLogger))

    def test_approved_plan_skips_approval(self) -> None:
        interpretation = _make_interpretation("generate_module", output_paths=("a.py", "b.py"))
        plan = _make_plan()
        approved = PendingPlan(
            original_input="x", effective_query="x", summary="", kind="generate_module", output_paths=()
        )
        self.assertFalse(self.engine.requires_plan_approval(interpretation, plan, approved_plan=approved))

    def test_refactor_global_always_requires_approval(self) -> None:
        interpretation = _make_interpretation("refactor_global")
        plan = _make_plan()
        self.assertTrue(self.engine.requires_plan_approval(interpretation, plan, approved_plan=None))

    def test_generate_module_two_output_paths_requires_approval(self) -> None:
        interpretation = _make_interpretation("generate_module", output_paths=("a.py", "b.py"))
        plan = _make_plan()
        self.assertTrue(self.engine.requires_plan_approval(interpretation, plan, approved_plan=None))

    def test_generate_module_single_output_no_multi_hint_skips_approval(self) -> None:
        interpretation = _make_interpretation("generate_module", output_paths=("a.py",))
        plan = _make_plan()
        self.assertFalse(self.engine.requires_plan_approval(interpretation, plan, approved_plan=None))

    def test_debug_fix_never_requires_approval(self) -> None:
        interpretation = _make_interpretation("debug_fix")
        plan = _make_plan()
        self.assertFalse(self.engine.requires_plan_approval(interpretation, plan, approved_plan=None))


class PlanEnginePlanSummaryTests(unittest.TestCase):
    def test_summary_contains_kind_and_targets(self) -> None:
        interpretation = _make_interpretation("generate_module", output_paths=("chatbot/new_mod.py",))
        plan = _make_plan(should_validate=True)
        summary = PlanEngine.generate_plan_summary(interpretation, plan)
        self.assertIn("generate_module", summary)
        self.assertIn("chatbot/new_mod.py", summary)
        self.assertIn("4.", summary)

    def test_summary_without_validate_has_no_step_four(self) -> None:
        interpretation = _make_interpretation("general")
        plan = _make_plan(should_validate=False)
        summary = PlanEngine.generate_plan_summary(interpretation, plan)
        self.assertNotIn("4.", summary)

    def test_summary_with_deep_analysis_adds_step_five(self) -> None:
        interpretation = _make_interpretation("generate_module")
        plan = _make_plan(should_validate=True, needs_deep_analysis=True)
        summary = PlanEngine.generate_plan_summary(interpretation, plan)
        self.assertIn("5.", summary)


class PlanEngineResolveSubtasksTests(unittest.TestCase):
    def test_inspect_targets_completed_when_files_present(self) -> None:
        subtasks = (PipelineSubtask("inspect_targets", "objetivo"),)
        files = (GatheredFile(path="chatbot/foo.py", content=""),)
        resolved = PlanEngine.resolve_subtasks(
            subtasks,
            interpretation=_make_interpretation("general"),
            all_files=files,
            executed_read_targets=(),
        )
        self.assertEqual(resolved[0].status, "completed")
        self.assertIn("chatbot/foo.py", resolved[0].detail)

    def test_inspect_targets_pending_when_no_files(self) -> None:
        subtasks = (PipelineSubtask("inspect_targets", "objetivo"),)
        resolved = PlanEngine.resolve_subtasks(
            subtasks,
            interpretation=_make_interpretation("general"),
            all_files=(),
            executed_read_targets=(),
        )
        self.assertEqual(resolved[0].status, "pending")

    def test_prepare_patch_ready_when_files_present(self) -> None:
        subtasks = (PipelineSubtask("prepare_patch", "objetivo"),)
        files = (GatheredFile(path="chatbot/bar.py", content=""),)
        resolved = PlanEngine.resolve_subtasks(
            subtasks,
            interpretation=_make_interpretation("debug_fix"),
            all_files=files,
            executed_read_targets=(),
        )
        self.assertEqual(resolved[0].status, "ready")
        self.assertIn("diagnostico", resolved[0].detail)

    def test_expand_dependencies_in_progress_when_files_but_no_expanded(self) -> None:
        subtasks = (PipelineSubtask("expand_dependencies", "objetivo"),)
        files = (GatheredFile(path="chatbot/baz.py", content=""),)
        resolved = PlanEngine.resolve_subtasks(
            subtasks,
            interpretation=_make_interpretation("debug_fix"),
            all_files=files,
            executed_read_targets=(),
        )
        self.assertEqual(resolved[0].status, "in_progress")


class PlanEngineResponseContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = PlanEngine(activity_logger=MagicMock(spec=ActivityLogger))

    def test_generate_module_contract_mentions_path_equals(self) -> None:
        interpretation = _make_interpretation("generate_module", output_paths=("chatbot/mod.py",))
        contract = self.engine.response_contract(interpretation, _make_route(), "code")
        self.assertIn("path=", contract)
        self.assertIn("chatbot/mod.py", contract)

    def test_debug_fix_contract_mentions_diagnosis(self) -> None:
        interpretation = _make_interpretation("debug_fix", target_paths=("chatbot/core.py",))
        contract = self.engine.response_contract(interpretation, _make_route("fix_request"), "depuracion")
        self.assertIn("diagnosis", contract)
        self.assertIn("chatbot/core.py", contract)

    def test_revision_mode_contract_mentions_findings(self) -> None:
        interpretation = _make_interpretation("general")
        contract = self.engine.response_contract(interpretation, _make_route(), "revision")
        self.assertIn("findings", contract)

    def test_general_contract_mentions_route_reason(self) -> None:
        interpretation = _make_interpretation("general")
        route = _make_route("general")
        contract = self.engine.response_contract(interpretation, route, "code")
        self.assertIn("general", contract)


class PlanEngineRecordApprovalTests(unittest.TestCase):
    def test_record_increments_counter_and_logs(self) -> None:
        logger = MagicMock(spec=ActivityLogger)
        engine = PlanEngine(activity_logger=logger)
        interpretation = _make_interpretation("generate_module")
        engine.record_plan_approval(interpretation)
        engine.record_plan_approval(interpretation)
        self.assertEqual(engine.approval_counts["generate_module"], 2)
        self.assertEqual(logger.info.call_count, 2)

    def test_approval_counts_is_independent_copy(self) -> None:
        engine = PlanEngine(activity_logger=MagicMock(spec=ActivityLogger))
        engine.record_plan_approval(_make_interpretation("refactor_global"))
        counts = engine.approval_counts
        counts["refactor_global"] = 999
        self.assertEqual(engine.approval_counts["refactor_global"], 1)


if __name__ == "__main__":
    unittest.main()
