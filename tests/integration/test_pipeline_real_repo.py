from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.pipeline import AgentPipeline
from nexo.project_context import ProjectContextManager
from nexo.retrieval import RetrievalEngine
from nexo.router import RouteDecision


class PipelineRealRepoIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        fixture = workspace_root / "tests" / "fixtures" / "sample_repo"
        self.root = workspace_root / ".test_tmp" / f"sample-repo-{uuid4().hex}"
        shutil.copytree(fixture, self.root)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=12000,
        )
        self.inventory.refresh()
        self.pipeline = AgentPipeline(
            project_context=self.context,
            inventory=self.inventory,
            activity_logger=ActivityLogger(self.context.profile.log_file),
            deep_analysis_timeout_seconds=0,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_query_about_router_recovers_router_file(self) -> None:
        package = RetrievalEngine(self.inventory).assemble(
            query="donde esta el router de la app",
            mode="programacion",
            active_context="",
            max_chunks=4,
            max_chars=6000,
            max_tokens=1600,
        )

        self.assertIn("app/router.py", package.selected_paths)

    def test_debug_storage_expands_dependencies_and_related_tests(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )

        run = self.pipeline.run(
            user_input="debug app/storage.py porque falla el estado",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
        )

        gathered_paths = {item.path for item in run.gathered_files}
        self.assertIn("app/storage.py", run.plan.read_targets)
        self.assertIn("app/config.py", gathered_paths)
        self.assertIn("tests/test_storage.py", run.executed_read_targets)

    def test_gitignore_excludes_secret_env_from_inventory(self) -> None:
        report = self.inventory.build_inventory_report()
        paths = {entry.path for entry in self.inventory.snapshot.files}

        self.assertNotIn("secret.env", paths)
        self.assertNotIn("secret.env", report)

    def test_bfs_respects_max_depth_and_max_files(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        interpretation = self.pipeline.interpret("debug app/router.py", route, "depuracion")
        plan = self.pipeline.plan(interpretation, route, "depuracion", deep_analysis_enabled=False)
        plan = plan.__class__(
            steps=plan.steps,
            read_targets=("app/router.py",),
            subtasks=plan.subtasks,
            response_contract=plan.response_contract,
            should_validate=plan.should_validate,
            needs_deep_analysis=False,
        )
        gathered = self.pipeline.gather(plan, max_file_chars=4000)

        result = self.pipeline.execute(
            interpretation,
            plan,
            gathered,
            max_file_chars=4000,
            max_iterations=5,
            max_depth=1,
            max_files=2,
        )

        self.assertLessEqual(result.dependency_depth_reached, 1)
        self.assertLessEqual(len(result.gathered), 2)


if __name__ == "__main__":
    unittest.main()
