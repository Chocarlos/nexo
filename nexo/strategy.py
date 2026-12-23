from __future__ import annotations

from typing import TYPE_CHECKING

from nexo.contracts import ReasoningEffort, StrategyDecision, effort_to_budget
from nexo.learning import LearningProfile

if TYPE_CHECKING:
    from nexo.pipeline_types import PipelineInterpretation
    from nexo.router import RouteDecision


class StrategySelector:
    def select(
        self,
        interpretation: PipelineInterpretation,
        route: RouteDecision,
        profile: LearningProfile,
    ) -> StrategyDecision:
        risk_paths = self._risk_paths(interpretation, profile)
        regression_paths = self._regression_paths(interpretation, profile)
        response_style = self._response_style(interpretation, profile, route.reasoning_effort)
        preferred_model_alias = self._preferred_model_alias(interpretation, route, profile, risk_paths)
        budget = effort_to_budget(route.reasoning_effort)
        max_loop_iterations = budget.max_loop_iterations
        expand_dependencies_immediately = (
            profile.prefer_dependencies_early
            or interpretation.kind in {"debug_fix", "code_edit"}
            or bool(risk_paths)
            or bool(regression_paths)
        )
        load_related_tests = (
            interpretation.kind in {"debug_fix", "code_edit", "review"} or bool(risk_paths) or bool(regression_paths)
        )
        return StrategyDecision(
            expand_dependencies_immediately=expand_dependencies_immediately,
            load_related_tests=load_related_tests,
            preferred_model_alias=preferred_model_alias,
            max_loop_iterations=max_loop_iterations,
            response_style=response_style,
            risk_paths=risk_paths,
            reasoning_effort=route.reasoning_effort,
            conditional_dependency_depth=budget.conditional_dependency_depth,
            max_evidence_items=budget.max_evidence_items,
            prepass_actions=budget.prepass_actions,
            requires_hypothesis_pass=budget.requires_hypothesis_pass,
            requires_adversarial_review=budget.requires_adversarial_review,
            requires_completion_checklist=budget.requires_completion_checklist,
            requires_test_mapping=budget.requires_test_mapping,
            allow_multi_window_context=budget.allow_multi_window_context,
            early_stop_confidence=budget.early_stop_confidence,
        )

    @staticmethod
    def _response_style(
        interpretation: PipelineInterpretation,
        profile: LearningProfile,
        reasoning_effort: ReasoningEffort,
    ) -> str:
        if interpretation.expects_patch and profile.prefer_applicable_diffs:
            return "diff_first"
        if reasoning_effort in {ReasoningEffort.NONE, ReasoningEffort.LOW}:
            return "compact"
        if profile.prefer_compact_responses:
            return "compact"
        return "explain_first"

    @staticmethod
    def _preferred_model_alias(
        interpretation: PipelineInterpretation,
        route: RouteDecision,
        profile: LearningProfile,
        risk_paths: tuple[str, ...],
    ) -> str:
        if route.prefer_cloud_fallback:
            return route.model_alias
        if interpretation.kind in {"debug_fix", "generate_module"}:
            return "local_default"
        if risk_paths and profile.dominant_task_type in {"debug_fix", "fix_request", "stack_trace_o_error"}:
            return "local_default"
        return route.model_alias

    @staticmethod
    def _risk_paths(interpretation: PipelineInterpretation, profile: LearningProfile) -> tuple[str, ...]:
        if not profile.module_risk_scores:
            return ()
        hints = {
            *interpretation.target_paths,
            *interpretation.reference_paths,
            *interpretation.output_paths,
        }
        matched: list[str] = []
        for path, score in sorted(profile.module_risk_scores.items(), key=lambda item: (-item[1], item[0])):
            if score <= 0:
                continue
            if hints and not any(path == hint or path.endswith(f"/{hint}") or hint.endswith(path) for hint in hints):
                continue
            matched.append(path)
            if len(matched) >= 3:
                break
        if matched:
            return tuple(matched)
        return tuple(
            path
            for path, score in sorted(profile.module_risk_scores.items(), key=lambda item: (-item[1], item[0]))[:2]
            if score >= 0.5
        )

    @staticmethod
    def _regression_paths(interpretation: PipelineInterpretation, profile: LearningProfile) -> tuple[str, ...]:
        regression_map = profile.regression_flag_map
        if not regression_map:
            return ()
        hints = {
            *interpretation.target_paths,
            *interpretation.reference_paths,
            *interpretation.output_paths,
        }
        matched: list[str] = []
        for path, count in sorted(regression_map.items(), key=lambda item: (-item[1], item[0])):
            if count <= 0:
                continue
            if hints and not any(path == hint or path.endswith(f"/{hint}") or hint.endswith(path) for hint in hints):
                continue
            matched.append(path)
            if len(matched) >= 3:
                break
        return tuple(matched)
