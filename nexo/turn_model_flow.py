from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from nexo.compaction import (
    anchor_evidence_in_summary,
    build_compaction_messages,
    collect_modified_paths,
    collect_read_paths,
    parse_compaction,
)
from nexo.contracts import ProgressUpdate, ReasoningEffort, StrategyDecision
from nexo.memory import _deterministic_anchors
from nexo.models import ModelProfile
from nexo.ollama_client import ChatClientError
from nexo.pipeline import PipelineRun
from nexo.retrieval import RetrievalPackage
from nexo.router import RouteDecision

if TYPE_CHECKING:
    from nexo.attachment_turn_context import AttachmentTurnContext
    from nexo.config import Settings
    from nexo.learning_runtime import LearningRuntime
    from nexo.memory import ConversationMemory
    from nexo.model_caller import ModelCaller
    from nexo.prompting import PromptComposer

# Auto-compaction (#0229): umbral de budget y cola viva.
AUTO_COMPACT_THRESHOLD = 0.82
AUTO_COMPACT_MIN_MESSAGES = 8
AUTO_COMPACT_KEEP_RECENT = 4
AUTO_COMPACT_MODEL_ALIAS = "local_fast"


class TurnModelFlowMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (ResponseCycle).
        settings: Settings
        memory: ConversationMemory
        prompt_composer: PromptComposer
        model_caller: ModelCaller
        learning_runtime: LearningRuntime
        dream_context_getter: Callable[[], str]
        looks_like_error_trace: Callable[[str], bool]
        looks_like_fix_request: Callable[[str], bool]
        looks_like_generate_request: Callable[[str], bool]

        # Metodo aportado por un mixin hermano (TurnContextFlowMixin).
        def _enforce_prompt_budget(
            self,
            messages: list[dict[str, str]],
            model_profile: ModelProfile,
            reasoning_effort: ReasoningEffort,
        ) -> tuple[list[dict[str, str]], int, int, int]: ...

        @staticmethod
        def _emit_progress(
            callback: Callable[[ProgressUpdate], None] | None, stage: str, message: str, *, iteration: int = 0
        ) -> None: ...

    def _system_prompt_for(
        self,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM,
        model_alias: str = "local_default",
    ) -> str:
        return self.prompt_composer.build_system_prompt(
            **self._guidance_kwargs(user_input, effective_mode, route_reason, reasoning_effort, model_alias)
        )

    def _turn_guidance_for(
        self,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM,
        model_alias: str = "local_default",
    ) -> str:
        return self.prompt_composer.build_turn_guidance(
            **self._guidance_kwargs(user_input, effective_mode, route_reason, reasoning_effort, model_alias)
        )

    def _guidance_kwargs(
        self,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        reasoning_effort: ReasoningEffort,
        model_alias: str,
    ) -> dict:
        snapshot = self.learning_runtime.current()
        model_profile = self._model_profile(model_alias)
        return {
            "user_input": user_input,
            "effective_mode": effective_mode,
            "route_reason": route_reason,
            "learning_context": snapshot.context,
            "dream_context": self.dream_context_getter(),
            "recent_changes": self.prompt_composer.recently_changed_files(),
            "looks_like_error_trace": self.looks_like_error_trace,
            "looks_like_fix_request": self.looks_like_fix_request,
            "looks_like_generate_request": self.looks_like_generate_request,
            "reasoning_effort": reasoning_effort,
            "prompt_profile": model_profile.prompt_profile,
        }

    def _build_turn_messages(
        self,
        *,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        reasoning_effort: ReasoningEffort,
        alias: str,
        active_context: str,
        summary_budget_chars: int,
        active_context_budget_chars: int,
    ) -> list[dict[str, str]]:
        """Mensajes del turno segun `settings.prompt_layout` (sin el mensaje user final).

        `tail` (default): bloque 0 estatico + historial + resumen/contexto/guia del turno. `head`:
        prompt monolitico previo, para backends cuya plantilla de chat no admite `system` tardio.
        """
        if getattr(self.settings, "prompt_layout", "tail") == "head":
            return self.memory.build_messages(
                self._system_prompt_for(user_input, effective_mode, route_reason, reasoning_effort, alias),
                active_context=active_context,
                summary_budget_chars=summary_budget_chars,
                active_context_budget_chars=active_context_budget_chars,
            )
        return self.memory.build_messages(
            self.prompt_composer.build_static_system_prompt(),
            active_context=active_context,
            summary_budget_chars=summary_budget_chars,
            active_context_budget_chars=active_context_budget_chars,
            turn_guidance=self._turn_guidance_for(user_input, effective_mode, route_reason, reasoning_effort, alias),
            layout="tail",
        )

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
    ) -> tuple[list[dict[str, str]], int, int, int, int]:
        messages = self._build_turn_messages(
            user_input=user_input,
            effective_mode=effective_mode,
            route_reason=route.reason,
            reasoning_effort=route.reasoning_effort,
            alias=alias,
            active_context=context_text,
            summary_budget_chars=summary_budget_chars or self.settings.summary_max_chars,
            active_context_budget_chars=active_context_budget_chars or min(self.settings.max_context_chars, 4200),
        )
        messages.append({"role": "user", "content": agent_query})
        if attachment_context is not None:
            messages = self.model_caller.prepare_attachment_messages(
                messages,
                alias=alias,
                attachment_context=attachment_context,
            )
        model_profile = self._model_profile(alias)
        messages, prompt_tokens, budget_input_tokens, budget_reasoning_tokens = self._enforce_prompt_budget(
            messages,
            model_profile,
            route.reasoning_effort,
        )
        return (
            messages,
            prompt_tokens,
            budget_input_tokens,
            budget_reasoning_tokens,
            model_profile.output_budget_tokens(),
        )

    def _prepare_initial_messages(
        self,
        *,
        nodes: list[str],
        progress_callback: Callable[[ProgressUpdate], None] | None,
        **prepare_kwargs: Any,
    ) -> tuple[list[dict[str, str]], int, int, int, int]:
        prepared = self._prepare_messages_for_alias(**prepare_kwargs)
        return self._maybe_auto_compact(prepared, nodes=nodes, progress_callback=progress_callback, **prepare_kwargs)

    def _maybe_auto_compact(
        self,
        prepared: tuple[list[dict[str, str]], int, int, int, int],
        *,
        nodes: list[str],
        progress_callback: Callable[[ProgressUpdate], None] | None,
        **prepare_kwargs: Any,
    ) -> tuple[list[dict[str, str]], int, int, int, int]:
        """Solo la preparacion inicial compacta; rebaseline y fallbacks son puros."""
        if not self._should_auto_compact(prepared[1], prepared[2]):
            return prepared
        self._emit_progress(progress_callback, "compact", "Contexto extenso: compactando...")
        if not self._auto_compact_now():
            return prepared
        nodes.append("auto_compact")
        return self._prepare_messages_for_alias(**prepare_kwargs)

    def _should_auto_compact(self, prompt_tokens: int, budget_input_tokens: int) -> bool:
        if self.model_caller is None:
            return False
        history = getattr(self.memory, "_messages", None)
        if not history or len(history) < AUTO_COMPACT_MIN_MESSAGES:
            return False
        return prompt_tokens > int(budget_input_tokens * AUTO_COMPACT_THRESHOLD)

    def _auto_compact_now(self) -> bool:
        """Compacta la memoria al 82% del budget; True si compacto (fallback silencioso)."""
        messages, summary = self.memory.snapshot()
        if not messages:
            return False
        max_chars = self.memory.summary_max_chars
        compacted: str | None = None
        try:
            prompt = build_compaction_messages(messages, summary, summary_max_chars=max_chars)
            result = self.model_caller.call_model(
                prompt,
                AUTO_COMPACT_MODEL_ALIAS,
                task_reason="auto_compact",
                notify_on_fallback=False,
            )
            compacted = parse_compaction(str(result.response), max_chars=max_chars)
        except Exception:  # noqa: BLE001 - fallback determinista, nunca rompe el turno
            compacted = None
        if compacted is None:
            # Fallback sin LLM: el resumen rodante + el extractor con anclas.
            compacted = self.memory._merge_summary(  # noqa: SLF001 - mixin host de la memoria
                summary,
                self.memory._summarize_chunk(messages),  # noqa: SLF001 - idem
            )
            anchors = _deterministic_anchors("\n".join([summary, *(str(m.get("content", "")) for m in messages)]))
            if anchors:
                prefix = f"[Rutas/simbolos: {anchors}]\n"[:max_chars]
                remaining = max(0, max_chars - len(prefix))
                compacted = prefix + (compacted[-remaining:] if remaining else "")
        compacted = anchor_evidence_in_summary(
            compacted,
            read_paths=collect_read_paths(getattr(self, "tool_evidence_ledger", None)),
            modified_paths=collect_modified_paths(getattr(self, "patcher", None)),
            max_chars=max_chars,
        )
        self.memory.compact(compacted, keep_recent=AUTO_COMPACT_KEEP_RECENT)
        logger = getattr(self, "activity_logger", None)
        if logger is not None:
            logger.info(
                f"Auto-compaction: {len(messages)} mensaje(s) al resumen "
                f"(se conservan {AUTO_COMPACT_KEEP_RECENT}); anclaje del registro aplicado."
            )
        return True

    def _model_profile(self, alias: str) -> ModelProfile:
        return self.model_caller.model_registry.resolve(alias)

    def _deep_analysis_pass(self, user_input: str, context_text: str, effective_mode: str) -> str:
        analysis_messages = [
            {
                "role": "system",
                "content": (
                    "Modo deep analysis. En espanol, produce un analisis intermedio breve con: "
                    "1) interpretacion de la tarea, 2) evidencia prioritaria, 3) hipotesis o estrategia, "
                    "4) riesgos de respuesta."
                ),
            },
            {
                "role": "user",
                "content": f"Consulta:\n{user_input}\n\nContexto:\n{context_text[:9000]}\n\nModo:\n{effective_mode}",
            },
        ]
        try:
            return self._call_model(
                analysis_messages,
                "local_fast",
                task_reason="deep_analysis",
                notify_on_fallback=False,
            )
        except ChatClientError:
            return "Analisis intermedio no disponible; se continuara con el contexto estructurado y la evidencia recuperada."

    def _build_execution_strategy(
        self,
        user_input: str,
        retrieval: RetrievalPackage | None,
        route: RouteDecision,
        effective_mode: str,
        pipeline_run: PipelineRun,
        strategy_decision: StrategyDecision,
    ) -> str:
        return self.prompt_composer.build_execution_strategy(
            user_input=user_input,
            retrieval_paths=tuple(retrieval.selected_paths if retrieval else ()),
            route=route,
            effective_mode=effective_mode,
            pipeline_run=pipeline_run,
            preferred_model_alias=strategy_decision.preferred_model_alias,
            response_style=strategy_decision.response_style,
            risk_paths=strategy_decision.risk_paths,
            reasoning_effort=route.reasoning_effort,
            prompt_profile=self._model_profile(strategy_decision.preferred_model_alias).prompt_profile,
        )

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
    ) -> str:
        self._last_model_alias_used = ""
        if notify_on_fallback:
            self._model_notice = ""
        model_target_binding = getattr(self, "model_target_binding", None)
        selected_alias = (
            str(getattr(model_target_binding, "profile_alias", "") or "") if model_target_binding is not None else alias
        )
        turn_snapshot = getattr(self, "conversation_model_turn_snapshot", None)
        turn_settings = getattr(turn_snapshot, "settings", None)
        selected_effort = getattr(turn_settings, "reasoning_effort", None)
        result = self.model_caller.call_model(
            messages,
            selected_alias or alias,
            prefer_cloud_fallback=prefer_cloud_fallback,
            task_reason=task_reason,
            notify_on_fallback=notify_on_fallback,
            fallback_message_builder=fallback_message_builder,
            stream_callback=stream_callback,
            attachment_context=attachment_context,
            reasoning_effort=selected_effort,
            model_target_binding=model_target_binding,
            target_allow_runtime_switching=bool(getattr(self, "model_target_allow_runtime_switching", False)),
            tools=tools,
        )
        self._last_model_alias_used = result.used_alias
        self._last_prompt_prefix_hash = result.prompt_prefix_hash
        self._last_prompt_prefix_stable = result.prompt_prefix_stable
        if notify_on_fallback:
            self._model_notice = result.notice
        return result.response
