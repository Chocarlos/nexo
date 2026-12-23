from __future__ import annotations

import unittest

from nexo.contracts import TaskRuntimeState
from nexo.pipeline_types import (
    BFSResult,
    ExecutionResult,
    GatheredFile,
    PipelineInterpretation,
    PipelinePlan,
    PipelineRun,
)


def _minimal_interpretation(kind: str = "general") -> PipelineInterpretation:
    return PipelineInterpretation(
        raw_query="test query",
        effective_query="test query",
        kind=kind,
        target_paths=("app.py",),
        reference_paths=(),
        output_paths=(),
        expects_patch=False,
    )


def _minimal_plan() -> PipelinePlan:
    return PipelinePlan(
        steps=("gather", "execute"),
        read_targets=("app.py",),
        subtasks=(),
        response_contract="respond with analysis",
        should_validate=True,
    )


def _minimal_run(**kwargs) -> PipelineRun:
    defaults = {
        "interpretation": _minimal_interpretation(),
        "plan": _minimal_plan(),
        "gathered_files": (),
        "gathered_context": "",
    }
    defaults.update(kwargs)
    return PipelineRun(**defaults)


class TestPipelineInterpretation(unittest.TestCase):
    def test_is_frozen(self) -> None:
        interp = _minimal_interpretation()
        with self.assertRaises((AttributeError, TypeError)):
            interp.kind = "other"  # type: ignore[misc]

    def test_fields_accessible(self) -> None:
        interp = _minimal_interpretation("debug_fix")
        self.assertEqual(interp.kind, "debug_fix")
        self.assertEqual(interp.target_paths, ("app.py",))
        self.assertFalse(interp.expects_patch)


class TestPipelinePlan(unittest.TestCase):
    def test_is_frozen(self) -> None:
        plan = _minimal_plan()
        with self.assertRaises((AttributeError, TypeError)):
            plan.should_validate = False  # type: ignore[misc]

    def test_needs_deep_analysis_defaults_false(self) -> None:
        plan = _minimal_plan()
        self.assertFalse(plan.needs_deep_analysis)

    def test_needs_deep_analysis_can_be_set(self) -> None:
        plan = PipelinePlan(
            steps=(),
            read_targets=(),
            subtasks=(),
            response_contract="",
            should_validate=False,
            needs_deep_analysis=True,
        )
        self.assertTrue(plan.needs_deep_analysis)


class TestGatheredFile(unittest.TestCase):
    def test_is_frozen(self) -> None:
        gf = GatheredFile(path="app.py", content="x = 1")
        with self.assertRaises((AttributeError, TypeError)):
            gf.content = "other"  # type: ignore[misc]

    def test_path_and_content_accessible(self) -> None:
        gf = GatheredFile(path="core.py", content="class Foo: pass")
        self.assertEqual(gf.path, "core.py")
        self.assertEqual(gf.content, "class Foo: pass")


class TestPipelineRunReasoningPhaseSummary(unittest.TestCase):
    def test_includes_kind_and_query(self) -> None:
        run = _minimal_run(interpretation=_minimal_interpretation("generate_module"))
        summary = run.reasoning_phase_summary()
        self.assertIn("generate_module", summary)
        self.assertIn("test query", summary)

    def test_includes_archivos_leidos(self) -> None:
        run = _minimal_run(gathered_files=(GatheredFile("app.py", ""),))
        summary = run.reasoning_phase_summary()
        self.assertIn("Archivos leidos", summary)

    def test_no_expanded_reads_shows_placeholder(self) -> None:
        run = _minimal_run()
        summary = run.reasoning_phase_summary()
        self.assertIn("sin lecturas expandidas", summary)

    def test_files_per_depth_included(self) -> None:
        run = _minimal_run(files_per_depth=(("app.py", "core.py"),))
        summary = run.reasoning_phase_summary()
        self.assertIn("nivel 0", summary)

    def test_execution_notes_included(self) -> None:
        run = _minimal_run(execution_notes=("nota 1", "nota 2"))
        summary = run.reasoning_phase_summary()
        self.assertIn("nota 1", summary)

    def test_long_summary_truncated_at_2400(self) -> None:
        long_notes = tuple(f"nota larga numero {i} con contenido adicional" for i in range(50))
        run = _minimal_run(execution_notes=long_notes)
        summary = run.reasoning_phase_summary()
        self.assertLessEqual(len(summary), 2450)
        if len(summary) >= 2400:
            self.assertIn("[reasoning_phase truncado]", summary)

    def test_loop_iteration_shown(self) -> None:
        task_state = TaskRuntimeState(status="running", current_step="execute", loop_iteration=3)
        run = _minimal_run(task_state=task_state)
        summary = run.reasoning_phase_summary()
        self.assertIn("3", summary)

    def test_strategy_summary_shown(self) -> None:
        run = _minimal_run(strategy_summary="expandir dependencias por riesgo alto")
        summary = run.reasoning_phase_summary()
        self.assertIn("expandir dependencias por riesgo alto", summary)

    def test_no_strategy_shows_placeholder(self) -> None:
        run = _minimal_run(strategy_summary="")
        summary = run.reasoning_phase_summary()
        self.assertIn("sin estrategia dinamica adicional", summary)

    def test_long_execution_notes_shows_omission_marker(self) -> None:
        notes = tuple(f"nota_{i}" for i in range(10))
        run = _minimal_run(execution_notes=notes)
        summary = run.reasoning_phase_summary()
        self.assertIn("omitida(s)", summary)


class TestBFSResultToExecutionResult(unittest.TestCase):
    def test_converts_all_fields(self) -> None:
        bfs = BFSResult(
            gathered=(GatheredFile("a.py", ""),),
            executed_read_targets=("a.py",),
            execution_notes=("note",),
            iterations=2,
            strategy_summary="estrategia x",
            progress_updates=(),
            deep_analysis_context="analisis",
            dependency_depth_reached=1,
            files_per_depth=(("a.py",),),
        )
        result = bfs.to_execution_result()
        self.assertIsInstance(result, ExecutionResult)
        self.assertEqual(result.gathered, bfs.gathered)
        self.assertEqual(result.executed_read_targets, bfs.executed_read_targets)
        self.assertEqual(result.execution_notes, bfs.execution_notes)
        self.assertEqual(result.iterations, bfs.iterations)
        self.assertEqual(result.strategy_summary, bfs.strategy_summary)
        self.assertEqual(result.deep_analysis_context, bfs.deep_analysis_context)
        self.assertEqual(result.dependency_depth_reached, bfs.dependency_depth_reached)
        self.assertEqual(result.files_per_depth, bfs.files_per_depth)


class TestPipelineRunDefaults(unittest.TestCase):
    def test_strategy_decision_defaults_to_none(self) -> None:
        run = _minimal_run()
        self.assertIsNone(run.strategy_decision)

    def test_executed_read_targets_defaults_empty(self) -> None:
        run = _minimal_run()
        self.assertEqual(run.executed_read_targets, ())

    def test_pending_plan_defaults_to_none(self) -> None:
        run = _minimal_run()
        self.assertIsNone(run.pending_plan)

    def test_deep_analysis_context_defaults_empty(self) -> None:
        run = _minimal_run()
        self.assertEqual(run.deep_analysis_context, "")


if __name__ == "__main__":
    unittest.main()
