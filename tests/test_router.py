from __future__ import annotations

import hashlib
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.contracts import ReasoningEffort
from nexo.learning import LearningProfile
from nexo.models import ModelProfile, ModelRegistry
from nexo.project_context import ProjectContextManager
from nexo.router import TaskRouter


class RouterTests(unittest.TestCase):
    def test_error_query_forces_debug_mode(self) -> None:
        route = TaskRouter().route(
            "Traceback: ModuleNotFoundError: requests",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )
        self.assertEqual(route.mode_override, "depuracion")
        self.assertTrue(route.deep_analysis)
        self.assertEqual(route.reasoning_effort, ReasoningEffort.HIGH)

    def test_fix_request_forces_debug_workflow(self) -> None:
        route = TaskRouter().route(
            "arregla este bug en el modulo de login",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )
        self.assertEqual(route.mode_override, "depuracion")
        self.assertEqual(route.reason, "fix_request")
        self.assertTrue(route.deep_analysis)
        self.assertEqual(route.reasoning_effort, ReasoningEffort.HIGH)

    def test_large_query_marks_cloud_fallback_preference(self) -> None:
        route = TaskRouter().route(
            "analiza todo el repo y compara enfoques\n" * 25,
            current_mode="programacion",
            deep_analysis_enabled=True,
        )

        self.assertTrue(route.prefer_cloud_fallback)
        self.assertEqual(route.model_alias, "local_default")
        self.assertEqual(route.reasoning_effort, ReasoningEffort.XHIGH)

    def test_router_uses_model_metadata_for_cloud_preference(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3", max_context_tokens=8192),
            local_fast=ModelProfile(
                provider="ollama",
                model="llama3",
                max_context_tokens=2048,
                prefer_cloud_for_tasks=("busqueda_codigo",),
            ),
            cloud_fallback=ModelProfile(provider="openai_compatible", model="gpt-4.1-mini"),
        )

        route = TaskRouter(model_registry=registry).route(
            "donde esta el modulo router",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )

        self.assertTrue(route.prefer_cloud_fallback)
        self.assertEqual(route.reason, "busqueda_codigo")
        self.assertEqual(route.reasoning_effort, ReasoningEffort.MEDIUM)

    def test_router_escalates_change_requests_with_deep_investigation_signals(self) -> None:
        route = TaskRouter().route(
            "corrige agent_runtime.py sin romper nada y deja impecable la arquitectura",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )

        self.assertEqual(route.reason, "fix_request")
        self.assertEqual(route.reasoning_effort, ReasoningEffort.XHIGH)

    def test_router_does_not_escalate_single_weak_core_marker(self) -> None:
        route = TaskRouter().route(
            "donde esta el modulo router",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )

        self.assertEqual(route.reason, "busqueda_codigo")
        self.assertEqual(route.reasoning_effort, ReasoningEffort.MEDIUM)

    def test_router_escalates_structural_runtime_query_to_xhigh(self) -> None:
        route = TaskRouter().route(
            "quiero entender toda la arquitectura del runtime y response_cycle sin romper nada",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )

        self.assertEqual(route.reason, "analisis_estructural")
        self.assertEqual(route.reasoning_effort, ReasoningEffort.XHIGH)

    def test_learning_profile_prefer_cloud_is_respected(self) -> None:
        profile = LearningProfile.empty()
        profile = LearningProfile(
            cloud_threshold_override=profile.cloud_threshold_override,
            prefer_dependencies_early=profile.prefer_dependencies_early,
            prefer_compact_responses=profile.prefer_compact_responses,
            prefer_applicable_diffs=profile.prefer_applicable_diffs,
            dominant_task_type=profile.dominant_task_type,
            module_risk_scores=profile.module_risk_scores,
            raw_pattern_lines=profile.raw_pattern_lines,
            prefer_cloud_for_tasks=True,
        )
        route = TaskRouter().route(
            "explica este modulo",
            current_mode="programacion",
            deep_analysis_enabled=False,
            profile=profile,
        )

        self.assertTrue(route.prefer_cloud_fallback)

    def test_learning_profile_no_preference_uses_model_capacity(self) -> None:
        route = TaskRouter().route(
            "explica este modulo",
            current_mode="programacion",
            deep_analysis_enabled=False,
            profile=LearningProfile.empty(),
        )

        self.assertFalse(route.prefer_cloud_fallback)
        self.assertEqual(route.reasoning_effort, ReasoningEffort.MEDIUM)

    def test_deterministic_response_uses_none_effort(self) -> None:
        route = TaskRouter().route(
            "cual es el entrypoint del proyecto",
            current_mode="programacion",
            deep_analysis_enabled=False,
        )

        self.assertEqual(route.reasoning_effort, ReasoningEffort.NONE)

    def test_short_general_query_uses_low_effort_without_retrieval(self) -> None:
        route = TaskRouter().route(
            "explica rapido que hace este proyecto",
            current_mode="programacion",
            deep_analysis_enabled=False,
        )

        self.assertEqual(route.reasoning_effort, ReasoningEffort.LOW)
        self.assertFalse(route.requires_retrieval)

    def test_manual_effort_override_is_respected(self) -> None:
        route = TaskRouter().route(
            "explica este modulo",
            current_mode="programacion",
            deep_analysis_enabled=False,
            manual_reasoning_effort=ReasoningEffort.XHIGH,
        )

        self.assertEqual(route.reasoning_effort, ReasoningEffort.XHIGH)

    def test_project_id_uses_md5_of_absolute_root(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        root = workspace_root / ".test_tmp" / f"router-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        (root / ".git").mkdir(parents=True, exist_ok=True)
        try:
            context = ProjectContextManager(root, ".chatbot_data")
            expected = hashlib.md5(str(root.absolute()).encode("utf-8")).hexdigest()
            self.assertEqual(context.profile.project_id, expected)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_review_query_routes_to_revision_tecnica_with_local_fast(self) -> None:
        route = TaskRouter().route(
            "haz una revision del modulo de autenticacion",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )
        self.assertEqual(route.reason, "revision_tecnica")
        self.assertEqual(route.model_alias, "local_fast")
        self.assertEqual(route.mode_override, "revision")
        self.assertTrue(route.requires_retrieval)
        self.assertFalse(route.deep_analysis)

    def test_review_keyword_routes_to_revision_not_analysis(self) -> None:
        route = TaskRouter().route(
            "review this code",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )
        self.assertEqual(route.reason, "revision_tecnica")
        self.assertNotEqual(route.reason, "analisis_estructural")

    def test_arquitectura_query_still_routes_to_analisis_estructural(self) -> None:
        route = TaskRouter().route(
            "quiero entender la arquitectura completa y como se relacionan todos los modulos del proyecto",
            current_mode="programacion",
            deep_analysis_enabled=True,
        )
        self.assertEqual(route.reason, "analisis_estructural")


if __name__ == "__main__":
    unittest.main()
