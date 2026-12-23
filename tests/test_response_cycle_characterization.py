"""NX-09: caracterizacion golden de ResponseCycle.run().

Fija la salida OBSERVABLE exacta (tupla `nodes` completa y ordenada + secuencia
de transiciones de `_set_task_state`) para rutas representativas, ANTES de
extraer fases del monolito run() (573 lineas). Un reordenamiento o la perdida de
un `nodes.append`/`_set_task_state` durante una extraccion futura ROMPE estos
tests (las asserts previas de test_core solo comprobaban pertenencia con assertIn,
no la secuencia). Es la red de seguridad contra los micro-drifts del tipo que la
auditoria del refactor GOAT ya documento.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.config import Settings
from nexo.contracts import PendingPlan, ReasoningEffort, TaskRuntimeState
from nexo.core import ChatbotEngine
from nexo.deep_investigation import AdversarialReviewResult, EvidenceLedger
from nexo.models import ModelProfile
from nexo.pipeline_types import GatheredFile, PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.review_agent import ReviewDecision
from nexo.router import RouteDecision
from nexo.safety_monitor import SafetyAssessment
from nexo.validator import ValidationResult

_PATCH_TEXT = "```python path=example.py\nprint('adios')\n```\n"

_ROUTE = RouteDecision(
    mode_override=None,
    model_alias="local_fast",
    requires_retrieval=False,
    deep_analysis=False,
    deterministic_response=None,
    reason="consulta_general",
)


class ResponseCycleCharacterizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"nx09-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)
        self.cycle = self.engine.response_cycle
        # El golden fija la secuencia PRE-loop: sin providers con tools el seam
        # (y el lean prepass) no entran y la secuencia es determinista en
        # cualquier entorno, con o sin Ollama instalado. El loop de tools y el
        # lean tienen sus propios tests controlados.
        self.cycle.model_caller.providers = {}

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(self, validate_seq, call_seq):
        transitions: list[tuple[str, str]] = []
        original = self.cycle._set_task_state

        def _wrap(base, **kwargs):
            transitions.append((kwargs.get("status"), kwargs.get("current_step")))
            return original(base, **kwargs)

        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", side_effect=validate_seq),
            patch.object(self.cycle, "_call_model", side_effect=call_seq),
            patch.object(self.cycle, "_set_task_state", side_effect=_wrap),
        ):
            result = self.cycle.run(
                "explica esto",
                "explica esto",
                retrieval=None,
                route=_ROUTE,
                effective_mode="programacion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        return result, transitions

    def test_clean_pass_golden_sequence(self) -> None:
        result, transitions = self._run([ValidationResult(status="PASS")], ["respuesta unica"])
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "progress",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "review",
            ),
        )
        self.assertEqual(
            transitions,
            [("running", "respond"), ("validating", "validate"), ("reviewing", "review"), ("completed", "respond")],
        )
        self.assertEqual(result.response, "respuesta unica")
        self.assertEqual(result.validation.status, "PASS")
        self.assertIsNone(result.pending_patch)

    def test_review_revise_cannot_be_overwritten_by_clean_validation(self) -> None:
        transitions: list[tuple[str, str]] = []
        original = self.cycle._set_task_state

        def _wrap(base, **kwargs):
            transitions.append((kwargs.get("status"), kwargs.get("current_step")))
            return original(base, **kwargs)

        review = ReviewDecision(
            status="REVISE",
            score=39,
            validation=ValidationResult(status="PASS"),
            notes=("La revision requiere mas evidencia.",),
        )
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", return_value=ValidationResult(status="PASS")),
            patch.object(self.cycle, "_call_model", return_value="respuesta con advertencia"),
            patch.object(self.cycle.review_agent, "evaluate", return_value=review),
            patch.object(self.cycle, "_set_task_state", side_effect=_wrap),
        ):
            result = self.cycle.run(
                "explica esto",
                "explica esto",
                retrieval=None,
                route=_ROUTE,
                effective_mode="programacion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )

        self.assertEqual(result.last_task_state.status, "review_warning")
        self.assertEqual(transitions[-1], ("review_warning", "respond"))

    def _run_with_review(self, review_decision: ReviewDecision):
        """Ruta con patch propuesto (call_model devuelve un fence) + review mockeado,
        capturando nodes + transiciones. Guarda las fases review-outcome (Q) y
        finalize (S) antes de extraerlas."""
        transitions: list[tuple[str, str]] = []
        original = self.cycle._set_task_state

        def _wrap(base, **kwargs):
            transitions.append((kwargs.get("status"), kwargs.get("current_step")))
            return original(base, **kwargs)

        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=False,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", return_value=ValidationResult(status="PASS")),
            patch.object(self.cycle, "_call_model", return_value=_PATCH_TEXT),
            patch.object(self.cycle.review_agent, "evaluate", return_value=review_decision),
            patch.object(self.cycle, "_set_task_state", side_effect=_wrap),
        ):
            result = self.cycle.run(
                "corrige example.py",
                "corrige example.py",
                retrieval=None,
                route=route,
                effective_mode="depuracion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        return result, transitions

    def test_review_reject_golden_sequence(self) -> None:
        result, transitions = self._run_with_review(
            ReviewDecision(
                status="REJECT",
                score=10,
                validation=ValidationResult(status="REVISE", issues=("i",)),
                notes=("rechazado",),
            )
        )
        self.assertEqual(transitions[-1], ("blocked", "review"))
        self.assertEqual(transitions[-2], ("reviewing", "review"))
        self.assertIsNone(result.pending_patch)
        self.assertEqual(result.nodes[-1], "review")

    def test_pending_patch_awaiting_golden_sequence(self) -> None:
        result, transitions = self._run_with_review(
            ReviewDecision(status="PASS", score=45, validation=ValidationResult(status="PASS"), notes=())
        )
        self.assertEqual(transitions[-1], ("awaiting_patch_confirmation", "review"))
        self.assertEqual(transitions[-2], ("reviewing", "review"))
        self.assertIsNotNone(result.pending_patch)
        self.assertEqual(result.nodes[-1], "review")

    def test_one_self_revision_golden_sequence(self) -> None:
        result, transitions = self._run(
            [ValidationResult(status="REVISE", issues=("i1",), guidance=("g1",)), ValidationResult(status="PASS")],
            ["resp inicial", "resp revisada"],
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "progress",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "self_revision",
                "validate",
                "review",
            ),
        )
        self.assertEqual(
            transitions,
            [
                ("running", "respond"),
                ("validating", "validate"),
                ("revising", "self_revision"),
                ("validating", "validate"),
                ("reviewing", "review"),
                ("completed", "respond"),
            ],
        )
        self.assertEqual(result.response, "resp revisada")


class RunRiskyPathGoldenTests(unittest.TestCase):
    """NX-09 C2 (restante): caracterizacion golden de las rutas RIESGOSAS de run()
    ANTES de extraer las fases L/M/N/R/C. Fija secuencia exacta de nodes +
    transiciones de _set_task_state y, sobre todo, la SUPERFICIE DE APPROVAL
    (early-return pending_plan, safety block/force_strict_confirm, budget de
    revision) que un reordenamiento durante la extraccion podria romper sin que
    los tests assertIn existentes lo noten."""

    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"nx09r-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)
        self.cycle = self.engine.response_cycle
        # Determinismo del golden: ver nota en ResponseCycleCharacterizationTests.
        self.cycle.model_caller.providers = {}

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _wrap(self):
        transitions: list[tuple[str, str]] = []
        original = self.cycle._set_task_state

        def _record(base, **kwargs):
            transitions.append((kwargs.get("status"), kwargs.get("current_step")))
            return original(base, **kwargs)

        return transitions, _record

    # ---- builders -------------------------------------------------------
    @staticmethod
    def _pending_plan() -> PendingPlan:
        return PendingPlan(
            original_input="crea un modulo de reportes",
            effective_query="crea un modulo de reportes",
            summary="Plan propuesto para crear el modulo de reportes.",
            kind="feature",
        )

    def _pipeline_run_with_plan(self, plan: PendingPlan) -> PipelineRun:
        return PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="crea un modulo de reportes",
                effective_query="crea un modulo de reportes",
                kind="feature",
                target_paths=(),
                reference_paths=(),
                output_paths=(),
                expects_patch=False,
            ),
            plan=PipelinePlan(
                steps=("plan",),
                read_targets=(),
                subtasks=(),
                response_contract="prose",
                should_validate=False,
            ),
            gathered_files=(),
            gathered_context="",
            task_state=TaskRuntimeState(status="planning", current_step="plan", loop_iteration=0),
            pending_plan=plan,
        )

    @staticmethod
    def _xhigh_ledger() -> EvidenceLedger:
        ledger = EvidenceLedger(objective="Corregir example.py sin romper compatibilidad")
        ledger.add_inspected_file("example.py")
        ledger.add_hypothesis("La causa raiz esta en example.py o en su contrato inmediato.")
        ledger.confirm_finding("Se encontro el archivo objetivo y se mapeo su flujo actual.")
        ledger.add_test_mapping("tests/test_example.py")
        ledger.add_architecture_constraint("Mantener compatibilidad con el runtime local-first.")
        ledger.add_validation_step("Validar la respuesta y contrastar con tests vecinos.")
        ledger.set_confidence(0.91)
        return ledger

    def _xhigh_pipeline_run(self, ledger: EvidenceLedger) -> PipelineRun:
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
    def _xhigh_route() -> RouteDecision:
        return RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=False,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
            reasoning_effort=ReasoningEffort.XHIGH,
        )

    # ---- C: early-return pending_plan -----------------------------------
    def test_pending_plan_early_return_golden(self) -> None:
        plan = self._pending_plan()
        pipeline_run = self._pipeline_run_with_plan(plan)
        transitions, record = self._wrap()
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.pipeline, "run", return_value=pipeline_run),
            patch.object(self.cycle, "_set_task_state", side_effect=record),
        ):
            result = self.cycle.run(
                "crea un modulo de reportes",
                "crea un modulo de reportes",
                retrieval=None,
                route=_ROUTE,
                effective_mode="programacion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        self.assertEqual(result.nodes, ("router", "interpret", "plan", "pending_plan"))
        self.assertEqual(transitions, [("awaiting_plan_confirmation", "plan_approval")])
        self.assertIs(result.pending_plan, plan)
        self.assertIsNone(result.pending_patch)
        self.assertEqual(result.validation.status, "PASS")
        self.assertEqual(result.last_model_alias_used, "none")

    def test_supplied_interpretation_is_passed_to_pipeline_run(self) -> None:
        plan = self._pending_plan()
        pipeline_run = self._pipeline_run_with_plan(plan)
        interpretation = pipeline_run.interpretation
        transitions, record = self._wrap()
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.pipeline, "interpret", side_effect=AssertionError("should reuse interpretation")),
            patch.object(self.cycle.pipeline, "run", return_value=pipeline_run) as run_mock,
            patch.object(self.cycle, "_set_task_state", side_effect=record),
        ):
            result = self.cycle.run(
                "texto original",
                "consulta normalizada",
                retrieval=None,
                route=_ROUTE,
                effective_mode="programacion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
                interpretation=interpretation,
            )

        self.assertEqual(result.nodes, ("router", "interpret", "plan", "pending_plan"))
        self.assertEqual(transitions, [("awaiting_plan_confirmation", "plan_approval")])
        self.assertIs(run_mock.call_args.kwargs["interpretation"], interpretation)

    # ---- L: budget agotado + sin mejora ---------------------------------
    def _run_validation_loop(self, validate_seq, call_seq):
        transitions, record = self._wrap()
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", side_effect=validate_seq),
            patch.object(self.cycle, "_call_model", side_effect=call_seq),
            patch.object(
                self.cycle.review_agent,
                "evaluate",
                return_value=ReviewDecision(
                    status="APPROVE", score=42, validation=ValidationResult(status="PASS"), notes=("ok",)
                ),
            ),
            patch.object(self.cycle, "_set_task_state", side_effect=record),
        ):
            result = self.cycle.run(
                "explica esto",
                "explica esto",
                retrieval=None,
                route=_ROUTE,
                effective_mode="programacion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        return result, transitions

    def test_validation_budget_exhausted_golden(self) -> None:
        # effort MEDIUM => repair_budget=2; issue_count decreciente evita la rama
        # "sin mejora" hasta agotar el budget.
        result, transitions = self._run_validation_loop(
            [
                ValidationResult(status="REVISE", issues=("a", "b", "c"), guidance=("g",)),
                ValidationResult(status="REVISE", issues=("a", "b"), guidance=("g",)),
                ValidationResult(status="REVISE", issues=("a",), guidance=("g",)),
            ],
            ["resp0", "resp1", "resp2"],
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "progress",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "self_revision",
                "validate",
                "self_revision",
                "validate",
                "review",
            ),
        )
        self.assertEqual(
            transitions,
            [
                ("running", "respond"),
                ("validating", "validate"),
                ("revising", "self_revision"),
                ("validating", "validate"),
                ("revising", "self_revision"),
                ("validating", "validate"),
                ("blocked", "validate"),
                ("reviewing", "review"),
                ("review_warning", "respond"),
            ],
        )
        self.assertEqual(result.validation.status, "FAIL")
        self.assertTrue(any("Repair budget agotado" in i for i in result.validation.issues))

    def test_validation_no_improvement_golden(self) -> None:
        result, transitions = self._run_validation_loop(
            [
                ValidationResult(status="REVISE", issues=("a", "b"), guidance=("g",)),
                ValidationResult(status="REVISE", issues=("a", "b"), guidance=("g",)),
            ],
            ["resp0", "resp1"],
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "progress",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "self_revision",
                "validate",
                "review",
            ),
        )
        self.assertEqual(
            transitions,
            [
                ("running", "respond"),
                ("validating", "validate"),
                ("revising", "self_revision"),
                ("validating", "validate"),
                ("blocked", "validate"),
                ("reviewing", "review"),
                ("review_warning", "respond"),
            ],
        )
        self.assertEqual(result.validation.status, "REVISE")

    # ---- N: safety block + force_strict_confirm -------------------------
    def _run_with_safety(self, assessment: SafetyAssessment):
        transitions, record = self._wrap()
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=False,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", return_value=ValidationResult(status="PASS")),
            patch.object(self.cycle, "_call_model", return_value=_PATCH_TEXT),
            patch.object(self.cycle.safety_monitor, "scan", return_value=assessment),
            patch.object(
                self.cycle.review_agent,
                "evaluate",
                return_value=ReviewDecision(
                    status="APPROVE", score=45, validation=ValidationResult(status="PASS"), notes=("ok",)
                ),
            ),
            patch.object(self.cycle, "_set_task_state", side_effect=record),
        ):
            result = self.cycle.run(
                "corrige example.py",
                "corrige example.py",
                retrieval=None,
                route=route,
                effective_mode="depuracion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        return result, transitions

    def test_safety_block_drops_patch_golden(self) -> None:
        result, transitions = self._run_with_safety(
            SafetyAssessment(score=1.0, reasons=("posible credencial detectada en la respuesta",), escalation="block")
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "progress",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "review",
            ),
        )
        self.assertEqual(
            transitions,
            [("running", "respond"), ("validating", "validate"), ("reviewing", "review"), ("completed", "respond")],
        )
        self.assertIsNone(result.pending_patch)
        self.assertIn("Accion bloqueada por safety monitor", result.response)
        self.assertIn("posible credencial detectada en la respuesta", result.response)

    def test_safety_force_strict_confirm_golden(self) -> None:
        result, transitions = self._run_with_safety(
            SafetyAssessment(score=0.8, reasons=("acceso de red externa detectado",), escalation="force_strict_confirm")
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "progress",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "review",
            ),
        )
        self.assertEqual(
            transitions,
            [
                ("running", "respond"),
                ("validating", "validate"),
                ("reviewing", "review"),
                ("awaiting_patch_confirmation", "review"),
            ],
        )
        self.assertIsNotNone(result.pending_patch)
        self.assertEqual(result.pending_patch.confirmation_policy, "confirm_strict")
        self.assertEqual(result.pending_patch.confirmation_token, "example.py")
        self.assertTrue(result.pending_patch.risk_class)
        self.assertEqual(result.pending_patch.safety_reasons, ("acceso de red externa detectado",))

    # ---- M + R: adversarial xhigh + completion checklist ----------------
    def _run_xhigh(self, adversarial_seq, validate_seq, call_seq, *, review_status="APPROVE"):
        transitions, record = self._wrap()
        ledger = self._xhigh_ledger()
        pipeline_run = self._xhigh_pipeline_run(ledger)
        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.pipeline, "run", return_value=pipeline_run),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", side_effect=validate_seq),
            patch.object(self.cycle, "_call_model", side_effect=call_seq),
            patch("nexo.response_cycle.run_adversarial_review", side_effect=adversarial_seq),
            patch.object(ModelProfile, "is_configured", return_value=False),
            patch.object(
                self.cycle.review_agent,
                "evaluate",
                return_value=ReviewDecision(
                    status=review_status, score=47, validation=ValidationResult(status="PASS"), notes=("ok",)
                ),
            ),
            patch.object(self.cycle, "_set_task_state", side_effect=record),
        ):
            result = self.cycle.run(
                "corrige example.py sin romper nada",
                "corrige example.py sin romper nada",
                retrieval=None,
                route=self._xhigh_route(),
                effective_mode="depuracion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        return result, transitions, ledger

    def test_xhigh_adversarial_pass_checklist_golden(self) -> None:
        result, transitions, ledger = self._run_xhigh(
            [AdversarialReviewResult(status="PASS")],
            [ValidationResult(status="PASS")],
            ["La causa raiz esta en example.py y se verifico con tests/test_example.py."],
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "adversarial_review",
                "review",
                "completion_checklist",
            ),
        )
        self.assertEqual(
            transitions,
            [
                ("running", "respond"),
                ("validating", "validate"),
                ("adversarial_review", "adversarial_review"),
                ("reviewing", "review"),
                ("completed", "respond"),
            ],
        )
        self.assertIn("Checklist de cumplimiento xhigh", result.response)
        self.assertTrue(ledger.final_checklist)
        self.assertEqual(result.validation.status, "PASS")

    def test_xhigh_adversarial_revise_then_pass_golden(self) -> None:
        result, transitions, ledger = self._run_xhigh(
            [
                AdversarialReviewResult(
                    status="REVISE",
                    issues=("Falta cubrir regresion probable.",),
                    guidance=("Relaciona el cambio con el test vecino.",),
                ),
                AdversarialReviewResult(status="PASS"),
            ],
            [ValidationResult(status="PASS"), ValidationResult(status="PASS")],
            [
                "Respuesta inicial sobre la causa raiz en example.py.",
                "Respuesta revisada sobre la causa raiz en example.py y tests/test_example.py.",
            ],
        )
        self.assertEqual(
            result.nodes,
            (
                "router",
                "interpret",
                "plan",
                "gather",
                "strategy",
                "execute",
                "virtualize",
                "reflect",
                "call_model",
                "validate",
                "adversarial_review",
                "self_revision",
                "validate",
                "adversarial_review",
                "review",
                "completion_checklist",
            ),
        )
        self.assertEqual(
            transitions,
            [
                ("running", "respond"),
                ("validating", "validate"),
                ("adversarial_review", "adversarial_review"),
                ("adversarial_review", "adversarial_review"),
                ("reviewing", "review"),
                ("completed", "respond"),
            ],
        )
        self.assertEqual(result.nodes.count("self_revision"), 1)
        self.assertEqual(result.validation.status, "PASS")
        self.assertTrue(ledger.repair_attempts)


if __name__ == "__main__":
    unittest.main()
