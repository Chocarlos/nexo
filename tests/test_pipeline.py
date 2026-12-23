from __future__ import annotations

import shutil
import unittest
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.contracts import ReasoningEffort, StrategyDecision
from nexo.inventory import ProjectInventory
from nexo.learning import LearningProfile
from nexo.pipeline import AgentPipeline
from nexo.pipeline_types import GatheredFile, PipelineInterpretation
from nexo.project_context import ProjectContextManager
from nexo.router import RouteDecision


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"pipeline-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "memory.py").write_text("def cache():\n    return {}\n", encoding="utf-8")
        (self.root / "nexo" / "storage.py").write_text(
            "def load_storage():\n    return {'backend': 'memory'}\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "router.py").write_text(
            "from nexo.memory import cache\n\ndef route():\n    return cache()\n",
            encoding="utf-8",
        )
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "tests" / "test_router.py").write_text(
            "from nexo.router import route\n\ndef test_route():\n    assert route() == {}\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_storage.py").write_text(
            "from nexo.storage import load_storage\n\n"
            "def test_storage():\n"
            "    assert load_storage()['backend'] == 'memory'\n",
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

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_generate_command_builds_generation_plan(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        run = self.pipeline.run(
            user_input="/generate crea un modulo cache.py similar a storage.py",
            route=route,
            effective_mode="programacion",
            max_file_chars=4000,
        )

        self.assertEqual(run.interpretation.kind, "generate_module")
        self.assertIn("cache.py", run.interpretation.output_paths)
        self.assertIn("storage.py", run.plan.read_targets)
        self.assertTrue(run.plan.should_validate)
        self.assertIn("path=", run.plan.response_contract)

    def test_generate_module_prioritizes_same_package_and_related_tests(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        run = self.pipeline.run(
            user_input="/generate crea un modulo nexo/cache.py similar a nexo/storage.py",
            route=route,
            effective_mode="programacion",
            max_file_chars=4000,
        )

        self.assertIn("nexo/storage.py", run.plan.read_targets)
        self.assertIn("tests/test_storage.py", run.executed_read_targets)
        self.assertIn("tests vecinos", run.strategy_summary)

    def test_load_related_tests_helper_resolves_existing_tests(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        interpretation = self.pipeline.interpret("arregla nexo/router.py", route, "depuracion")
        plan = self.pipeline.plan(interpretation, route, "depuracion")
        gathered = self.pipeline.gather(plan, max_file_chars=4000)

        related = self.pipeline._load_related_tests(interpretation, gathered, exclude=set())

        self.assertIn("tests/test_router.py", related)

    def test_run_uses_supplied_interpretation(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        interpretation = PipelineInterpretation(
            raw_query="agent query",
            effective_query="arregla nexo/router.py",
            kind="debug_fix",
            target_paths=("nexo/router.py",),
            reference_paths=(),
            output_paths=(),
            expects_patch=True,
        )

        run = self.pipeline.run(
            user_input="texto original sin rutas",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
            interpretation=interpretation,
        )

        self.assertIs(run.interpretation, interpretation)
        self.assertIn("nexo/router.py", run.plan.read_targets)

    def test_pipeline_resolves_module_name_without_extension(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="busqueda_codigo",
        )

        run = self.pipeline.run(
            user_input="revisa el modulo router",
            route=route,
            effective_mode="programacion",
            max_file_chars=4000,
        )

        self.assertIn("nexo/router.py", run.plan.read_targets)
        self.assertTrue(any(item.path == "nexo/router.py" for item in run.gathered_files))

    def test_pipeline_execute_expands_local_dependencies(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
        )

        run = self.pipeline.run(
            user_input="arregla el modulo router",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
        )

        self.assertIn("nexo/router.py", run.plan.read_targets)
        self.assertIn("nexo/memory.py", run.executed_read_targets)
        self.assertTrue(any("dependencias locales" in note.lower() for note in run.execution_notes))
        self.assertIn("tests/test_router.py", run.executed_read_targets)
        self.assertIn("tests vecinos", run.strategy_summary)
        self.assertGreaterEqual(run.task_state.loop_iteration, 1)
        self.assertEqual(run.task_state.current_step, "respond")
        self.assertTrue(run.progress_updates)
        self.assertTrue(any(item.stage == "execute" for item in run.progress_updates))
        self.assertTrue(any(item.status == "completed" for item in run.task_state.subtasks))
        self.assertGreaterEqual(run.dependency_depth_reached, 1)
        self.assertTrue(run.files_per_depth)

    def test_pipeline_keeps_explicit_targets_before_risk_paths(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        strategy = StrategyDecision(
            expand_dependencies_immediately=False,
            load_related_tests=False,
            preferred_model_alias="local_default",
            max_loop_iterations=0,
            response_style="explain_first",
            risk_paths=("nexo/storage.py",),
            reasoning_effort=ReasoningEffort.MEDIUM,
        )

        run = self.pipeline.run(
            user_input="arregla nexo/router.py",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
            strategy=strategy,
        )

        self.assertEqual(run.plan.read_targets[0], "nexo/router.py")
        self.assertGreater(run.plan.read_targets.index("nexo/storage.py"), 0)

    def test_pipeline_creates_subtasks_and_dynamic_context(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
        )

        run = self.pipeline.run(
            user_input="arregla el modulo router",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
        )

        self.assertTrue(run.plan.subtasks)
        self.assertTrue(any(item.key == "expand_dependencies" for item in run.plan.subtasks))
        self.assertTrue(run.task_state.dynamic_context)
        self.assertIn("dependencias locales", " ".join(run.task_state.dynamic_context).lower())

    def test_pipeline_reuses_cached_reads_between_runs(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
        )

        with patch.object(
            self.context,
            "read_text_file",
            wraps=self.context.read_text_file,
        ) as mocked_read:
            self.pipeline.run(
                user_input="arregla el modulo router",
                route=route,
                effective_mode="depuracion",
                max_file_chars=4000,
            )
            first_count = mocked_read.call_count
            self.pipeline.run(
                user_input="arregla el modulo router",
                route=route,
                effective_mode="depuracion",
                max_file_chars=4000,
            )

        self.assertGreater(first_count, 0)
        self.assertEqual(mocked_read.call_count, first_count)

    def test_review_pipeline_adds_recent_changes_for_audit_context(self) -> None:
        route = RouteDecision(
            mode_override="revision",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="consulta_general",
        )

        run = self.pipeline.run(
            user_input="haz una review tecnica del modulo router",
            route=route,
            effective_mode="revision",
            max_file_chars=4000,
        )

        self.assertTrue(any("recientemente modificados" in note.lower() for note in run.execution_notes))
        self.assertTrue(run.executed_read_targets)

    def test_risk_surface_is_injected_before_file_content(self) -> None:
        profile = LearningProfile.empty()
        profile.module_risk_scores["nexo/router.py"] = 0.85
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )

        run = self.pipeline.run(
            user_input="arregla nexo/router.py",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
            learning_profile=profile,
        )

        self.assertIn("Superficie de riesgo proactiva", run.gathered_context)
        self.assertLess(
            run.gathered_context.index("Superficie de riesgo proactiva"),
            run.gathered_context.index("Lecturas dirigidas por pipeline"),
        )

    def test_generate_module_deep_analysis_activates_when_enabled(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        run = self.pipeline.run(
            user_input="/generate crea un modulo nexo/cache.py similar a nexo/storage.py",
            route=route,
            effective_mode="programacion",
            max_file_chars=4000,
            deep_analysis_enabled=True,
        )

        self.assertTrue(run.plan.needs_deep_analysis)
        self.assertIn("Analisis estructural automatico", run.gathered_context)
        self.assertTrue(any("analisis estructural automatico" in note.lower() for note in run.execution_notes))

    def test_reasoning_phase_summary_is_deterministic(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
        )

        run = self.pipeline.run(
            user_input="arregla el modulo router",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
        )

        first = run.reasoning_phase_summary()
        second = run.reasoning_phase_summary()

        self.assertEqual(first, second)
        self.assertIn("Interpretacion:", first)
        self.assertIn("Archivos leidos:", first)

    def test_deep_analysis_can_be_disabled_from_state_flag(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        interpretation = self.pipeline.interpret(
            "/generate crea un modulo nexo/cache.py",
            route,
            "programacion",
        )

        plan = self.pipeline.plan(interpretation, route, "programacion", deep_analysis_enabled=False)

        self.assertFalse(plan.needs_deep_analysis)

    def test_complex_generation_returns_pending_plan_before_gather(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        run = self.pipeline.run(
            user_input="crea un módulo de caché con interfaz y tests",
            route=route,
            effective_mode="programacion",
            max_file_chars=4000,
        )

        self.assertIsNotNone(run.pending_plan)
        self.assertEqual(run.gathered_files, ())
        self.assertEqual(run.task_state.status, "awaiting_plan_confirmation")

        snapshot = self.pipeline.runtime_snapshot()

        self.assertEqual(snapshot["plan_approval_counts"].get("generate_module"), 1)

    def test_auto_deep_analysis_timeout_degrades_gracefully(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        executor = unittest.mock.MagicMock()
        future = unittest.mock.MagicMock()
        future.result.side_effect = FutureTimeoutError()
        executor.submit.return_value = future

        with patch("nexo.pipeline.ThreadPoolExecutor", return_value=executor):
            run = self.pipeline.run(
                user_input="/generate crea un modulo nexo/cache.py similar a nexo/storage.py",
                route=route,
                effective_mode="programacion",
                max_file_chars=4000,
            )

        self.assertEqual(run.deep_analysis_context, "")
        self.assertNotIn("Analisis estructural automatico", run.gathered_context)

    def test_auto_deep_analysis_context_does_not_publish_artifact(self) -> None:
        target = self.context.profile.artifacts_dir / "deep_analysis.md"
        target.unlink(missing_ok=True)

        content = self.pipeline._generate_deep_analysis_context(max_file_chars=4000)

        self.assertIn("## Grafo de dependencias locales", content)
        self.assertFalse(target.exists())

    def test_deep_analysis_errors_degrade_safely(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        with patch.object(self.pipeline, "_auto_deep_analysis_context", side_effect=RuntimeError("boom")):
            run = self.pipeline.run(
                user_input="/generate crea un modulo nexo/cache.py similar a nexo/storage.py",
                route=route,
                effective_mode="programacion",
                max_file_chars=4000,
            )

        self.assertEqual(run.deep_analysis_context, "")
        self.assertNotIn("Analisis estructural automatico", run.gathered_context)

    def test_xhigh_pipeline_initializes_ledger_and_hypothesis_pass(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.XHIGH,
        )

        run = self.pipeline.run(
            user_input="arregla nexo/router.py sin romper nada",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
        )

        self.assertIsNotNone(run.evidence_ledger)
        self.assertTrue(run.evidence_ledger.hypotheses)
        self.assertTrue(any(update.stage == "problem_map" for update in run.progress_updates))
        self.assertTrue(any(update.stage == "hypothesis" for update in run.progress_updates))
        self.assertIn("Ledger de evidencia", run.gathered_context)
        self.assertTrue(any("XHIGH:" in item for item in run.task_state.dynamic_context))

    def test_high_pipeline_preserves_previous_contract_without_xhigh_ledger(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.HIGH,
        )

        run = self.pipeline.run(
            user_input="arregla nexo/router.py",
            route=route,
            effective_mode="depuracion",
            max_file_chars=4000,
        )

        self.assertIsNone(run.evidence_ledger)
        self.assertFalse(any(update.stage == "hypothesis" for update in run.progress_updates))

    def test_xhigh_pipeline_enables_conditional_depth_four_when_signals_are_strong(self) -> None:
        interpretation = self.pipeline.interpret(
            "corrige nexo/agent_runtime.py sin romper nada",
            RouteDecision(
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=True,
                deterministic_response=None,
                reason="fix_request",
                reasoning_effort=ReasoningEffort.XHIGH,
            ),
            "depuracion",
        )
        plan = self.pipeline.plan(
            interpretation,
            RouteDecision(
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=False,
                deterministic_response=None,
                reason="fix_request",
                reasoning_effort=ReasoningEffort.XHIGH,
            ),
            "depuracion",
        )
        gathered = (
            GatheredFile(path="nexo/agent_runtime.py", content="runtime"),
            GatheredFile(path="tests/test_agent_runtime.py", content="assert True"),
        )

        def fake_read_targets(raw_targets: tuple[str, ...], *, max_file_chars: int) -> tuple[GatheredFile, ...]:
            return tuple(GatheredFile(path=path, content=f"content {path}") for path in raw_targets)

        with patch.object(
            self.pipeline,
            "_execute_iteration",
            side_effect=[
                (("nexo/validator.py",), (), "iter1"),
                (("nexo/response_cycle.py",), (), "iter2"),
                (("nexo/router.py",), (), "iter3"),
                (("nexo/memory.py",), (), "iter4"),
            ],
        ):
            with patch.object(self.pipeline, "_read_targets", side_effect=fake_read_targets):
                result = self.pipeline.execute(
                    interpretation,
                    plan,
                    gathered,
                    max_file_chars=4000,
                    max_iterations=6,
                    max_depth=3,
                    max_files=24,
                    conditional_max_depth=4,
                )

        self.assertGreaterEqual(result.dependency_depth_reached, 4)
        self.assertTrue(any("profundidad 4" in note.lower() for note in result.execution_notes))
        self.assertIn("nexo/memory.py", result.executed_read_targets)

    def test_xhigh_pipeline_rejects_depth_four_without_enough_evidence(self) -> None:
        interpretation = self.pipeline.interpret(
            "corrige app_chain.py",
            RouteDecision(
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=True,
                deterministic_response=None,
                reason="fix_request",
                reasoning_effort=ReasoningEffort.XHIGH,
            ),
            "depuracion",
        )
        plan = self.pipeline.plan(
            interpretation,
            RouteDecision(
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=False,
                deterministic_response=None,
                reason="fix_request",
                reasoning_effort=ReasoningEffort.XHIGH,
            ),
            "depuracion",
        )
        gathered = (GatheredFile(path="app_chain.py", content="seed"),)

        def fake_read_targets(raw_targets: tuple[str, ...], *, max_file_chars: int) -> tuple[GatheredFile, ...]:
            return tuple(GatheredFile(path=path, content=f"content {path}") for path in raw_targets)

        with patch.object(
            self.pipeline,
            "_execute_iteration",
            side_effect=[
                (("layer1.py",), (), "iter1"),
                (("layer2.py",), (), "iter2"),
                (("layer3.py",), (), "iter3"),
                (("layer4.py",), (), "iter4"),
            ],
        ):
            with patch.object(self.pipeline, "_read_targets", side_effect=fake_read_targets):
                result = self.pipeline.execute(
                    interpretation,
                    plan,
                    gathered,
                    max_file_chars=4000,
                    max_iterations=6,
                    max_depth=3,
                    max_files=24,
                    conditional_max_depth=4,
                )

        self.assertEqual(result.dependency_depth_reached, 3)
        self.assertTrue(any("descarto" in note.lower() for note in result.execution_notes))
        self.assertNotIn("layer4.py", result.executed_read_targets)

    def test_pipeline_execute_respects_max_file_budget(self) -> None:
        interpretation = self.pipeline.interpret(
            "arregla nexo/router.py",
            RouteDecision(
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=False,
                deterministic_response=None,
                reason="fix_request",
                reasoning_effort=ReasoningEffort.XHIGH,
            ),
            "depuracion",
        )
        plan = self.pipeline.plan(
            interpretation,
            RouteDecision(
                mode_override="depuracion",
                model_alias="local_default",
                requires_retrieval=True,
                deep_analysis=False,
                deterministic_response=None,
                reason="fix_request",
                reasoning_effort=ReasoningEffort.XHIGH,
            ),
            "depuracion",
        )
        gathered = (GatheredFile(path="seed.py", content="seed"),)
        candidate_paths = tuple(f"file_{index}.py" for index in range(10))

        def fake_read_targets(raw_targets: tuple[str, ...], *, max_file_chars: int) -> tuple[GatheredFile, ...]:
            return tuple(GatheredFile(path=path, content=f"content {path}") for path in raw_targets)

        with patch.object(
            self.pipeline,
            "_execute_iteration",
            side_effect=[(candidate_paths, (), "xhigh test"), ((), (), "xhigh test")],
        ):
            with patch.object(self.pipeline, "_read_targets", side_effect=fake_read_targets):
                result = self.pipeline.execute(
                    interpretation,
                    plan,
                    gathered,
                    max_file_chars=4000,
                    max_iterations=2,
                    max_depth=2,
                    max_files=4,
                )

        self.assertEqual(len(result.gathered), 4)
        self.assertTrue(any("limite de archivos (4)" in note for note in result.execution_notes))
