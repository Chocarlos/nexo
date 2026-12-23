from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.contracts import ReasoningEffort
from nexo.inventory import ProjectInventory
from nexo.pipeline import PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.project_context import ProjectContextManager
from nexo.prompting import PromptComposer
from nexo.router import RouteDecision
from nexo.strategy import StrategyDecision


class PromptProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"prompt-profiles-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "README.md").write_text("# Demo\n", encoding="utf-8")
        context = ProjectContextManager(self.root, ".chatbot_data")
        inventory = ProjectInventory(
            project_context=context,
            index_file=context.profile.index_file,
            max_file_chars=4000,
        )
        inventory.refresh()
        self.composer = PromptComposer(
            base_prompt="Base prompt",
            project_name=context.profile.project_name,
            project_root=context.profile.root_path,
            inventory=inventory,
        )
        self.pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="explica el repo",
                effective_query="explica el repo",
                kind="general",
                target_paths=("README.md",),
                reference_paths=(),
                output_paths=(),
                expects_patch=False,
            ),
            plan=PipelinePlan(
                steps=("interpret", "respond"),
                read_targets=("README.md",),
                subtasks=(),
                response_contract="respuesta",
                should_validate=False,
            ),
            gathered_files=(),
            gathered_context="",
            strategy_decision=StrategyDecision(
                expand_dependencies_immediately=False,
                load_related_tests=False,
                preferred_model_alias="local_fast",
                max_loop_iterations=1,
                response_style="compact",
                risk_paths=(),
                reasoning_effort=ReasoningEffort.LOW,
            ),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_terse_prompt_is_shorter_than_deep_prompt(self) -> None:
        terse = self.composer.build_system_prompt(
            user_input="explica rapido el repo",
            effective_mode="programacion",
            route_reason="consulta_general_corta",
            learning_context="Aprendizajes persistentes del proyecto:\n- corto",
            dream_context="Estado consolidado local:\n- largo",
            recent_changes="Archivos recientemente modificados: README.md",
            looks_like_error_trace=lambda _: False,
            looks_like_fix_request=lambda _: False,
            looks_like_generate_request=lambda _: False,
            reasoning_effort=ReasoningEffort.LOW,
            prompt_profile="terse",
        )
        deep = self.composer.build_system_prompt(
            user_input="analiza a fondo el repo",
            effective_mode="depuracion",
            route_reason="analisis_estructural",
            learning_context="Aprendizajes persistentes del proyecto:\n- corto",
            dream_context="Estado consolidado local:\n- largo",
            recent_changes="Archivos recientemente modificados: README.md",
            looks_like_error_trace=lambda _: False,
            looks_like_fix_request=lambda _: True,
            looks_like_generate_request=lambda _: False,
            reasoning_effort=ReasoningEffort.XHIGH,
            prompt_profile="structured",
        )

        self.assertLess(len(terse), len(deep))
        self.assertLess(len(terse) / max(1, len(deep)), 0.65)

    def test_standard_prompt_keeps_learning_and_dream_context(self) -> None:
        prompt = self.composer.build_system_prompt(
            user_input="explica este modulo",
            effective_mode="programacion",
            route_reason="consulta_general",
            learning_context="Aprendizajes persistentes del proyecto:\n- contexto",
            dream_context="Estado consolidado local:\n- sueño",
            recent_changes="Archivos recientemente modificados: README.md",
            looks_like_error_trace=lambda _: False,
            looks_like_fix_request=lambda _: False,
            looks_like_generate_request=lambda _: False,
            reasoning_effort=ReasoningEffort.MEDIUM,
            prompt_profile="standard",
        )

        self.assertIn("Aprendizajes persistentes", prompt)
        self.assertIn("Estado consolidado local", prompt)

    def test_execution_strategy_terse_collapses_to_outcome_first(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=False,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general_corta",
            reasoning_effort=ReasoningEffort.LOW,
        )
        strategy = self.composer.build_execution_strategy(
            user_input="explica rapido el repo",
            retrieval_paths=(),
            route=route,
            effective_mode="programacion",
            pipeline_run=self.pipeline_run,
            preferred_model_alias="local_fast",
            response_style="compact",
            risk_paths=(),
            reasoning_effort=ReasoningEffort.LOW,
            prompt_profile="terse",
        )

        self.assertIn("Objetivo:", strategy)
        self.assertIn("Restriccion:", strategy)


if __name__ == "__main__":
    unittest.main()
