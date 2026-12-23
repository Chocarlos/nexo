from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.agent_loop import AgentLoopResult
from nexo.config import Settings
from nexo.contracts import AgentRuntimeState, ProgressUpdate, ReasoningEffort, TaskRuntimeState
from nexo.core import ChatbotEngine
from nexo.deep_investigation import AdversarialReviewResult, EvidenceLedger
from nexo.models import ModelProfile
from nexo.pipeline_types import GatheredFile, PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.review_agent import ReviewDecision
from nexo.router import RouteDecision
from nexo.validator import ValidationResult


def _pass_validation() -> ValidationResult:
    return ValidationResult(status="PASS")


class XHighModeIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"xhigh-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root),
            self.root,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _route() -> RouteDecision:
        return RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=True,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.XHIGH,
        )

    @staticmethod
    def _pipeline_run(ledger: EvidenceLedger) -> PipelineRun:
        return PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="corrige example.py sin romper nada",
                effective_query="corrige example.py sin romper nada",
                kind="debug_fix",
                target_paths=("example.py",),
                reference_paths=(),
                output_paths=("example.py",),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("respond",),
                read_targets=("example.py",),
                subtasks=(),
                response_contract="explica causa raiz, evidencia y validacion",
                should_validate=True,
            ),
            gathered_files=(GatheredFile(path="example.py", content="print('hola')\n"),),
            gathered_context="Lecturas dirigidas por pipeline:\n[example.py]\nprint('hola')",
            execution_notes=("XHIGH: evidencia inicial reunida.",),
            task_state=TaskRuntimeState(status="ready_for_model", current_step="respond", loop_iteration=2),
            evidence_ledger=ledger,
        )

    @staticmethod
    def _ledger() -> EvidenceLedger:
        ledger = EvidenceLedger(objective="Corregir example.py sin romper compatibilidad")
        ledger.add_inspected_file("example.py")
        ledger.add_hypothesis("La causa raiz esta en example.py o en su contrato inmediato.")
        ledger.confirm_finding("Se encontro el archivo objetivo y se mapeo su flujo actual.")
        ledger.add_test_mapping("tests/test_example.py")
        ledger.add_architecture_constraint("Mantener compatibilidad con el runtime y el modo local-first.")
        ledger.add_validation_step("Validar la respuesta y contrastar con tests vecinos.")
        ledger.set_confidence(0.91)
        return ledger

    def test_response_cycle_runs_required_xhigh_review_and_emits_completion_checklist(self) -> None:
        ledger = self._ledger()
        pipeline_run = self._pipeline_run(ledger)
        route = self._route()
        progress_updates: list[ProgressUpdate] = []

        with patch.object(self.engine.response_cycle.pipeline, "run", return_value=pipeline_run):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(self.engine.validator, "validate", return_value=_pass_validation()):
                    with patch.object(
                        self.engine.response_cycle,
                        "_call_model",
                        return_value="La causa raiz esta en example.py y se verifico con tests/test_example.py.",
                    ):
                        with patch.object(ModelProfile, "is_configured", return_value=False):
                            with patch.object(
                                self.engine.review_agent,
                                "evaluate",
                                return_value=ReviewDecision(
                                    status="APPROVE",
                                    score=48,
                                    validation=_pass_validation(),
                                    notes=("ok",),
                                ),
                            ):
                                result = self.engine.response_cycle.run(
                                    "corrige example.py sin romper nada",
                                    "corrige example.py sin romper nada",
                                    retrieval=None,
                                    route=route,
                                    effective_mode="depuracion",
                                    active_context=self.engine.active_context,
                                    learning_profile=self.engine.learning_profile,
                                    last_task_state=self.engine.last_task_state,
                                    progress_callback=progress_updates.append,
                                )

        self.assertIn("adversarial_review", result.nodes)
        self.assertIn("completion_checklist", result.nodes)
        self.assertIn("Checklist de cumplimiento xhigh", result.response)
        self.assertTrue(any(update.stage == "adversarial" for update in progress_updates))
        self.assertTrue(any("cierre temprano autorizado" in update.message for update in progress_updates))
        self.assertTrue(pipeline_run.evidence_ledger.final_checklist)
        self.assertEqual(result.validation.status, "PASS")

    def test_xhigh_repair_loop_runs_when_adversarial_review_requests_revision(self) -> None:
        ledger = self._ledger()
        pipeline_run = self._pipeline_run(ledger)
        route = self._route()

        with patch.object(self.engine.response_cycle.pipeline, "run", return_value=pipeline_run):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(
                    self.engine.validator,
                    "validate",
                    side_effect=[_pass_validation(), _pass_validation()],
                ):
                    with patch.object(
                        self.engine.response_cycle,
                        "_call_model",
                        side_effect=[
                            "Analisis intermedio sobre example.py.",
                            "Respuesta inicial sobre la causa raiz en example.py.",
                            "Respuesta inicial sobre la causa raiz en example.py.",
                            "Respuesta revisada sobre la causa raiz en example.py y tests/test_example.py.",
                        ],
                    ) as mocked_call:
                        with patch(
                            "nexo.response_cycle.run_adversarial_review",
                            side_effect=[
                                AdversarialReviewResult(
                                    status="REVISE",
                                    issues=("Falta cubrir regresion probable.",),
                                    guidance=("Relaciona el cambio con el test vecino.",),
                                ),
                                AdversarialReviewResult(status="PASS"),
                            ],
                        ):
                            with patch.object(
                                self.engine.review_agent,
                                "evaluate",
                                return_value=ReviewDecision(
                                    status="APPROVE",
                                    score=46,
                                    validation=_pass_validation(),
                                    notes=("ok",),
                                ),
                            ):
                                result = self.engine.response_cycle.run(
                                    "corrige example.py sin romper nada",
                                    "corrige example.py sin romper nada",
                                    retrieval=None,
                                    route=route,
                                    effective_mode="depuracion",
                                    active_context=self.engine.active_context,
                                    learning_profile=self.engine.learning_profile,
                                    last_task_state=self.engine.last_task_state,
                                )

        self.assertGreaterEqual(result.nodes.count("self_revision"), 1)
        self.assertEqual(result.validation.status, "PASS")
        self.assertTrue(pipeline_run.evidence_ledger.repair_attempts)
        self.assertEqual(mocked_call.call_count, 4)
        self.assertTrue(
            any(str(c.kwargs.get("task_reason", "")).startswith("revision:") for c in mocked_call.call_args_list)
        )
        self.assertIn("Checklist de cumplimiento xhigh", result.response)

    def test_xhigh_prepass_uses_extended_budget_and_safe_investigation_actions(self) -> None:
        route = self._route()
        interpretation = self.engine.pipeline.interpret(
            "corrige example.py sin romper nada",
            route,
            "depuracion",
        )
        strategy = self.engine.strategy_selector.select(interpretation, route, self.engine.learning_profile)

        class FakeAgentLoop:
            last_max_iterations = 0
            last_plan = ()
            last_context = None

            def __init__(self, *, planner=None, action_registry=None, max_iterations=0) -> None:
                FakeAgentLoop.last_max_iterations = max_iterations

            def run(self, *, goal, context, plan=None, state=None):
                FakeAgentLoop.last_plan = tuple(plan or ())
                FakeAgentLoop.last_context = context
                return AgentLoopResult(
                    goal=goal,
                    final_state=AgentRuntimeState(goal=goal, status="completed"),
                    action_results=(),
                    gathered_context="prepass ok",
                    pending_patch=None,
                    status="completed",
                )

        with patch("nexo.core.AgentLoop", FakeAgentLoop):
            result = self.engine._run_agentic_prepass(
                user_input="corrige example.py sin romper nada",
                agent_query="corrige example.py sin romper nada",
                route=route,
                effective_mode="depuracion",
                interpretation=interpretation,
                strategy_decision=strategy,
                retrieval=None,
            )

        self.assertIsNotNone(result)
        self.assertEqual(FakeAgentLoop.last_max_iterations, 6)
        self.assertEqual(FakeAgentLoop.last_context.operational_memory, self.engine.operational_memory)
        self.assertIn("inspect_inventory", [action.name for action in FakeAgentLoop.last_plan])
        self.assertIn("inspect_recent_failures", [action.name for action in FakeAgentLoop.last_plan])
        self.assertIn("stop", [action.name for action in FakeAgentLoop.last_plan])


if __name__ == "__main__":
    unittest.main()
