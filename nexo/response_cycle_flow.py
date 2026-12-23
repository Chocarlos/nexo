from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from nexo import response_cycle_payloads, response_cycle_revision
from nexo.contracts import (
    EffortBudget,
    PendingPlan,
    ProgressUpdate,
    ReasoningEffort,
    StrategyDecision,
    TaskRuntimeState,
    effort_to_budget,
)
from nexo.deep_investigation import (
    AdversarialReviewResult,
    build_completion_checklist,
)
from nexo.deep_investigation import (
    run_adversarial_review as default_run_adversarial_review,
)
from nexo.learning import LearningProfile
from nexo.models import cloud_capability_allowed
from nexo.patcher import PendingPatch
from nexo.pipeline_types import PipelineInterpretation, PipelineRun
from nexo.response_cycle_result import ResponseCycleResult
from nexo.retrieval import RetrievalEngine, RetrievalPackage
from nexo.router import RouteDecision
from nexo.turn_tools_seam import lean_prepass_enabled, run_turn_tool_loop_result
from nexo.turn_validation import append_validation_failure_diagnostic
from nexo.validation_profile_runtime import profile_for_turn
from nexo.validator import ValidationResult

LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from nexo.activity import ActivityLogger
    from nexo.attachment_turn_context import AttachmentTurnContext
    from nexo.config import Settings
    from nexo.context_virtualizer import ContextVirtualizer, ContextWindow, VirtualizedContext
    from nexo.embeddings import LocalEmbeddingStore
    from nexo.inventory import ProjectInventory
    from nexo.model_caller import ModelCaller
    from nexo.patcher import RepoPatcher
    from nexo.pipeline import AgentPipeline
    from nexo.prompting import PromptComposer
    from nexo.review_agent import ReviewAgent, ReviewDecision
    from nexo.safety_monitor import SafetyMonitor
    from nexo.strategy import StrategySelector
    from nexo.validator import ResponseValidator


# Secuencia canónica de pasos del turno. Fuente ÚNICA de `completed_steps`: antes
# se repetía como 11 tuplas literales crecientes propensas a drift.
TURN_STEPS = ("interpret", "plan", "gather", "execute", "call_model", "validate", "review", "respond")


def steps_through(step: str) -> tuple[str, ...]:
    """Prefijo de TURN_STEPS hasta ``step`` inclusive."""
    if step not in TURN_STEPS:
        raise ValueError(f"Paso desconocido: {step!r}. Validos: {TURN_STEPS}")
    return TURN_STEPS[: TURN_STEPS.index(step) + 1]


def final_status_and_context(
    validation_status: str,
    *,
    review_status: str = "APPROVE",
) -> tuple[str, tuple[str, ...]]:
    """Estado de cierre del turno cuando no hay patch pendiente ni REJECT.

    Solo ``PASS`` + ``APPROVE`` -> ``completed`` (cierre limpio). Cualquier otro
    estado conserva las observaciones de validacion/revision como ``review_warning``
    y NO marca cierre limpio. El review puede pedir REVISE aunque la validacion
    mecanica haya dado PASS (por score, impacto o gobernanza).
    Extraido de ``run()`` para que el ensamblado final lea como una unidad
    nombrada y preserve tambien el veredicto independiente del review.
    """
    if validation_status == "PASS" and review_status == "APPROVE":
        return "completed", ("La tarea termino sin patch pendiente.",)
    return "review_warning", ("La tarea conserva observaciones de validacion; no se marca como cierre limpio.",)


def context_windows_payload(windows: tuple[ContextWindow, ...]) -> tuple[dict[str, object], ...]:
    """Serializa las ventanas de contexto renderizadas para el ResponseCycleResult.

    Solo incluye ventanas con texto renderizado y acota los items a 6. Extraido de
    ``run()`` para des-anidar el comprehension del return; comportamiento identico.
    """
    return response_cycle_payloads.context_windows_payload(windows)


class ResponseCycleExecutionMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos aportados por la clase host concreta (ResponseCycle).
        settings: Settings
        inventory: ProjectInventory
        embedding_store: LocalEmbeddingStore
        activity_logger: ActivityLogger
        pipeline: AgentPipeline
        validator: ResponseValidator
        review_agent: ReviewAgent
        patcher: RepoPatcher
        prompt_composer: PromptComposer
        model_caller: ModelCaller
        strategy_selector: StrategySelector
        safety_monitor: SafetyMonitor
        context_virtualizer: ContextVirtualizer
        # Metodo aportado por el mixin de flujo del modelo (turn_model_flow.py).
        _prepare_initial_messages: Callable[..., tuple[list[dict[str, str]], int, int, int, int]]
        maybe_run_dream_cycle: Callable[[], bool]
        looks_like_error_trace: Callable[[str], bool]

        # Metodos aportados por mixins hermanos (TurnModelFlowMixin / TurnContextFlowMixin).
        def _assemble_context_base(self, *args: Any, **kwargs: Any) -> str: ...

        def _prepare_messages_for_alias(
            self,
            *,
            alias: str,
            user_input: str,
            agent_query: str,
            effective_mode: str,
            route: RouteDecision,
            context_text: str,
            attachment_context: AttachmentTurnContext | None = None,
            summary_budget_chars: int | None = None,
            active_context_budget_chars: int | None = None,
        ) -> tuple[list[dict[str, str]], int, int, int, int]: ...
        def _call_model(
            self,
            messages: list[dict[str, str]],
            alias: str,
            *,
            prefer_cloud_fallback: bool = False,
            task_reason: str = "",
            notify_on_fallback: bool = True,
            fallback_message_builder: Callable[[str], list[dict[str, str]]] | None = None,
            stream_callback: Callable[[str], None] | None = None,
            attachment_context: AttachmentTurnContext | None = None,
            tools: tuple = (),
        ) -> str: ...
        def _deep_analysis_pass(self, user_input: str, context_text: str, effective_mode: str) -> str: ...
        def _build_execution_strategy(
            self,
            user_input: str,
            retrieval: RetrievalPackage | None,
            route: RouteDecision,
            effective_mode: str,
            pipeline_run: PipelineRun,
            strategy_decision: StrategyDecision,
        ) -> str: ...
        def _pipeline_context_for_route(self, route: RouteDecision, pipeline_run: PipelineRun) -> str: ...
        def _compress_dynamic_context(self, items: tuple[str, ...], *, limit: int = 5) -> list[str]: ...
        def _append_patch_preview(self, response: str, pending_patch: PendingPatch) -> str: ...

        @staticmethod
        def _merge_active_contexts(active_context: str, retrieval_context: str) -> str: ...
        @staticmethod
        def _prepend_reasoning_phase(response: str, pipeline_run: PipelineRun) -> str: ...
        @staticmethod
        def _append_completion_checklist(response: str, checklist: tuple[str, ...]) -> str: ...
        @staticmethod
        def _render_pending_plan(pending_plan: PendingPlan) -> str: ...
        @staticmethod
        def _render_rejected_review_response(review_decision: ReviewDecision) -> str: ...
        @staticmethod
        def _sanitize_review_response(response: str, allowed_paths: tuple[str, ...]) -> str: ...
        @staticmethod
        def _append_review_summary(response: str, review_decision: ReviewDecision) -> str: ...

    @staticmethod
    def _run_adversarial_review(*args, **kwargs):
        try:
            from nexo import response_cycle as response_cycle_module

            patched = getattr(response_cycle_module, "run_adversarial_review", None)
            if callable(patched):
                return patched(*args, **kwargs)
        except Exception:
            LOGGER.debug("No se pudo resolver la revision adversarial parcheada", exc_info=True)
            pass
        return default_run_adversarial_review(*args, **kwargs)

    def build_retrieval_context(
        self,
        user_input: str,
        effective_mode: str,
        requires_retrieval: bool,
        strategy: StrategyDecision | None,
        interpretation,
        *,
        active_context: str,
        learning_profile: LearningProfile,
    ) -> RetrievalPackage | None:
        if not requires_retrieval:
            return None
        if not self.inventory.snapshot.files:
            self.inventory.refresh()
        recent_paths = tuple(
            entry.path
            for entry in sorted(
                self.inventory.snapshot.files,
                key=lambda item: item.mtime,
                reverse=True,
            )[:5]
        )
        retrieval = RetrievalEngine(
            self.inventory,
            embedding_store=self.embedding_store,
            learning_profile=learning_profile,
            code_graph=getattr(self, "code_graph", None),
        ).assemble(
            query=user_input,
            mode=effective_mode,
            active_context=active_context,
            max_chunks=self.settings.max_context_chunks,
            max_chars=self.settings.max_context_chars,
            max_tokens=self.settings.max_context_tokens,
            priority_paths=strategy.risk_paths if strategy else (),
            task_kind=interpretation.kind,
            target_paths=interpretation.target_paths,
            reference_paths=interpretation.reference_paths,
            output_paths=interpretation.output_paths,
            recent_paths=recent_paths,
        )
        self.activity_logger.info(
            "Contexto recuperado: " + ", ".join(retrieval.selected_paths[:6] or ["sin archivos destacados"])
        )
        ledger = getattr(self, "tool_evidence_ledger", None)
        if ledger is not None:
            ledger.record_tool_result(
                tool_name="search_repo",
                action_type="retrieve_context",
                input_payload={"query": user_input, "max_chunks": self.settings.max_context_chunks},
                status="ok",
                ok=True,
                output=retrieval.assembled_context,
                artifacts={"selected_paths": list(retrieval.selected_paths), "approx_tokens": retrieval.approx_tokens},
                workspace=self.inventory.project_context.profile.root_path,
                source="response_cycle",
                job_id=str(getattr(self, "current_job_id", "") or ""),
                mission_id=str(getattr(self, "current_mission_id", "") or ""),
            )
        return retrieval

    def _cloud_rebaseline_allowed(self, initial_alias: str) -> bool:
        if initial_alias == "cloud_fallback":
            return False
        # Gate de capacidad, no de egress: si ask_before_cloud esta activo, la
        # llamada a cloud_fallback debe caer en el flujo normal de aprobacion.
        if not cloud_capability_allowed(
            privacy_mode=str(getattr(self.settings, "model_privacy_mode", "")),
            allow_cloud_fallback=bool(getattr(self.settings, "allow_cloud_fallback", False)),
        ):
            return False
        cloud_fallback = self.model_caller.model_registry.cloud_fallback
        if hasattr(cloud_fallback, "runtime_ready"):
            return bool(cloud_fallback.runtime_ready())
        return bool(cloud_fallback.is_configured())

    def run(
        self,
        user_input: str,
        agent_query: str,
        retrieval: RetrievalPackage | None,
        route: RouteDecision,
        effective_mode: str,
        *,
        active_context: str,
        learning_profile: LearningProfile,
        last_task_state: TaskRuntimeState | None,
        strategy_decision: StrategyDecision | None = None,
        interpretation: PipelineInterpretation | None = None,
        deep_analysis_enabled: bool = False,
        approved_plan: PendingPlan | None = None,
        show_reasoning: bool = False,
        progress_callback: Callable[[ProgressUpdate], None] | None = None,
        stream_callback: Callable[[str], None] | None = None,
        job_id: str = "",
        mission_id: str = "",
        attachment_context: AttachmentTurnContext | None = None,
    ) -> ResponseCycleResult:
        self.current_job_id = job_id
        self.current_mission_id = mission_id
        if hasattr(self.pipeline, "current_job_id"):
            self.pipeline.current_job_id = job_id
        if hasattr(self.pipeline, "current_mission_id"):
            self.pipeline.current_mission_id = mission_id
        self._last_model_alias_used = ""
        self._model_notice = ""
        self._last_task_state = last_task_state
        self._last_prompt_prefix_hash = ""
        self._last_prompt_prefix_stable = False
        nodes = ["router", "interpret", "plan"]
        if attachment_context is not None:
            # Typed hand-off for provider capability routing.  Text-only
            # fallback rendering must be an explicit provider decision, never
            # an implicit active-context conversion in this layer.
            nodes.append("attachments")
        self._emit_progress(progress_callback, "interpret", "Interpretando tarea...")
        if strategy_decision is None:
            if interpretation is None:
                interpretation = self.pipeline.interpret(agent_query, route, effective_mode)
            strategy_decision = self.strategy_selector.select(interpretation, route, learning_profile)
        assert strategy_decision is not None
        if retrieval:
            nodes.append("retrieve")
        dream_ran = self.maybe_run_dream_cycle()
        if dream_ran:
            nodes.append("dream")
        self._emit_progress(progress_callback, "gather", "Leyendo archivos...")
        pipeline_run = self.pipeline.run(
            user_input=user_input,
            route=route,
            effective_mode=effective_mode,
            max_file_chars=self.settings.max_file_read_chars,
            strategy=strategy_decision,
            learning_profile=learning_profile,
            deep_analysis_enabled=deep_analysis_enabled,
            approved_plan=approved_plan,
            interpretation=interpretation,
        )
        for update in pipeline_run.progress_updates:
            if progress_callback:
                progress_callback(update)
        pending_plan_result = self._maybe_return_pending_plan(pipeline_run=pipeline_run, nodes=nodes)
        if pending_plan_result is not None:
            return pending_plan_result
        self._set_task_state(
            pipeline_run.task_state,
            status="running",
            current_step="respond",
            extra_dynamic_context=("El pipeline dejo la tarea lista para responder con evidencia local.",),
        )
        effort_budget = effort_to_budget(route.reasoning_effort)
        lean_tool_loop = lean_prepass_enabled(self, strategy_decision.preferred_model_alias, effective_mode)
        context_text, virtualized = self._assemble_context_text(
            active_context=active_context,
            retrieval=retrieval,
            route=route,
            pipeline_run=pipeline_run,
            strategy_decision=strategy_decision,
            learning_profile=learning_profile,
            effort_budget=effort_budget,
            user_input=user_input,
            effective_mode=effective_mode,
            nodes=nodes,
            lean_tool_loop=lean_tool_loop,
        )
        response, prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens = (
            self._generate_initial_response(
                strategy_decision=strategy_decision,
                user_input=user_input,
                agent_query=agent_query,
                effective_mode=effective_mode,
                route=route,
                context_text=context_text,
                nodes=nodes,
                progress_callback=progress_callback,
                stream_callback=stream_callback,
                attachment_context=attachment_context,
            )
        )
        retrieval_paths = tuple(retrieval.selected_paths if retrieval else ())
        repair_budget = self._repair_budget(route.reasoning_effort)
        response, validation, revision_attempt = self._run_validation_loop(
            response=response,
            pipeline_run=pipeline_run,
            route=route,
            user_input=user_input,
            effective_mode=effective_mode,
            context_text=context_text,
            retrieval_paths=retrieval_paths,
            repair_budget=repair_budget,
            progress_callback=progress_callback,
            stream_callback=stream_callback,
            nodes=nodes,
        )
        pending_patch = self.patcher.extract(response)
        response, validation, pending_patch, adversarial_review, revision_attempt = self._run_adversarial_loop(
            response=response,
            validation=validation,
            pending_patch=pending_patch,
            revision_attempt=revision_attempt,
            repair_budget=repair_budget,
            effort_budget=effort_budget,
            pipeline_run=pipeline_run,
            route=route,
            user_input=user_input,
            effective_mode=effective_mode,
            context_text=context_text,
            retrieval=retrieval,
            progress_callback=progress_callback,
            stream_callback=stream_callback,
            nodes=nodes,
        )
        response, pending_patch = self._finalize_patch_safety(
            user_input=user_input,
            response=response,
            pending_patch=pending_patch,
        )
        self._set_task_state(
            pipeline_run.task_state,
            status="reviewing",
            current_step="review",
            completed_steps=steps_through("validate"),
            extra_dynamic_context=(
                "La salida paso a revision tecnica automatica antes de habilitar patch o respuesta final.",
            ),
            loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
        )
        review_decision = self._evaluate_review(
            pending_patch=pending_patch,
            user_input=user_input,
            response=response,
            effective_mode=effective_mode,
            route=route,
            retrieval=retrieval,
            validation=validation,
            nodes=nodes,
        )
        response, pending_patch = self._handle_review_outcome(
            review_decision=review_decision,
            response=response,
            pending_patch=pending_patch,
            pipeline_run=pipeline_run,
            retrieval_paths=retrieval_paths,
            revision_attempt=revision_attempt,
        )
        response = self._apply_completion_checklist(
            response=response,
            pipeline_run=pipeline_run,
            effort_budget=effort_budget,
            validation=validation,
            adversarial_review=adversarial_review,
            pending_patch=pending_patch,
            nodes=nodes,
            revision_attempt=revision_attempt,
            progress_callback=progress_callback,
        )
        response = self._finalize_response_state(
            pending_patch=pending_patch,
            review_decision=review_decision,
            validation=validation,
            response=response,
            pipeline_run=pipeline_run,
            revision_attempt=revision_attempt,
        )
        if show_reasoning or route.deep_analysis:
            response = self._prepend_reasoning_phase(response, pipeline_run)
        if self._model_notice:
            response = f"{self._model_notice}\n\n{response}"
        self.activity_logger.info("Respuesta generada por el modelo.")
        return self._build_result(
            response=response,
            prompt_tokens=prompt_tokens,
            nodes=nodes,
            validation=validation,
            pending_patch=pending_patch,
            pipeline_run=pipeline_run,
            budget_input_tokens=budget_input_tokens,
            budget_reasoning_tokens=budget_reasoning_tokens,
            budget_output_tokens=budget_output_tokens,
            windows=virtualized.windows,
        )

    def _run_validation_loop(
        self,
        *,
        response: str,
        pipeline_run: PipelineRun,
        route: RouteDecision,
        user_input: str,
        effective_mode: str,
        context_text: str,
        retrieval_paths: tuple[str, ...],
        repair_budget: int,
        progress_callback: Callable[[ProgressUpdate], None] | None,
        stream_callback: Callable[[str], None] | None,
        nodes: list[str],
    ) -> tuple[str, ValidationResult, int]:
        """Fase L: loop de validacion + auto-revision (NX-09, extraida de run()).

        Valida la respuesta y, mientras el validador pida revision, reescribe con
        feedback hasta PASS, agotar el `repair_budget` (=> blocked/FAIL con
        diagnostico) o detectar falta de mejora (=> blocked, conserva REVISE).
        Devuelve (response, validation, revision_attempt): el `revision_attempt`
        final se pasa a la fase adversarial M para compartir el budget de forma
        explicita. Cubierto por los golden clean/one-revision/budget/no-mejora.
        """
        validation = ValidationResult(status="PASS")
        previous_issue_count: int | None = None
        revision_attempt = 0
        while True:
            self._set_task_state(
                pipeline_run.task_state,
                status="validating",
                current_step="validate",
                completed_steps=steps_through("call_model"),
                loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
            )
            validation = self.validator.validate(
                user_input=user_input,
                response=response,
                effective_mode=effective_mode,
                route_reason=route.reason,
                retrieval_paths=retrieval_paths,
                evidence_paths=retrieval_paths,
                validation_profile=profile_for_turn(
                    user_input=user_input,
                    effective_mode=effective_mode,
                    route_reason=route.reason,
                    artifact_paths=retrieval_paths,
                    expects_patch=pipeline_run.interpretation.expects_patch,
                ),
                profile_advisory=True,
            )
            nodes.append("validate")
            if not validation.requires_revision:
                break

            issue_count = len(validation.issues)
            if revision_attempt >= repair_budget:
                diagnostic = (
                    "Repair budget agotado: "
                    f"{repair_budget} intento(s) permitidos para effort={route.reasoning_effort.value}."
                )
                self.activity_logger.warning(diagnostic)
                self._set_task_state(
                    pipeline_run.task_state,
                    status="blocked",
                    current_step="validate",
                    completed_steps=steps_through("validate"),
                    extra_dynamic_context=(diagnostic,),
                    loop_iteration=revision_attempt,
                )
                validation = ValidationResult(
                    status="FAIL",
                    issues=(*validation.issues, diagnostic),
                    guidance=validation.guidance,
                )
                response = self._append_validation_failure_diagnostic(response, validation)
                break
            if previous_issue_count is not None and issue_count >= previous_issue_count:
                self.activity_logger.warning("La auto-revision no mostro mejora suficiente; se detiene el loop.")
                self._set_task_state(
                    pipeline_run.task_state,
                    status="blocked",
                    current_step="validate",
                    completed_steps=steps_through("validate"),
                    extra_dynamic_context=(
                        "La auto-revision se detuvo porque no mostro mejora frente a la iteracion anterior.",
                    ),
                    loop_iteration=revision_attempt,
                )
                break

            previous_issue_count = issue_count
            revision_attempt += 1
            revision_note = f"Auto-revision {revision_attempt}: {issue_count} issue(s) detectado(s). " + "; ".join(
                validation.issues[:3]
            )
            self.activity_logger.progress(revision_note)
            self._emit_progress(
                progress_callback,
                "revise",
                f"Auto-revision {revision_attempt}: reescribiendo respuesta con feedback de validacion.",
                iteration=revision_attempt,
            )
            self._set_task_state(
                pipeline_run.task_state,
                status="revising",
                current_step="self_revision",
                completed_steps=steps_through("validate"),
                extra_dynamic_context=(revision_note, *validation.guidance[:2]),
                loop_iteration=revision_attempt,
            )
            response, degraded_validation = self._safe_revise_response(
                user_input=user_input,
                response=response,
                validation=validation,
                route=route,
                effective_mode=effective_mode,
                context_text=context_text,
                evidence_paths=retrieval_paths,
                progress_callback=progress_callback,
                revision_attempt=revision_attempt,
                stream_callback=stream_callback,
            )
            nodes.append("self_revision")
            if degraded_validation is not None:
                validation = degraded_validation
                break
        return response, validation, revision_attempt

    def _run_adversarial_loop(
        self,
        *,
        response: str,
        validation: ValidationResult,
        pending_patch: PendingPatch | None,
        revision_attempt: int,
        repair_budget: int,
        effort_budget: EffortBudget,
        pipeline_run: PipelineRun,
        route: RouteDecision,
        user_input: str,
        effective_mode: str,
        context_text: str,
        retrieval: RetrievalPackage | None,
        progress_callback: Callable[[ProgressUpdate], None] | None,
        stream_callback: Callable[[str], None] | None,
        nodes: list[str],
    ) -> tuple[str, ValidationResult, PendingPatch | None, AdversarialReviewResult | None, int]:
        """Fase M: loop adversarial obligatorio de XHIGH (NX-09, extraida de run()).

        Solo actua cuando el budget exige revision adversarial y hay evidence_ledger
        (xhigh); si no, devuelve el estado intacto con adversarial_review=None.
        Comparte el budget con la fase L: recibe el `revision_attempt` acumulado y
        `repair_budget`, sigue incrementando `revision_attempt` (con la re-validacion
        anidada) y lo devuelve para las fases posteriores. Devuelve (response,
        validation, pending_patch, adversarial_review, revision_attempt). Cubierto
        por los golden xhigh (M-pass/M-revise) y test_xhigh_mode.
        """
        adversarial_review: AdversarialReviewResult | None = None
        if effort_budget.requires_adversarial_review and pipeline_run.evidence_ledger is not None:
            while True:
                self._emit_progress(
                    progress_callback,
                    "adversarial",
                    "XHIGH: ejecutando revision adversarial obligatoria.",
                    iteration=revision_attempt,
                )
                self._set_task_state(
                    pipeline_run.task_state,
                    status="adversarial_review",
                    current_step="adversarial_review",
                    completed_steps=steps_through("validate"),
                    extra_dynamic_context=(
                        "XHIGH: se esta comprobando causa raiz, cobertura de archivos, tests, arquitectura y regresiones.",
                    ),
                    loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
                )
                adversarial_review = cast(
                    AdversarialReviewResult,
                    self._run_adversarial_review(
                        route_reason=route.reason,
                        response=response,
                        validation=validation,
                        retrieval_paths=tuple(retrieval.selected_paths if retrieval else ()),
                        ledger=pipeline_run.evidence_ledger,
                        pending_patch_paths=tuple(pending_patch.paths) if pending_patch else (),
                        cloud_fallback_configured=self.model_caller.model_registry.cloud_fallback.is_configured(),
                    ),
                )
                nodes.append("adversarial_review")
                if adversarial_review.status == "PASS":
                    break
                review_validation = ValidationResult(
                    status="REVISE",
                    issues=adversarial_review.issues or ("La revision adversarial detecto riesgo verificable.",),
                    guidance=adversarial_review.guidance or ("Corrige la salida antes de cerrar.",),
                )
                if revision_attempt >= repair_budget:
                    if adversarial_review.status == "FAIL":
                        validation = ValidationResult(
                            status="FAIL",
                            issues=review_validation.issues,
                            guidance=review_validation.guidance,
                        )
                        response = self._append_validation_failure_diagnostic(response, validation)
                    else:
                        validation = review_validation
                    break
                revision_attempt += 1
                pipeline_run.evidence_ledger.add_repair_attempt(
                    f"Revision adversarial {revision_attempt}: " + "; ".join(review_validation.issues[:2]),
                    limit=effort_budget.max_evidence_items,
                )
                self._emit_progress(
                    progress_callback,
                    "adversarial",
                    f"XHIGH: ajustando respuesta tras revision adversarial {revision_attempt}.",
                    iteration=revision_attempt,
                )
                response, degraded_validation = self._safe_revise_response(
                    user_input=user_input,
                    response=response,
                    validation=review_validation,
                    route=route,
                    effective_mode=effective_mode,
                    context_text=context_text,
                    evidence_paths=tuple(retrieval.selected_paths if retrieval else ()),
                    progress_callback=progress_callback,
                    revision_attempt=revision_attempt,
                    stream_callback=stream_callback,
                )
                nodes.append("self_revision")
                if degraded_validation is not None:
                    validation = degraded_validation
                    break
                pending_patch = self.patcher.extract(response)
                previous_issue_count = None
                while True:
                    validation = self.validator.validate(
                        user_input=user_input,
                        response=response,
                        effective_mode=effective_mode,
                        route_reason=route.reason,
                        retrieval_paths=tuple(retrieval.selected_paths if retrieval else ()),
                        evidence_paths=tuple(retrieval.selected_paths if retrieval else ()),
                        validation_profile=profile_for_turn(
                            user_input=user_input,
                            effective_mode=effective_mode,
                            route_reason=route.reason,
                            artifact_paths=tuple(retrieval.selected_paths if retrieval else ()),
                            expects_patch=pipeline_run.interpretation.expects_patch,
                        ),
                        profile_advisory=True,
                    )
                    nodes.append("validate")
                    if not validation.requires_revision:
                        break
                    issue_count = len(validation.issues)
                    if revision_attempt >= repair_budget:
                        diagnostic = (
                            "Repair budget agotado: "
                            f"{repair_budget} intento(s) permitidos para effort={route.reasoning_effort.value}."
                        )
                        validation = ValidationResult(
                            status="FAIL",
                            issues=(*validation.issues, diagnostic),
                            guidance=validation.guidance,
                        )
                        response = self._append_validation_failure_diagnostic(response, validation)
                        break
                    if previous_issue_count is not None and issue_count >= previous_issue_count:
                        break
                    previous_issue_count = issue_count
                    revision_attempt += 1
                    response, degraded_validation = self._safe_revise_response(
                        user_input=user_input,
                        response=response,
                        validation=validation,
                        route=route,
                        effective_mode=effective_mode,
                        context_text=context_text,
                        evidence_paths=tuple(retrieval.selected_paths if retrieval else ()),
                        progress_callback=progress_callback,
                        revision_attempt=revision_attempt,
                        stream_callback=stream_callback,
                    )
                    nodes.append("self_revision")
                    if degraded_validation is not None:
                        validation = degraded_validation
                        break
                    pending_patch = self.patcher.extract(response)
                if validation.status in {"FAIL", "REVISE"}:
                    break
        return response, validation, pending_patch, adversarial_review, revision_attempt

    def _finalize_patch_safety(
        self,
        *,
        user_input: str,
        response: str,
        pending_patch: PendingPatch | None,
    ) -> tuple[str, PendingPatch | None]:
        """Fase N de safety + finalizacion del patch (NX-09, extraida de run()).

        Escanea la salida con el safety_monitor y sella la superficie de approval
        del pending_patch: risk_class/confirmation_policy/token de patcher.assess,
        con elevacion a confirm_strict si el monitor lo exige (force_strict_confirm)
        y anulacion total del patch + aviso si el monitor bloquea (block). Devuelve
        (response, pending_patch). Cubierto por los golden N (block/force_strict).
        """
        safety_assessment = self.safety_monitor.scan(user_input, response)
        if pending_patch:
            pending_patch = PendingPatch(
                changes=pending_patch.changes,
                source_excerpt=pending_patch.source_excerpt,
                origin_request=user_input,
            )
            risk_decision = self.patcher.assess(pending_patch)
            confirmation_policy = risk_decision.confirmation_policy
            confirmation_token = risk_decision.confirmation_token
            if safety_assessment.escalation == "force_strict_confirm":
                confirmation_policy = "confirm_strict"
                confirmation_token = confirmation_token or (
                    pending_patch.paths[0] if pending_patch.paths else "confirm"
                )
            pending_patch = pending_patch.with_confirmation(
                risk_class=risk_decision.risk_class.value,
                confirmation_policy=confirmation_policy,
                confirmation_token=confirmation_token,
                safety_reasons=safety_assessment.reasons,
            )
        if safety_assessment.escalation == "block":
            pending_patch = None
            response = f"{response}\n\nAccion bloqueada por safety monitor:\n" + "\n".join(
                f"- {item}" for item in safety_assessment.reasons
            )
        return response, pending_patch

    def _apply_completion_checklist(
        self,
        *,
        response: str,
        pipeline_run: PipelineRun,
        effort_budget: EffortBudget,
        validation: ValidationResult,
        adversarial_review: AdversarialReviewResult | None,
        pending_patch: PendingPatch | None,
        nodes: list[str],
        revision_attempt: int,
        progress_callback: Callable[[ProgressUpdate], None] | None,
    ) -> str:
        """Fase R del checklist de cumplimiento xhigh (NX-09, extraida de run()).

        Solo aplica con evidence_ledger presente y budget que lo exige (xhigh):
        construye el checklist, lo fija en el ledger, anade el node
        `completion_checklist`, emite el progreso de cierre temprano si procede y
        lo adjunta a la respuesta. Sin ledger/budget devuelve la respuesta intacta.
        Cubierto por los golden xhigh (M-pass/M-revise) y test_xhigh_mode.
        """
        if pipeline_run.evidence_ledger is None or not effort_budget.requires_completion_checklist:
            return response
        checklist = build_completion_checklist(
            ledger=pipeline_run.evidence_ledger,
            validation=validation,
            adversarial=adversarial_review,
            requires_hypothesis_pass=effort_budget.requires_hypothesis_pass,
            requires_test_mapping=effort_budget.requires_test_mapping,
            pending_patch_paths=tuple(pending_patch.paths) if pending_patch else (),
        )
        pipeline_run.evidence_ledger.set_final_checklist(checklist)
        nodes.append("completion_checklist")
        if (
            validation.status == "PASS"
            and (adversarial_review is None or adversarial_review.status == "PASS")
            and (pipeline_run.evidence_ledger.confidence or 0.0) >= effort_budget.early_stop_confidence
        ):
            self._emit_progress(
                progress_callback,
                "validate",
                "XHIGH: cierre temprano autorizado por confianza alta y validacion PASS.",
                iteration=revision_attempt,
            )
        return self._append_completion_checklist(response, checklist)

    def _maybe_return_pending_plan(
        self,
        *,
        pipeline_run: PipelineRun,
        nodes: list[str],
    ) -> ResponseCycleResult | None:
        """Fase de early-return por plan pendiente (NX-09, extraida de run()).

        Si el pipeline dejo un pending_plan, fija el estado
        awaiting_plan_confirmation y devuelve el ResponseCycleResult terminal (con
        nodes=(...,'pending_plan'), pending_patch None y last_model_alias_used
        'none'); en caso contrario devuelve None y run() continua. Cambia el
        control-flow de run() (return temprano), por eso vive aparte. Cubierto por
        el golden test_pending_plan_early_return_golden.
        """
        if not pipeline_run.pending_plan:
            return None
        self._set_task_state(
            pipeline_run.task_state,
            status="awaiting_plan_confirmation",
            current_step="plan_approval",
            completed_steps=steps_through("plan"),
            extra_dynamic_context=("Hay un plan pendiente de aprobacion del usuario.",),
        )
        return ResponseCycleResult(
            response=self._render_pending_plan(pipeline_run.pending_plan),
            prompt_tokens=0,
            nodes=(*nodes, "pending_plan"),
            validation=ValidationResult(status="PASS"),
            pending_patch=None,
            pipeline_run=pipeline_run,
            last_task_state=self._last_task_state,
            last_model_alias_used="none",
            model_notice="",
            pending_plan=pipeline_run.pending_plan,
            context_windows=(),
        )

    def _build_result(
        self,
        *,
        response: str,
        prompt_tokens: int,
        nodes: list[str],
        validation: ValidationResult | None,
        pending_patch: PendingPatch | None,
        pipeline_run: PipelineRun,
        budget_input_tokens: int,
        budget_reasoning_tokens: int,
        budget_output_tokens: int,
        windows: tuple[ContextWindow, ...],
    ) -> ResponseCycleResult:
        # NX-09: ensamblado final del ResponseCycleResult extraido de run() (fase
        # `respond`). Construccion pura: mapea locales + estado mutable del ciclo
        # al payload; sin efectos secundarios. Guardado por la caracterizacion
        # golden de run().
        return ResponseCycleResult(
            response=response,
            prompt_tokens=prompt_tokens,
            nodes=tuple(nodes),
            validation=validation,
            pending_patch=pending_patch,
            pipeline_run=pipeline_run,
            last_task_state=self._last_task_state,
            last_model_alias_used=self._last_model_alias_used,
            model_notice=self._model_notice,
            budget_input_tokens=budget_input_tokens,
            budget_reasoning_tokens=budget_reasoning_tokens,
            budget_output_tokens=budget_output_tokens,
            prompt_prefix_hash=self._last_prompt_prefix_hash,
            prompt_prefix_stable=self._last_prompt_prefix_stable,
            context_windows=context_windows_payload(windows),
        )

    def _evaluate_review(
        self,
        *,
        pending_patch: PendingPatch | None,
        user_input: str,
        response: str,
        effective_mode: str,
        route: RouteDecision,
        retrieval: RetrievalPackage | None,
        validation: ValidationResult,
        nodes: list[str],
    ) -> ReviewDecision:
        """Fase de review tecnico (NX-09, extraida de run()).

        Calcula el impacto estructural del patch y lo evalua con review_agent.
        Devuelve la ReviewDecision y anade el node `review`. El MANEJO de la
        decision (REJECT/REVISE -> _set_task_state, pending_patch=None) se queda en
        run() por tocar estado/approvals.
        """
        # Vista C: impacto estructural del patch (None sin grafo listo -> drop-in).
        impact_report = self.patcher.impact_for(pending_patch) if pending_patch is not None else None
        review_decision = self.review_agent.evaluate(
            user_input=user_input,
            response=response,
            effective_mode=effective_mode,
            route_reason=route.reason,
            retrieval_paths=tuple(retrieval.selected_paths if retrieval else ()),
            pending_patch=pending_patch,
            validation=validation,
            impact_report=impact_report,
        )
        nodes.append("review")
        return review_decision

    def _handle_review_outcome(
        self,
        *,
        review_decision: ReviewDecision,
        response: str,
        pending_patch: PendingPatch | None,
        pipeline_run: PipelineRun,
        retrieval_paths: tuple[str, ...],
        revision_attempt: int,
    ) -> tuple[str, PendingPatch | None]:
        """Fase de manejo del review (NX-09, extraida de run()).

        REJECT -> estado `blocked`, respuesta de rechazo y pending_patch anulado.
        REVISE -> `review_warning`, sanitiza la respuesta y anade el resumen.
        Devuelve (response, pending_patch). Cubierto por el golden REJECT.
        """
        if review_decision.status == "REJECT":
            self.activity_logger.warning(f"Review tecnico rechazo la propuesta con score={review_decision.score}.")
            self._set_task_state(
                pipeline_run.task_state,
                status="blocked",
                current_step="review",
                completed_steps=steps_through("review"),
                extra_dynamic_context=(f"Review tecnico rechazo la propuesta con score {review_decision.score}/50.",),
                loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
            )
            response = self._render_rejected_review_response(review_decision)
            pending_patch = None
        elif review_decision.status == "REVISE":
            self._set_task_state(
                pipeline_run.task_state,
                status="review_warning",
                current_step="review",
                completed_steps=steps_through("review"),
                extra_dynamic_context=(f"Review tecnico marco advertencias con score {review_decision.score}/50.",),
                loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
            )
            response = self._sanitize_review_response(response, retrieval_paths)
            response = self._append_review_summary(response, review_decision)
        return response, pending_patch

    def _finalize_response_state(
        self,
        *,
        pending_patch: PendingPatch | None,
        review_decision: ReviewDecision,
        validation: ValidationResult,
        response: str,
        pipeline_run: PipelineRun,
        revision_attempt: int,
    ) -> str:
        """Fase de cierre de estado (NX-09, extraida de run()).

        Con patch pendiente -> `awaiting_patch_confirmation` + preview del patch.
        Sin patch y sin REJECT -> `final_status_and_context`. Devuelve la respuesta
        (con preview si aplica). Cubierto por los golden awaiting/clean.
        """
        if pending_patch:
            self.activity_logger.info("Patch propuesto para: " + ", ".join(pending_patch.paths))
            self._set_task_state(
                pipeline_run.task_state,
                status="awaiting_patch_confirmation",
                current_step="review",
                completed_steps=steps_through("review"),
                extra_dynamic_context=(
                    "Hay un patch pendiente de confirmacion explicita del usuario.",
                    "Usa /apply o responde 'Sí, aplicar' para escribir los cambios.",
                ),
                loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
            )
            response = self._append_patch_preview(response, pending_patch)
        elif review_decision.status != "REJECT":
            final_status, final_context = final_status_and_context(
                validation.status,
                review_status=review_decision.status,
            )
            self._set_task_state(
                pipeline_run.task_state,
                status=final_status,
                current_step="respond",
                completed_steps=steps_through("respond"),
                extra_dynamic_context=final_context,
                loop_iteration=max(pipeline_run.task_state.loop_iteration, revision_attempt),
            )
        return response

    def _assemble_context_text(
        self,
        *,
        active_context: str,
        retrieval: RetrievalPackage | None,
        route: RouteDecision,
        pipeline_run: PipelineRun,
        strategy_decision: StrategyDecision,
        learning_profile: LearningProfile,
        effort_budget: EffortBudget,
        user_input: str,
        effective_mode: str,
        nodes: list[str],
        lean_tool_loop: bool = False,
    ) -> tuple[str, VirtualizedContext]:
        """Fase de ensamblado de contexto (NX-09, extraida de run()).

        Compone context_text (active + retrieval + pipeline + dynamic + strategy +
        contract + virtualizado + deep-analysis + reflection) y construye la
        virtualizacion. Devuelve (context_text, virtualized) y muta `nodes`
        (gather/progress/strategy/execute/virtualize/deep_analysis/reflect). Sin
        `_set_task_state` ni approvals; cubierto por el golden de run(). Con
        ``lean_tool_loop`` la base es lean (#0223) y el bloque virtualizado no
        se incluye (la virtualizacion se construye igual para el recorder).
        """
        context_text = self._assemble_context_base(
            active_context=active_context,
            retrieval=retrieval,
            route=route,
            pipeline_run=pipeline_run,
            lean_tool_loop=lean_tool_loop,
        )
        targets = (*pipeline_run.interpretation.target_paths, *pipeline_run.interpretation.output_paths)
        scoped = self.prompt_composer.scoped_instruction_guidance(
            user_input, targets, max_chars=min(3000, self.settings.max_context_chars // 2)
        )
        if isinstance(scoped, str) and scoped:
            context_text = f"{scoped}\n\n{context_text}" if context_text else scoped
        if pipeline_run.deep_analysis_context:
            nodes.append("deep_analysis")
        if pipeline_run.task_state.dynamic_context:
            compressed_dynamic_context = self._compress_dynamic_context(pipeline_run.task_state.dynamic_context)
            context_text = "\n\n".join(
                part
                for part in [
                    context_text,
                    "Estado dinamico intra-tarea:\n" + "\n".join(f"- {item}" for item in compressed_dynamic_context),
                ]
                if part
            )
        nodes.append("gather_lean" if lean_tool_loop else "gather")
        if pipeline_run.progress_updates:
            nodes.append("progress")
        strategy = self._build_execution_strategy(
            user_input,
            retrieval,
            route,
            effective_mode,
            pipeline_run,
            strategy_decision,
        )
        if strategy:
            context_text = "\n\n".join(part for part in [context_text, "Plan de ejecucion local:", strategy] if part)
            nodes.append("strategy")
        if pipeline_run.plan.response_contract:
            context_text = "\n\n".join(
                part
                for part in [
                    context_text,
                    "Contrato de salida esperado:",
                    pipeline_run.plan.response_contract,
                ]
                if part
            )
            nodes.append("execute")
        virtualized = self.context_virtualizer.build(
            retrieval=retrieval,
            pipeline_run=pipeline_run,
            learning_profile=learning_profile,
            response_contract=pipeline_run.plan.response_contract,
            max_chars=min(self.settings.max_context_chars, 4200),
            reasoning_effort=route.reasoning_effort,
            evidence_ledger=pipeline_run.evidence_ledger,
            allow_multi_window_context=effort_budget.allow_multi_window_context,
        )
        if virtualized.assembled_context and not lean_tool_loop:
            context_text = "\n\n".join(
                part for part in [context_text, "Contexto virtualizado:", virtualized.assembled_context] if part
            )
            nodes.append("virtualize")
        if route.deep_analysis:
            analysis = self._deep_analysis_pass(user_input, context_text, effective_mode)
            context_text = "\n\n".join(part for part in [context_text, "Analisis intermedio:", analysis] if part)
            nodes.append("deep_analysis")
        reflection_note = self.prompt_composer.pre_call_reflection(
            user_input=user_input,
            retrieval_paths=tuple(retrieval.selected_paths if retrieval else ()),
            route=route,
            effective_mode=effective_mode,
            looks_like_error_trace=self.looks_like_error_trace,
        )
        if reflection_note:
            context_text = "\n\n".join(part for part in [context_text, reflection_note] if part)
        nodes.append("reflect")
        return context_text, virtualized

    def _generate_initial_response(
        self,
        *,
        strategy_decision: StrategyDecision,
        user_input: str,
        agent_query: str,
        effective_mode: str,
        route: RouteDecision,
        context_text: str,
        nodes: list[str],
        progress_callback: Callable[[ProgressUpdate], None] | None,
        stream_callback: Callable[[str], None] | None,
        attachment_context: AttachmentTurnContext | None = None,
    ) -> tuple[str, int, int, int, int]:
        """Fase call_model (NX-09, extraida de run()).

        Prepara los mensajes para el alias preferido; si el prompt no cabe en el
        presupuesto y el rebaseline a cloud esta permitido, recompone para
        cloud_fallback; llama al modelo. Devuelve
        (response, prompt_tokens, budget_input, budget_reasoning, budget_output).
        Muta `nodes` (prompt_rebaseline / call_model). El alias efectivo lo
        registra `_call_model` en `self._last_model_alias_used`.
        """
        initial_alias = strategy_decision.preferred_model_alias
        messages, prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens = (
            self._prepare_initial_messages(
                alias=initial_alias,
                nodes=nodes,
                progress_callback=progress_callback,
                user_input=user_input,
                agent_query=agent_query,
                effective_mode=effective_mode,
                route=route,
                context_text=context_text,
                attachment_context=attachment_context,
            )
        )
        model_alias_for_call = initial_alias
        if prompt_tokens > budget_input_tokens and self._cloud_rebaseline_allowed(initial_alias):
            self.activity_logger.info(
                "Rebaselining de prompt activado: se recompone para cloud_fallback por espacio insuficiente para razonar."
            )
            model_alias_for_call = "cloud_fallback"
            messages, prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens = (
                self._prepare_messages_for_alias(
                    alias=model_alias_for_call,
                    user_input=user_input,
                    agent_query=agent_query,
                    effective_mode=effective_mode,
                    route=route,
                    context_text=context_text,
                    attachment_context=attachment_context,
                )
            )
            nodes.append("prompt_rebaseline")
        self._emit_progress(
            progress_callback,
            "model",
            f"Generando respuesta con {model_alias_for_call}...",
        )
        # Ola C2: loop de tools del turno cuando el alias las habla; sin pasos
        # de tools la secuencia de nodos no cambia (goldens intactos). El loop
        # emite ProgressUpdate(tool_loop) y streamea su final (#0223).
        tool_result = run_turn_tool_loop_result(
            self,
            messages=messages,
            alias=model_alias_for_call,
            reasoning_effort=route.reasoning_effort,
            effective_mode=effective_mode,
            attachment_context=attachment_context,
            budgets=(prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens),
            nodes=nodes,
            progress_callback=progress_callback,
            stream_callback=stream_callback,
        )
        if tool_result is not None:
            return tool_result
        response = self._call_model(
            messages,
            model_alias_for_call,
            prefer_cloud_fallback=route.prefer_cloud_fallback or model_alias_for_call == "cloud_fallback",
            task_reason=route.reason
            if model_alias_for_call != "cloud_fallback"
            else "espacio_insuficiente_para_razonar",
            fallback_message_builder=lambda alias: self._prepare_messages_for_alias(
                alias=alias,
                user_input=user_input,
                agent_query=agent_query,
                effective_mode=effective_mode,
                route=route,
                context_text=context_text,
                attachment_context=attachment_context,
            )[0],
            stream_callback=stream_callback,
            attachment_context=attachment_context,
        )
        nodes.append("call_model")
        return response, prompt_tokens, budget_input_tokens, budget_reasoning_tokens, budget_output_tokens

    @staticmethod
    def _repair_budget(reasoning_effort: ReasoningEffort) -> int:
        return effort_to_budget(reasoning_effort).repair_attempts

    _append_validation_failure_diagnostic = staticmethod(append_validation_failure_diagnostic)

    @staticmethod
    def _emit_progress(
        callback: Callable[[ProgressUpdate], None] | None,
        stage: str,
        message: str,
        *,
        iteration: int = 0,
    ) -> None:
        if callback:
            callback(ProgressUpdate(stage=stage, message=message, iteration=iteration))

    def revise_response(
        self,
        *,
        user_input: str,
        response: str,
        validation: ValidationResult,
        route: RouteDecision,
        effective_mode: str,
        context_text: str,
        evidence_paths: tuple[str, ...] = (),
        stream_callback: Callable[[str], None] | None = None,
    ) -> str:
        return response_cycle_revision.revise_response(
            self,
            user_input=user_input,
            response=response,
            validation=validation,
            route=route,
            effective_mode=effective_mode,
            context_text=context_text,
            evidence_paths=evidence_paths,
            stream_callback=stream_callback,
        )

    def _safe_revise_response(
        self,
        *,
        user_input: str,
        response: str,
        validation: ValidationResult,
        route: RouteDecision,
        effective_mode: str,
        context_text: str,
        evidence_paths: tuple[str, ...] = (),
        progress_callback: Callable[[ProgressUpdate], None] | None = None,
        revision_attempt: int = 0,
        stream_callback: Callable[[str], None] | None = None,
    ) -> tuple[str, ValidationResult | None]:
        return response_cycle_revision.safe_revise_response(
            self,
            user_input=user_input,
            response=response,
            validation=validation,
            route=route,
            effective_mode=effective_mode,
            context_text=context_text,
            evidence_paths=evidence_paths,
            progress_callback=progress_callback,
            revision_attempt=revision_attempt,
            stream_callback=stream_callback,
            completed_steps=steps_through("validate"),
        )

    def _set_task_state(
        self,
        base_state: TaskRuntimeState | None,
        *,
        status: str,
        current_step: str,
        completed_steps: tuple[str, ...] | None = None,
        extra_dynamic_context: tuple[str, ...] = (),
        loop_iteration: int | None = None,
    ) -> None:
        seed = (
            base_state
            or self._last_task_state
            or TaskRuntimeState(
                status="running",
                current_step="interpret",
                loop_iteration=0,
            )
        )
        dynamic_context = list(seed.dynamic_context)
        for item in extra_dynamic_context:
            if item and item not in dynamic_context:
                dynamic_context.append(item)
        self._last_task_state = TaskRuntimeState(
            status=status,
            current_step=current_step,
            loop_iteration=seed.loop_iteration if loop_iteration is None else loop_iteration,
            read_paths=seed.read_paths,
            completed_steps=completed_steps or seed.completed_steps,
            subtasks=seed.subtasks,
            dynamic_context=tuple(dynamic_context),
        )
