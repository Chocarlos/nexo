from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.context_drift import ContextDriftDetector
from nexo.inventory import ProjectInventory
from nexo.pipeline import AgentPipeline, PipelineInterpretation, PipelinePlan
from nexo.project_context import ProjectContextManager


class ContextDriftTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"context-drift-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=4000,
        )
        self.inventory.refresh()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_register_and_check_drift_returns_modified_file(self) -> None:
        detector = ContextDriftDetector(self.context)
        detector.register(("example.py",))

        (self.root / "example.py").write_text("VALUE = 2\n", encoding="utf-8")

        self.assertEqual(detector.check_drift(), ("example.py",))

    def test_pipeline_invalidates_cached_reads_for_paths(self) -> None:
        detector = ContextDriftDetector(self.context)
        pipeline = AgentPipeline(
            project_context=self.context,
            inventory=self.inventory,
            activity_logger=ActivityLogger(self.context.profile.log_file),
            context_drift=detector,
        )
        first = pipeline._read_targets(("example.py",), max_file_chars=1000)
        self.assertEqual(first[0].content, "VALUE = 1\n")
        self.assertTrue(pipeline._read_cache)

        removed = pipeline.invalidate_cache(("example.py",))

        self.assertEqual(removed, ("example.py",))
        self.assertFalse(pipeline._read_cache)

    def test_pipeline_rereads_drifted_file_during_execute(self) -> None:
        detector = ContextDriftDetector(self.context)
        pipeline = AgentPipeline(
            project_context=self.context,
            inventory=self.inventory,
            activity_logger=ActivityLogger(self.context.profile.log_file),
            context_drift=detector,
        )
        plan = PipelinePlan(
            steps=("gather", "execute"),
            read_targets=("example.py",),
            subtasks=(),
            response_contract="",
            should_validate=False,
        )
        interpretation = PipelineInterpretation(
            raw_query="lee example.py",
            effective_query="lee example.py",
            kind="general",
            target_paths=("example.py",),
            reference_paths=(),
            output_paths=(),
            expects_patch=False,
        )
        gathered = pipeline.gather(plan, max_file_chars=1000)
        self.assertEqual(gathered[0].content, "VALUE = 1\n")

        (self.root / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
        result = pipeline.execute(
            interpretation,
            plan,
            gathered,
            max_file_chars=1000,
            max_iterations=0,
            max_depth=0,
        )

        self.assertEqual(result.gathered[0].content, "VALUE = 2\n")


if __name__ == "__main__":
    unittest.main()
