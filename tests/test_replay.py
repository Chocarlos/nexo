from __future__ import annotations

import unittest

from nexo.contracts import TaskRuntimeState
from nexo.pipeline import PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.replay import TaskReplayEngine
from nexo.validator import ValidationResult


class TaskReplayEngineTests(unittest.TestCase):
    def _run(self) -> PipelineRun:
        return PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="corrige example.py",
                effective_query="corrige example.py",
                kind="debug_fix",
                target_paths=("example.py",),
                reference_paths=(),
                output_paths=(),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("interpret", "plan"),
                read_targets=("example.py",),
                subtasks=(),
                response_contract="patch",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="[example.py]\nVALUE = 1",
            task_state=TaskRuntimeState(status="rolled_back", current_step="post_patch", loop_iteration=1),
        )

    def test_store_and_build_retry_prompt(self) -> None:
        replay = TaskReplayEngine()
        replay.store(self._run(), ValidationResult(status="REVISE", issues=("AssertionError: boom",)))

        prompt = replay.build_retry_prompt("inténtalo de nuevo")

        self.assertIsNotNone(prompt)
        self.assertIn("AssertionError: boom", prompt or "")
        self.assertIn("Cambia la estrategia", prompt or "")
        self.assertIn("corrige example.py", prompt or "")

    def test_retry_trigger_without_record_returns_none(self) -> None:
        replay = TaskReplayEngine()

        self.assertIsNone(replay.build_retry_prompt("reintenta"))


if __name__ == "__main__":
    unittest.main()
