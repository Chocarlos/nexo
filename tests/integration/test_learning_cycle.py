from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine, LearningProfile
from nexo.pipeline import AgentPipeline
from nexo.project_context import ProjectContextManager
from nexo.router import TaskRouter
from nexo.strategy import StrategySelector


class LearningCycleIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"learning-cycle-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "memory.py").write_text("def cache():\n    return {}\n", encoding="utf-8")
        (self.root / "nexo" / "router.py").write_text(
            "from nexo.memory import cache\n\ndef route():\n    return cache()\n",
            encoding="utf-8",
        )
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "tests" / "test_router.py").write_text(
            "from nexo.router import route\n\ndef test_route():\n    assert route() == {}\n",
            encoding="utf-8",
        )
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        self.inventory.refresh()
        self.pipeline = AgentPipeline(
            project_context=self.context,
            inventory=self.inventory,
            activity_logger=ActivityLogger(self.context.profile.log_file),
        )
        self.learning = LearningEngine(project_context=self.context, inventory=self.inventory)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_learning_profile_changes_strategy_and_pipeline_execution(self) -> None:
        learned_profile = self.learning.build_profile(
            reflection_rows=[
                {"route_reason": "fix_request", "optimization": "Cargar dependencias al inicio."},
                {"route_reason": "fix_request", "optimization": "Cargar dependencias al inicio."},
            ],
            memory_rows=[
                {"user": "quiero patch aplicable"},
                {"user": "quiero diff aplicable"},
            ],
            workflow_rows=[
                {
                    "pipeline_kind": "debug_fix",
                    "route_reason": "fix_request",
                    "model_alias": "cloud_fallback",
                    "prompt_tokens": 340,
                    "selected_paths": ["nexo/router.py"],
                    "workflow_nodes": ["router", "gather", "call_model", "validate", "self_revision"],
                    "validation_status": "REVISE",
                    "validation_issues": ["nexo/router.py concentro errores recientes"],
                    "runtime_task_state": {"status": "rolled_back", "read_paths": ["nexo/router.py"]},
                }
            ],
        )

        default_profile = LearningProfile.empty()
        query = ("arregla el modulo router y explica el impacto " * 25).strip()
        router = TaskRouter()
        route_without_learning = router.route(
            query,
            current_mode="programacion",
            deep_analysis_enabled=True,
            profile=default_profile,
        )
        route_with_learning = router.route(
            query,
            current_mode="programacion",
            deep_analysis_enabled=True,
            profile=learned_profile,
        )

        interpretation = self.pipeline.interpret(query, route_with_learning, "depuracion")
        selector = StrategySelector()
        default_strategy = selector.select(interpretation, route_without_learning, default_profile)
        learned_strategy = selector.select(interpretation, route_with_learning, learned_profile)
        run = self.pipeline.run(
            user_input=query,
            route=route_with_learning,
            effective_mode="depuracion",
            max_file_chars=4000,
            strategy=learned_strategy,
        )

        self.assertFalse(route_without_learning.prefer_cloud_fallback)
        self.assertTrue(route_with_learning.prefer_cloud_fallback)
        self.assertNotEqual(default_strategy.risk_paths, learned_strategy.risk_paths)
        self.assertEqual(run.strategy_decision, learned_strategy)
        self.assertIn("nexo/router.py", run.plan.read_targets)
        self.assertIn("nexo/router.py", run.strategy_decision.risk_paths)
        self.assertIn("riesgo historico", run.strategy_summary)


if __name__ == "__main__":
    unittest.main()
