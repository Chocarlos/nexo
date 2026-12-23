from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine, LearningProfile
from nexo.models import ModelProfile, ModelRegistry
from nexo.project_context import ProjectContextManager
from nexo.router import TaskRouter


class LearningEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"learning-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
        (self.root / "nexo" / "router.py").write_text(
            "from nexo.storage import load\n\ndef route():\n    return load()\n",
            encoding="utf-8",
        )
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        self.inventory.refresh()
        self.learning = LearningEngine(project_context=self.context, inventory=self.inventory)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_build_profile_derives_operational_preferences_and_risk_scores(self) -> None:
        profile = self.learning.build_profile(
            reflection_rows=[
                {
                    "route_reason": "fix_request",
                    "optimization": "Aumentar o reajustar chunks si faltan archivos clave.",
                    "ignored_signal": "No se recuperaron archivos relevantes.",
                    "assumption": "La consulta pudo resolverse con contexto local.",
                },
                {
                    "route_reason": "fix_request",
                    "optimization": "Aumentar o reajustar chunks si faltan archivos clave.",
                    "ignored_signal": "No se recuperaron archivos relevantes.",
                    "assumption": "La consulta pudo resolverse con contexto local.",
                },
            ],
            memory_rows=[
                {"user": "quiero diff aplicable"},
                {"user": "prefiero patch con diff"},
                {"user": "respuesta breve por favor"},
                {"user": "se breve y conciso"},
            ],
            workflow_rows=[
                {
                    "pipeline_kind": "debug_fix",
                    "route_reason": "fix_request",
                    "model_alias": "cloud_fallback",
                    "prompt_tokens": 320,
                    "selected_paths": ["nexo/router.py"],
                    "pipeline_read_targets": ["nexo/router.py", "nexo/storage.py"],
                    "workflow_nodes": ["router", "gather", "call_model", "validate", "self_revision"],
                    "validation_status": "REVISE",
                    "validation_issues": ["Import roto en nexo/router.py"],
                    "runtime_task_state": {"status": "rolled_back", "read_paths": ["nexo/router.py"]},
                }
            ],
        )

        self.assertTrue(profile.prefer_dependencies_early)
        self.assertTrue(profile.prefer_cloud_for_tasks)
        self.assertTrue(profile.prefer_compact_responses)
        self.assertTrue(profile.prefer_applicable_diffs)
        self.assertEqual(profile.dominant_task_type, "fix_request")
        self.assertIsNotNone(profile.cloud_threshold_override)
        self.assertGreater(profile.module_risk_scores.get("nexo/router.py", 0.0), 0.0)
        self.assertIn("debug", profile.intent_weight_override_map)
        self.assertTrue(profile.intent_weight_override_map["debug"])
        self.assertTrue(profile.raw_pattern_lines)

    def test_build_profile_detects_repair_to_fail_regressions(self) -> None:
        profile = self.learning.build_profile(
            reflection_rows=[],
            memory_rows=[],
            workflow_rows=[
                {
                    "turn": 1,
                    "selected_paths": ["nexo/router.py"],
                    "validation_status": "PASS",
                    "validation_issues": [],
                },
                {
                    "turn": 2,
                    "selected_paths": ["nexo/router.py"],
                    "validation_status": "REVISE",
                    "validation_issues": ["Fallo regresivo en nexo/router.py"],
                },
                {
                    "turn": 3,
                    "selected_paths": ["nexo/router.py"],
                    "validation_status": "PASS",
                    "validation_issues": [],
                },
                {
                    "turn": 4,
                    "selected_paths": ["nexo/router.py"],
                    "validation_status": "REVISE",
                    "validation_issues": ["Nuevo fallo en nexo/router.py"],
                },
            ],
        )

        self.assertEqual(profile.regression_flag_map.get("nexo/router.py"), 2)
        rendered = self.learning.render_learning_context(profile)
        self.assertIn("Advertencia de regresion", rendered)
        self.assertIn("nexo/router.py", rendered)

    def test_learning_cloud_preference_respects_local_first_policy(self) -> None:
        base = LearningProfile.empty()
        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3"),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(provider="openai_compatible", model="gpt-4.1-mini"),
        )
        profile = LearningProfile(
            cloud_threshold_override=base.cloud_threshold_override,
            prefer_dependencies_early=base.prefer_dependencies_early,
            prefer_compact_responses=base.prefer_compact_responses,
            prefer_applicable_diffs=base.prefer_applicable_diffs,
            dominant_task_type=base.dominant_task_type,
            module_risk_scores=base.module_risk_scores,
            raw_pattern_lines=base.raw_pattern_lines,
            regression_flags=base.regression_flags,
            prefer_cloud_for_tasks=True,
            intent_weight_overrides=base.intent_weight_overrides,
        )

        route = TaskRouter(model_registry=registry).route(
            "explica este modulo",
            current_mode="programacion",
            deep_analysis_enabled=False,
            profile=profile,
        )

        self.assertFalse(route.prefer_cloud_fallback)


if __name__ == "__main__":
    unittest.main()
