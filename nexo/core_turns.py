from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexo import core_turn_config, core_turn_failures, core_turn_helpers
from nexo.action_bridge import turn_action_to_job_action
from nexo.actions import ActionRegistry, AgentExecutionContext
from nexo.agent_loop import AgentLoop as DefaultAgentLoop
from nexo.agent_loop import AgentLoopResult
from nexo.attachment_derived import local_semantic_analyzer_for
from nexo.attachment_turn_context import AttachmentTurnContext, AttachmentTurnContextBuilder
from nexo.context_mentions import parse_mentions
from nexo.contracts import AgentGoal, AgentRuntimeState, ReasoningEffort
from nexo.conversation_attachments import AttachmentRef, ConversationAttachmentStore
from nexo.execution_capabilities import bounded_turn
from nexo.intent_classifier import IntentClassification, IntentKind, classify_for_mission_mode, normalize_user_text
from nexo.model_caller import CloudFallbackApprovalRequired
from nexo.model_routing_trace import record_focus
from nexo.ollama_client import ChatClientError
from nexo.patcher import PendingPatch
from nexo.pipeline import PipelineRun
from nexo.redaction import redact_sensitive_text
from nexo.router import TaskRouter
from nexo.skills.execution import scoped_skill_turn
from nexo.tool_execution_fences import turn_test_workspace
from nexo.turn_mention_context import build_turn_mention_context
from nexo.validator import ValidationResult

LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from nexo.activity import ActivityLogger
    from nexo.agent_runtime import AgentRuntime
    from nexo.autonomy import MissionController
    from nexo.commands import CommandContext, CommandResult, LocalCommandHandler
    from nexo.config import Settings
    from nexo.conversation_scope import ConversationScope, ConversationScopeStore
    from nexo.exchange_recorder import ExchangeRecorder
    from nexo.intent_classifier import IntentClassifier
    from nexo.inventory import ProjectInventory
    from nexo.jobs import AgentJob
    from nexo.learning import LearningProfile
    from nexo.model_caller import ModelCaller
    from nexo.models import ModelRegistry
    from nexo.operational_memory import OperationalMemory
    from nexo.patcher import RepoPatcher
    from nexo.pipeline import AgentPipeline, PipelineInterpretation
    from nexo.project_context import ProjectContextManager
    from nexo.prompting import PromptComposer
    from nexo.replay import TaskReplayEngine
    from nexo.response_cycle import ResponseCycle
    from nexo.response_cycle_result import ResponseCycleResult
    from nexo.retrieval import RetrievalPackage
    from nexo.router import RouteDecision
    from nexo.session import SessionManager
    from nexo.shell_runner import SafeShellRunner
    from nexo.storage import JsonlStore
    from nexo.strategy import StrategySelector
    from nexo.tool_evidence import OperationalClaimDecision, OperationalClaimGuard, ToolEvidenceLedger
    from nexo.tool_execution_fences import TurnValidationAction
    from nexo.tools import AgentToolRegistry
    from nexo.validator import ResponseValidator


class CoreTurnProcessingMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos aportados por la clase host efectiva (ChatbotEngine, via TurnCoordinator).
        settings: Settings
        client: object
        project_context: ProjectContextManager
        activity_logger: ActivityLogger
        inventory: ProjectInventory
        pipeline: AgentPipeline
        patcher: RepoPatcher
        validator: ResponseValidator
        shell_runner: SafeShellRunner
        prompt_composer: PromptComposer
        strategy_selector: StrategySelector
        replay_engine: TaskReplayEngine
        response_cycle: ResponseCycle
        session: SessionManager
        model_caller: ModelCaller
        agent_runtime: AgentRuntime
        command_handler: LocalCommandHandler
        intent_classifier: IntentClassifier
        mission_controller: MissionController
        exchange_recorder: ExchangeRecorder
        operational_claim_guard: OperationalClaimGuard
        operational_memory: OperationalMemory
        model_registry: ModelRegistry
        tool_registry: AgentToolRegistry
        tool_evidence_ledger: ToolEvidenceLedger | None
        workflow_store: JsonlStore
        learning_profile: LearningProfile
        active_context: str
        mode: str
        deep_analysis_enabled: bool
        show_reasoning: bool
        conversation_scope: ConversationScope | None
        conversation_scope_store: ConversationScopeStore | None

        # Metodos aportados por un mixin hermano (CoreRuntimeSupportMixin).
        def _apply_command_result(self, result: CommandResult, user_input: str) -> None: ...
        def _build_command_context(self, patch_retry_count: int) -> CommandContext: ...
        def _handle_context_drift(self) -> None: ...
        def _handle_local_path_input(self, user_input: str) -> str | None: ...
        def _add_working_directory(self, directory: Path) -> str: ...
        def _open_project(self, project_path: Path) -> str: ...
        def _refresh_learning_profile(self, *, force: bool = False) -> LearningProfile: ...
        @staticmethod
        def _normalize_agent_query(user_input: str) -> str: ...

    @staticmethod
    def _agent_loop_cls():
        try:
            from nexo import core as core_module

            patched = getattr(core_module, "AgentLoop", None)
            if patched is not None:
                return patched
        except Exception:
            LOGGER.debug("No se pudo resolver AgentLoop parcheado; se usa el default", exc_info=True)
            pass
        return DefaultAgentLoop

    @staticmethod
    def _runtime_actions_from_prepass_state(state: AgentRuntimeState | None) -> tuple[dict[str, Any], ...]:
        if state is None:
            return ()
        bridged: list[dict[str, Any]] = []
        for action in state.completed_actions:
            try:
                runtime_action = turn_action_to_job_action(action)
            except ValueError as exc:
                bridged.append(
                    {
                        "bridge_status": "error",
                        "name": action.name,
                        "error": redact_sensitive_text(str(exc), 600),
                    }
                )
                continue
            payload = runtime_action.to_dict()
            payload["bridge_status"] = "ok"
            bridged.append(payload)
        return tuple(bridged)

    @bounded_turn
    @scoped_skill_turn
    def process(
        self,
        user_input: str,
        progress_callback=None,
        stream_callback=None,
        *,
        attachment_ids: Sequence[str] = (),
        mission_mode: str | None = None,
    ) -> str:
        # Un token de confirmacion estricta EXACTO gana sobre la clasificacion de
        # intencion. Los tokens confirm_strict suelen ser PATHS (risk_policy) y un
        # path como ".../status_x.py" contiene "status" -> el clasificador lo
        # desviaria a /status (o un token == palabra de control -> /cancel), y el
        # pending nunca se aplicaria. Se enruta a _process_turn, cuyo
        # _try_handle_command(user_input) chequea _matches_strict_confirmation primero.
        # Attachment IDs remain typed capabilities end-to-end.  Do not coerce,
        # drop or reinterpret malformed values here; the conversation store is
        # the authority that validates both ID shape and ownership.
        normalized_attachment_ids = tuple(attachment_ids)

        classification_input = (
            user_input
            if user_input.strip() or not normalized_attachment_ids
            else "Analiza los archivos adjuntos y presenta los hallazgos relevantes."
        )
        intent = classify_for_mission_mode(self.intent_classifier, classification_input, mission_mode)
        if normalized_attachment_ids and intent.kind != IntentKind.AUTONOMOUS_MISSION:
            return self._process_turn(
                user_input,
                classified_intent=intent,
                progress_callback=progress_callback,
                stream_callback=stream_callback,
                attachment_ids=normalized_attachment_ids,
            )
        if self._input_matches_strict_pending(user_input):
            return self._process_turn(
                user_input,
                classified_intent=classify_for_mission_mode(self.intent_classifier, user_input, mission_mode),
                progress_callback=progress_callback,
                stream_callback=stream_callback,
            )
        if intent.kind == IntentKind.CONTROL_REQUEST and not user_input.strip().startswith("/"):
            return self._process_natural_control(user_input, intent, stream_callback=stream_callback)
        if intent.kind == IntentKind.APPROVAL_RESPONSE:
            return self._process_approval_response(user_input, stream_callback=stream_callback)
        if intent.kind == IntentKind.AUTONOMOUS_MISSION:
            result = self.mission_controller.run(
                user_input,
                intent,
                executor=lambda mission: self._process_turn(
                    user_input,
                    classified_intent=intent,
                    mission_id=mission.mission_id,
                    attachment_ids=normalized_attachment_ids,
                    progress_callback=progress_callback,
                    stream_callback=stream_callback,
                ),
            )
            return result.rendered
        if intent.kind == IntentKind.ASSISTED_ANALYSIS:
            return self._process_turn(
                user_input,
                classified_intent=intent,
                progress_callback=progress_callback,
                stream_callback=stream_callback,
            )
        return self._process_turn(
            user_input,
            classified_intent=intent,
            progress_callback=progress_callback,
            stream_callback=stream_callback,
        )

    def _input_matches_strict_pending(self, user_input: str) -> bool:
        """True si hay un pending confirm_strict cuyo token coincide EXACTO con la
        entrada. Espeja el chequeo del command handler (_matches_strict_confirmation)
        para que un token que es un path o una palabra de control no sea desviado
        por el clasificador de intencion antes de aplicarse."""

        from nexo.approval_tokens import matches_strict_token

        # getattr: pending_action lo aporta la clase host (no se asigna en este
        # mixin), asi que pyright no lo ve como atributo directo.
        for pending in (getattr(self, "pending_patch", None), getattr(self, "pending_action", None)):
            if pending is None:
                continue
            if getattr(pending, "confirmation_policy", "") != "confirm_strict":
                continue
            if matches_strict_token(user_input, getattr(pending, "confirmation_token", "")):
                return True
        return False

    def _process_natural_control(self, user_input: str, intent: IntentClassification, *, stream_callback=None) -> str:
        lowered = normalize_user_text(user_input)
        if any(marker in lowered for marker in ("como va", "que falta", "estado", "status", "aprobaciones")):
            result = self._try_handle_command("/status", self._build_command_context(self.patch_retry_count))
            if result.handled:
                self._apply_command_result(result, "/status")
                return result.user_message or "Estado no disponible."
        if "init" in intent.expected_actions:
            result = self._try_handle_command("/init", self._build_command_context(self.patch_retry_count))
            if result.handled:
                self._apply_command_result(result, "/init")
                self.prompt_composer.reload_project_instructions()
                return result.user_message or "NEXO.md inicializado."
        return self._process_turn(
            user_input,
            classified_intent=self.intent_classifier.classify(user_input),
            stream_callback=stream_callback,
        )

    def _process_approval_response(self, user_input: str, *, stream_callback=None) -> str:
        lowered = normalize_user_text(user_input)
        command = "/cancel" if lowered in {"cancela", "cancelar", "deten", "detenlo", "para", "stop"} else "/approve"
        result = self._try_handle_command(command, self._build_command_context(self.patch_retry_count))
        if result.handled:
            self._apply_command_result(result, command)
            message = result.user_message or "Accion procesada."
            if result.inject_followup:
                self.activity_logger.progress(result.followup_progress_message or "Procesando follow-up automatico.")
                try:
                    return self._process_turn(
                        result.inject_followup,
                        patch_retry_count=self.patch_retry_count,
                        stream_callback=stream_callback,
                    )
                finally:
                    self._discard_cloud_followup_grant(result.cloud_grant_attempt_id)
            if "No hay ninguna aprobacion" not in message and "No habia acciones pendientes" not in message:
                return message
        if lowered in {"continua", "sigue", "hazlo"} and self.agent_runtime:
            advanced = self.agent_runtime.run_next()
            if advanced:
                status = self._try_handle_command("/status", self._build_command_context(self.patch_retry_count))
                if status.handled:
                    return status.user_message or f"Continue: {advanced.job_id} -> {advanced.status}"
                return f"Continue: {advanced.job_id} -> {advanced.status}"
            return "No hay ninguna mision lista para continuar."
        return "No hay ninguna aprobacion o cancelacion pendiente."

    def _try_handle_command(self, user_input: str, context, *, allow_legacy: bool = False):
        try:
            return self.command_handler.try_handle(user_input, context, allow_legacy=allow_legacy)
        except TypeError as exc:
            if "allow_legacy" not in str(exc):
                raise
            return self.command_handler.try_handle(user_input, context)

    def _discard_cloud_followup_grant(self, attempt_id: str) -> None:
        if not attempt_id:
            return
        discard = getattr(getattr(self, "model_caller", None), "discard_cloud_fallback_grant", None)
        if callable(discard):
            discard(attempt_id)

    @bounded_turn
    def _process_turn(
        self,
        user_input: str,
        *,
        patch_retry_count: int | None = None,
        approved_plan=None,
        classified_intent: IntentClassification | None = None,
        mission_id: str = "",
        progress_callback=None,
        stream_callback=None,
        attachment_ids: Sequence[str] = (),
    ) -> str:
        history_user_input = user_input
        has_mentions = bool(parse_mentions(history_user_input).specs)
        attachment_context: AttachmentTurnContext | None = None
        if attachment_ids:
            attachment_context = self._build_attachment_turn_context(user_input, attachment_ids)
            history_user_input = attachment_context.history_user_input
            user_input = attachment_context.processing_input
        effective_patch_retry_count = self.patch_retry_count if patch_retry_count is None else patch_retry_count
        local_path_response = None if attachment_context or has_mentions else self._handle_local_path_input(user_input)
        if local_path_response is not None:
            return local_path_response
        self._handle_context_drift()
        if approved_plan is None and attachment_context is None:
            pending_response = self.session.handle_pending_plan_response(
                user_input,
                lambda pending: self._process_turn(
                    self.session.approved_plan_query(pending),
                    approved_plan=pending,
                    progress_callback=progress_callback,
                    stream_callback=stream_callback,
                ),
            )
            if pending_response is not None:
                return pending_response
        agent_query = self._normalize_agent_query(user_input)
        from nexo.credentials import scrub_secret_arguments

        self.activity_logger.info(f"Entrada del usuario: {scrub_secret_arguments(user_input)}")
        self._refresh_learning_profile()
        command_result = (
            self._try_handle_command(
                user_input,
                self._build_command_context(effective_patch_retry_count),
            )
            if attachment_context is None
            else None
        )
        if command_result is not None and command_result.handled:
            if command_result.open_project_path:
                return self._open_project(Path(command_result.open_project_path))
            if command_result.add_working_directory_path:
                return self._add_working_directory(Path(command_result.add_working_directory_path))
            self._apply_command_result(command_result, user_input)
            if command_result.inject_followup:
                self.activity_logger.progress(
                    command_result.followup_progress_message or "Procesando follow-up automatico."
                )
                try:
                    return self._process_turn(
                        command_result.inject_followup,
                        patch_retry_count=self.patch_retry_count,
                        progress_callback=progress_callback,
                        stream_callback=stream_callback,
                    )
                finally:
                    self._discard_cloud_followup_grant(command_result.cloud_grant_attempt_id)
            return command_result.user_message or "Accion ejecutada."

        retry_prompt = self.replay_engine.build_retry_prompt(user_input) if attachment_context is None else ""
        if retry_prompt:
            agent_query = retry_prompt
            user_input = retry_prompt
            self.activity_logger.info("Replay de tarea fallida activado por trigger de reintento.")
        elif self.replay_engine.is_retry_trigger(user_input):
            return "No hay una tarea fallida reciente para reintentar."

        manual_effort = self._configured_reasoning_effort()
        route = TaskRouter(model_registry=self.model_registry).route(
            agent_query,
            current_mode=self.mode,
            deep_analysis_enabled=self.deep_analysis_enabled,
            profile=self.learning_profile,
            manual_reasoning_effort=manual_effort,
        )
        if (attachment_context is not None or has_mentions) and route.deterministic_response:
            route = replace(route, deterministic_response=None)
        effective_mode = self.mode if self.session.mode_is_pinned else (route.mode_override or self.mode)
        snapshot_settings = getattr(getattr(self, "conversation_model_turn_snapshot", None), "settings", None)
        record_focus(effective_mode, getattr(snapshot_settings, "model_target_id", None))
        if route.deterministic_response:
            structural = self.inventory.answer_structural_query(agent_query.lower())
            response = structural or route.deterministic_response
            self.exchange_recorder.record(
                user_input=user_input,
                response=response,
                route=route,
                effective_mode=effective_mode,
                retrieval=None,
                model_alias="none",
                prompt_tokens=0,
                workflow_nodes=["router"],
                validation=ValidationResult(status="PASS"),
            )
            self.reasoning_effort_override = ""
            self.session.save()
            return response

        interpretation = self.pipeline.interpret(agent_query, route, effective_mode)
        strategy_decision = self.strategy_selector.select(interpretation, route, self.learning_profile)
        turn_job = self.agent_runtime.start_turn_job(
            kind=interpretation.kind,
            objective=interpretation.effective_query or agent_query,
            # AgentJob requires a non-empty operational query.  Attachment-only
            # turns use the neutral processing instruction here while the
            # conversation message recorded below remains intentionally blank.
            input_query=history_user_input or user_input,
            affected_paths=self._job_affected_paths_from_interpretation(interpretation),
            priority=self._job_priority_for_route(route),
            autonomous=bool(classified_intent and classified_intent.kind == IntentKind.AUTONOMOUS_MISSION),
            mission_mode=(classified_intent.mission_mode if classified_intent else ""),
            expected_actions=(classified_intent.expected_actions if classified_intent else ()),
        )
        self.response_cycle.current_job_id = turn_job.job_id
        self.response_cycle.current_mission_id = mission_id
        if hasattr(self.pipeline, "current_job_id"):
            self.pipeline.current_job_id = turn_job.job_id
        if hasattr(self.pipeline, "current_mission_id"):
            self.pipeline.current_mission_id = mission_id
        mention_context = build_turn_mention_context(
            self.project_context,
            self.inventory,
            history_user_input,
            max_tokens=self.settings.max_context_tokens,
            max_chars=min(self.settings.max_context_chars, 4200),
            turn_id=turn_job.job_id,
        )
        turn_active_context = "\n\n".join(part for part in (mention_context, self.active_context) if part)
        retrieval = self.response_cycle.build_retrieval_context(
            agent_query,
            effective_mode,
            route.requires_retrieval,
            strategy_decision,
            interpretation,
            active_context=turn_active_context,
            learning_profile=self.learning_profile,
        )
        agent_loop_result = self._run_agentic_prepass(
            user_input=user_input,
            agent_query=agent_query,
            route=route,
            effective_mode=effective_mode,
            interpretation=interpretation,
            strategy_decision=strategy_decision,
            retrieval=retrieval,
            job_id=turn_job.job_id,
            mission_id=mission_id,
            expected_actions=(classified_intent.expected_actions if classified_intent else ()),
        )
        active_context_for_cycle: str = turn_active_context
        if agent_loop_result and agent_loop_result.gathered_context:
            active_context_for_cycle = "\n\n".join(
                part
                for part in [
                    active_context_for_cycle,
                    "Contexto agentic observado antes de la respuesta:",
                    agent_loop_result.gathered_context,
                ]
                if part
            )
        try:
            with turn_test_workspace(
                turn_job.job_id,
                turn_job.artifacts.get("workspace_lock_result"),
                lock_required=bool(turn_job.affected_paths),
            ) as turn_workspace:
                cycle_result = self.response_cycle.run(
                    user_input,
                    agent_query,
                    retrieval,
                    route,
                    effective_mode,
                    active_context=active_context_for_cycle,
                    learning_profile=self.learning_profile,
                    last_task_state=self.last_task_state,
                    strategy_decision=strategy_decision,
                    interpretation=interpretation,
                    deep_analysis_enabled=self.deep_analysis_enabled,
                    approved_plan=approved_plan,
                    show_reasoning=self.show_reasoning,
                    progress_callback=progress_callback,
                    stream_callback=stream_callback,
                    job_id=turn_job.job_id,
                    mission_id=mission_id,
                    attachment_context=attachment_context,
                )
        except CloudFallbackApprovalRequired as exc:
            return self._handle_cloud_fallback_approval_required(
                turn_job=turn_job,
                approval_required=exc,
                interpretation=interpretation,
                pipeline_run=None,
            )
        except ChatClientError as exc:
            return self._handle_model_provider_failure(
                turn_job=turn_job,
                error=exc,
                interpretation=interpretation,
                route=route,
                retrieval=retrieval,
            )
        self.last_task_state = cycle_result.last_task_state
        self.last_model_alias_used = cycle_result.last_model_alias_used
        self.model_notice = cycle_result.model_notice
        response = cycle_result.response
        claim_decision = self.operational_claim_guard.validate(
            response,
            self.tool_evidence_ledger,
            job_id=turn_job.job_id,
            mission_id=mission_id,
        )
        if self.tool_evidence_ledger:
            # El registro de evidencia es best-effort: una rotacion/append del ledger
            # (p.ej. PermissionError al rotar en Windows o una carrera de escritura
            # concurrente) no debe abortar un turno ya resuelto ni descartar la respuesta.
            try:
                self.tool_evidence_ledger.record_response_guard(
                    ok=claim_decision.allowed,
                    missing_claims=claim_decision.missing_claims,
                    workspace=self.project_context.profile.root_path,
                    source="response_cycle",
                    job_id=turn_job.job_id,
                    mission_id=mission_id,
                )
            except Exception as exc:
                self.activity_logger.warning(f"No se pudo registrar la evidencia del guard de respuesta: {exc}")
        if not claim_decision.allowed:
            response = claim_decision.response
        prompt_tokens = cycle_result.prompt_tokens
        workflow_nodes = list(cycle_result.nodes)
        if agent_loop_result:
            workflow_nodes = ["agent_goal", "agent_loop", *workflow_nodes]
        validation = cycle_result.validation or ValidationResult(status="PASS")
        if not claim_decision.allowed:
            validation = ValidationResult(
                status="REVISE",
                issues=(*validation.issues, *claim_decision.missing_claims),
                guidance=(
                    *validation.guidance,
                    "No evidence, no operational claim: usa tools reales o reformula como respuesta parcial.",
                ),
            )
        cycle_pending_patch = cycle_result.pending_patch
        agentic_pending_patch = agent_loop_result.pending_patch if agent_loop_result else None
        pending_patch = cycle_pending_patch or agentic_pending_patch
        pending_patch_source = (
            "response_cycle" if cycle_pending_patch else ("turn_agentic_prepass" if agentic_pending_patch else "")
        )
        patch_conflict = bool(cycle_pending_patch and agentic_pending_patch)
        prepass_runtime_actions = self._runtime_actions_from_prepass_state(
            agent_loop_result.final_state if agent_loop_result else None
        )
        pipeline_run = cycle_result.pipeline_run
        if pipeline_run:
            self.last_pipeline_run = pipeline_run
        if cycle_result.pending_plan:
            self.pending_plan = cycle_result.pending_plan
            self.session.save()
        if cycle_pending_patch:
            self.pending_patch = cycle_pending_patch
            self.patch_retry_count = effective_patch_retry_count
        elif agentic_pending_patch and self.pending_patch is None:
            self.pending_patch = agentic_pending_patch
            self.patch_retry_count = effective_patch_retry_count
        elif self.pending_patch is None:
            self.patch_retry_count = 0
        self._record_turn(
            turn_job=turn_job,
            cycle_result=cycle_result,
            pending_patch=pending_patch,
            workflow_nodes=workflow_nodes,
            mission_id=mission_id,
            classified_intent=classified_intent,
            prepass_runtime_actions=prepass_runtime_actions,
            pending_patch_source=pending_patch_source,
            patch_conflict=patch_conflict,
            validation=validation,
            retrieval=retrieval,
            pipeline_run=pipeline_run,
            interpretation=interpretation,
            agent_loop_result=agent_loop_result,
            claim_decision=claim_decision,
            response=response,
            prompt_tokens=prompt_tokens,
            route=route,
            effective_mode=effective_mode,
            user_input=history_user_input,
            attachment_refs=(attachment_context.attachment_refs if attachment_context else ()),
            turn_validation_actions=tuple(turn_workspace.actions),
        )
        if cycle_result.pending_plan is None:
            self.reasoning_effort_override = ""
            self.session.save()
        # WIRING:P3
        from nexo.hooks import run_turn_end_hooks

        run_turn_end_hooks(
            self.project_context,
            turn_job_id=turn_job.job_id,
            effective_mode=effective_mode,
            shell_runner=self.shell_runner,
        )
        return response

    def _record_turn(
        self,
        *,
        turn_job: AgentJob,
        cycle_result: ResponseCycleResult,
        pending_patch: PendingPatch | None,
        workflow_nodes: list[str],
        mission_id: str,
        classified_intent: IntentClassification | None,
        prepass_runtime_actions: tuple[dict[str, Any], ...],
        pending_patch_source: str,
        patch_conflict: bool,
        validation: ValidationResult,
        retrieval: RetrievalPackage | None,
        pipeline_run: PipelineRun | None,
        interpretation: PipelineInterpretation,
        agent_loop_result: AgentLoopResult | None,
        claim_decision: OperationalClaimDecision,
        response: str,
        prompt_tokens: int,
        route: RouteDecision,
        effective_mode: str,
        user_input: str,
        attachment_refs: tuple[AttachmentRef, ...] = (),
        turn_validation_actions: tuple[TurnValidationAction, ...] = (),
    ) -> None:
        """Fase de registro del turno (NX-09, extraida de _process_turn).

        Calcula la metadata (llm_usage, tool evidence) y PERSISTE el resultado:
        attach_cycle_result (job store) + exchange_recorder.record (memoria). NO
        muta el estado del engine (self.pending_patch/last_task_state/...): esa
        sync se queda en _process_turn (superficie de approvals). Los flags
        awaiting_approval/blocked/failed se derivan aqui y se pasan como kwargs.
        """
        model_alias_used = self.last_model_alias_used or route.model_alias
        last_call = self.model_caller.last_call_result
        resolved_profile = self.model_registry.get(model_alias_used)
        llm_usage = {
            "estimated_tokens": int(prompt_tokens + (last_call.output_tokens if last_call else 0)),
            "prompt_tokens": int(last_call.prompt_tokens if last_call else prompt_tokens),
            "output_tokens": int(last_call.output_tokens if last_call else 0),
            "latency_ms": int(last_call.latency_ms if last_call else 0),
            "tokens_per_second": float(last_call.tokens_per_second if last_call else 0.0),
        }
        required_tools = self._required_tools_for_expected_actions(
            classified_intent.expected_actions if classified_intent else ()
        )
        evidence_summary = (
            self.tool_evidence_ledger.summarize(
                registered_tools=[spec.name for spec in self.tool_registry.specs],
                required_tools=required_tools,
                job_id=turn_job.job_id,
                mission_id=mission_id,
            ).to_dict()
            if self.tool_evidence_ledger
            else {}
        )
        self.agent_runtime.attach_cycle_result(
            turn_job.job_id,
            plan=cycle_result.pending_plan.to_dict() if cycle_result.pending_plan else None,
            pending_patch=pending_patch.to_dict() if pending_patch else None,
            task_state=cycle_result.last_task_state.to_dict() if cycle_result.last_task_state else None,
            artifacts={
                "workflow_nodes": workflow_nodes,
                "context_used_tokens": prompt_tokens,
                "context_limit_tokens": cycle_result.budget_input_tokens,
                "agentic_layer": "turn_prepass",
                "mission_id": mission_id,
                "intent_kind": classified_intent.kind.value if classified_intent else "",
                "mission_mode": (
                    classified_intent.mission_mode
                    if classified_intent and classified_intent.mission_mode
                    else str(turn_job.artifacts.get("mission_mode", ""))
                ),
                "mission_mode_hint": classified_intent.mode_hint if classified_intent else "",
                "expected_actions": list(classified_intent.expected_actions if classified_intent else ()),
                "risk_hint": classified_intent.risk_hint if classified_intent else "",
                "project_instruction_source": (
                    self.prompt_composer.project_instruction_source.filename
                    if self.prompt_composer.project_instruction_source
                    else ""
                ),
                "project_instruction_path": (
                    self.prompt_composer.project_instruction_source.path
                    if self.prompt_composer.project_instruction_source
                    else ""
                ),
                "autonomous_mission": bool(
                    classified_intent and classified_intent.kind == IntentKind.AUTONOMOUS_MISSION
                ),
                "persistent_job_bridge": {
                    "turn_job_id": turn_job.job_id,
                    "prepass_state_source": "session.last_agent_state",
                    "prepass_action_adapter": "nexo.action_bridge",
                    "prepass_completed_actions_runtime": list(prepass_runtime_actions),
                    "patch_source_policy": "response_cycle_precedes_turn_prepass",
                    "pending_patch_source": pending_patch_source,
                    "patch_conflict": patch_conflict,
                },
                "validation_status": validation.status,
                "validation_issues": list(validation.issues),
                "model_alias": model_alias_used,
                "model_provider": (
                    last_call.provider
                    if last_call and last_call.provider
                    else (resolved_profile.provider if resolved_profile else "")
                ),
                "model_name": (
                    last_call.model
                    if last_call and last_call.model
                    else (resolved_profile.model if resolved_profile else "")
                ),
                "model_selection_mode": (
                    last_call.selection_mode
                    if last_call and last_call.selection_mode
                    else self.model_registry.selection.mode
                ),
                "fallback_used": bool(last_call.fallback_used) if last_call else False,
                "llm_usage": llm_usage,
                "selected_paths": list(retrieval.selected_paths if retrieval else ()),
                "pipeline_kind": pipeline_run.interpretation.kind if pipeline_run else interpretation.kind,
                "agent_goal": agent_loop_result.goal.to_dict() if agent_loop_result else {},
                "agent_state": agent_loop_result.final_state.to_dict() if agent_loop_result else {},
                "agent_actions": [result.action_name for result in agent_loop_result.action_results]
                if agent_loop_result
                else [],
                "tool_evidence": evidence_summary,
                "required_tools": list(required_tools),
                "operational_claims_allowed": claim_decision.allowed,
                "operational_claims_missing": list(claim_decision.missing_claims),
            },
            affected_paths=self._job_affected_paths_from_cycle(interpretation, pipeline_run, pending_patch),
            final_result=response[:1200],
            awaiting_approval=bool(cycle_result.pending_plan or pending_patch),
            blocked=(cycle_result.last_task_state.status == "blocked" if cycle_result.last_task_state else False),
            failed=str(validation.status).upper() in {"FAIL", "FAILED"},
            turn_validation_actions=turn_validation_actions,
        )
        self.exchange_recorder.record(
            user_input=user_input,
            response=response,
            route=route,
            effective_mode=effective_mode,
            retrieval=retrieval,
            model_alias=model_alias_used,
            prompt_tokens=prompt_tokens,
            workflow_nodes=workflow_nodes,
            validation=validation,
            pipeline_run=pipeline_run,
            budget_input_tokens=cycle_result.budget_input_tokens,
            budget_reasoning_tokens=cycle_result.budget_reasoning_tokens,
            budget_output_tokens=cycle_result.budget_output_tokens,
            prompt_prefix_hash=cycle_result.prompt_prefix_hash,
            prompt_prefix_stable=cycle_result.prompt_prefix_stable,
            context_windows=cycle_result.context_windows,
            job_id=turn_job.job_id,
            model_provider=(
                last_call.provider
                if last_call and last_call.provider
                else (resolved_profile.provider if resolved_profile else "")
            ),
            model_name=(
                last_call.model
                if last_call and last_call.model
                else (resolved_profile.model if resolved_profile else "")
            ),
            selection_mode=(
                last_call.selection_mode
                if last_call and last_call.selection_mode
                else self.model_registry.selection.mode
            ),
            fallback_used=bool(last_call.fallback_used) if last_call else False,
            latency_ms=int(last_call.latency_ms if last_call else 0),
            tokens_per_second=float(last_call.tokens_per_second if last_call else 0.0),
            attachment_refs=attachment_refs,
        )

    def _build_attachment_turn_context(
        self,
        user_input: str,
        attachment_ids: Sequence[str],
    ) -> AttachmentTurnContext:
        scope = self.conversation_scope
        scope_store = self.conversation_scope_store
        if scope is None or scope_store is None:
            raise ValueError("Los attachment_ids requieren una conversacion persistente")
        conversation_id = scope.conversation_id

        def _audit(event: str, payload: dict[str, object]) -> None:
            self.activity_logger.info(
                f"{event}: attachment_id={payload.get('attachment_id', '')} "
                f"conversation_id={payload.get('conversation_id', '')}"
            )

        store = ConversationAttachmentStore(
            scope_store.conversation_dir(conversation_id),
            conversation_id,
            audit_callback=_audit,
        )
        builder = AttachmentTurnContextBuilder(
            store,
            max_tokens=min(self.settings.max_context_tokens, 3_000),
            max_preview_chars=min(self.settings.max_context_chars, 2_000),
            semantic_analyzer=local_semantic_analyzer_for(self.client),
        )
        return builder.build(
            conversation_id=conversation_id,
            attachment_ids=list(attachment_ids),
            user_input=user_input,
        )

    def _configured_reasoning_effort(self) -> ReasoningEffort | None:
        return core_turn_config.configured_reasoning_effort(self)

    def _run_agentic_prepass(
        self,
        *,
        user_input: str,
        agent_query: str,
        route,
        effective_mode: str,
        interpretation,
        strategy_decision,
        retrieval,
        job_id: str = "",
        mission_id: str = "",
        expected_actions: tuple[str, ...] = (),
    ) -> AgentLoopResult | None:
        max_iterations = max(0, int(route.reasoning_effort.prepass_actions or 0))
        if max_iterations <= 0:
            max_iterations = min(2, max(0, int(route.reasoning_effort.max_loop_iterations)))
        if max_iterations <= 0:
            return None
        from nexo.planner import AgentPlanner

        planner = AgentPlanner()
        try:
            goal = planner.build_goal(
                user_input,
                interpretation=interpretation,
                route=route,
                learning_profile=self.learning_profile,
                strategy=strategy_decision,
                retrieval=retrieval,
                active_mode=effective_mode,
            )
            plan = planner.create_plan(
                goal,
                interpretation=interpretation,
                route=route,
                learning_profile=self.learning_profile,
                strategy=strategy_decision,
                retrieval=retrieval,
                active_mode=effective_mode,
                expected_actions=expected_actions,
            )
            context = AgentExecutionContext(
                project_context=self.inventory.project_context,
                inventory=self.inventory,
                patcher=self.patcher,
                shell_runner=self.shell_runner,
                validator=self.validator,
                workflow_store=self.workflow_store,
                operational_memory=self.operational_memory,
                tool_evidence_ledger=self.tool_evidence_ledger,
                max_read_chars=min(self.settings.max_file_read_chars, 3000),
                max_output_chars=min(self.settings.max_context_chars, 1800),
                job_id=job_id,
                mission_id=mission_id,
                evidence_source="turn_prepass",
                tool_registry=self.tool_registry,
            )
            result = self._agent_loop_cls()(
                planner=planner,
                action_registry=ActionRegistry(),
                max_iterations=max_iterations,
            ).run(
                goal=goal,
                context=context,
                plan=plan,
            )
        except Exception as exc:
            goal = AgentGoal(
                raw_user_input=user_input,
                normalized_goal=agent_query,
                kind=str(getattr(interpretation, "kind", "general") or "general"),
                success_criteria=("responder sin prepass agentic",),
                constraints=("mantener flujo conversacional actual",),
                risk_level="low",
            )
            blocked_state = AgentRuntimeState(
                goal=goal,
                blocked_reason=f"agentic_prepass_error: {exc}",
                confidence=0.0,
                status="blocked",
            )
            self.session.last_agent_goal = goal
            self.session.last_agent_state = blocked_state
            self.session.last_agent_plan = ()
            self.session.last_action_results = ()
            self.activity_logger.warning(f"Prepass agentic omitido: {exc}")
            return None
        self.session.last_agent_goal = result.goal
        self.session.last_agent_state = result.final_state
        self.session.last_agent_plan = result.final_state.current_plan
        self.session.last_action_results = result.action_results
        return result

    @staticmethod
    def _required_tools_for_expected_actions(expected_actions: tuple[str, ...]) -> tuple[str, ...]:
        return core_turn_config.required_tools_for_expected_actions(expected_actions)

    def _handle_cloud_fallback_approval_required(
        self,
        *,
        turn_job,
        approval_required: CloudFallbackApprovalRequired,
        interpretation,
        pipeline_run: PipelineRun | None,
    ) -> str:
        return core_turn_failures.handle_cloud_fallback_approval_required(
            self,
            turn_job=turn_job,
            approval_required=approval_required,
            interpretation=interpretation,
            pipeline_run=pipeline_run,
        )

    def _handle_model_provider_failure(
        self,
        *,
        turn_job,
        error: ChatClientError,
        interpretation,
        route,
        retrieval,
    ) -> str:
        return core_turn_failures.handle_model_provider_failure(
            self,
            turn_job=turn_job,
            error=error,
            interpretation=interpretation,
            route=route,
            retrieval=retrieval,
        )

    @staticmethod
    def _job_affected_paths_from_interpretation(interpretation) -> tuple[str, ...]:
        return core_turn_helpers.job_affected_paths_from_interpretation(interpretation)

    @staticmethod
    def _job_affected_paths_from_cycle(
        interpretation, pipeline_run: PipelineRun | None, pending_patch: PendingPatch | None
    ) -> tuple[str, ...]:
        return core_turn_helpers.job_affected_paths_from_cycle(interpretation, pipeline_run, pending_patch)

    @staticmethod
    def _job_priority_for_route(route) -> int:
        return core_turn_config.job_priority_for_route(route)
