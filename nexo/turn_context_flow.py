from __future__ import annotations

from typing import TYPE_CHECKING

from nexo.contracts import ReasoningEffort
from nexo.models import ModelProfile
from nexo.patcher import PendingPatch
from nexo.pipeline import PipelineRun
from nexo.turn_context import (
    approx_message_tokens,
    drop_oldest_history_pair,
    enforce_prompt_budget,
    trim_prefixed_message,
)
from nexo.turn_validation import (
    append_completion_checklist,
    append_review_summary,
    render_pending_plan,
    render_rejected_review_response,
    sanitize_review_response,
)

if TYPE_CHECKING:
    from nexo.config import Settings
    from nexo.patcher import RepoPatcher
    from nexo.prompting import PromptComposer
    from nexo.router import RouteDecision


class TurnContextFlowMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (ResponseCycle).
        settings: Settings
        patcher: RepoPatcher
        prompt_composer: PromptComposer

    @staticmethod
    def _format_validation_items(items: tuple[str, ...]) -> str:
        if not items:
            return "- Sin observaciones adicionales."
        return "\n".join(f"- {item}" for item in items)

    def _pipeline_context_for_route(
        self,
        route: RouteDecision,
        pipeline_run: PipelineRun,
    ) -> str:
        if not route.reasoning_effort.allow_multi_window_context:
            return pipeline_run.gathered_context
        sections: list[str] = []
        if pipeline_run.evidence_ledger is not None:
            sections.append("Investigacion estructurada:\n" + pipeline_run.evidence_ledger.render_context(max_items=6))
        if pipeline_run.execution_notes:
            sections.append(
                "Notas de investigacion:\n" + "\n".join(f"- {item}" for item in pipeline_run.execution_notes[:8])
            )
        if pipeline_run.deep_analysis_context:
            sections.append("Analisis estructural:\n" + pipeline_run.deep_analysis_context[:1400])
        if pipeline_run.gathered_files:
            excerpts: list[str] = []
            for item in pipeline_run.gathered_files[:6]:
                excerpts.append(f"[{item.path}]\n{item.content[:700]}")
            sections.append("Ventanas de evidencia:\n" + "\n\n".join(excerpts))
        return "\n\n".join(section for section in sections if section)

    @staticmethod
    def _merge_active_contexts(active_context: str, retrieval_context: str) -> str:
        parts = []
        if active_context:
            parts.append(active_context)
        if retrieval_context:
            parts.append(retrieval_context)
        return "\n\n".join(parts)

    def _compress_dynamic_context(self, items: tuple[str, ...], *, limit: int = 5) -> list[str]:
        return self.prompt_composer.compress_dynamic_context(items, limit=limit)

    _append_completion_checklist = staticmethod(append_completion_checklist)

    def _enforce_prompt_budget(
        self,
        messages: list[dict[str, str]],
        model_profile: ModelProfile,
        reasoning_effort: ReasoningEffort,
    ) -> tuple[list[dict[str, str]], int, int, int]:
        return enforce_prompt_budget(
            messages,
            model_profile,
            reasoning_effort,
            max_total_prompt_tokens=self.settings.max_total_prompt_tokens,
        )

    _trim_prefixed_message = staticmethod(trim_prefixed_message)
    _drop_oldest_history_pair = staticmethod(drop_oldest_history_pair)
    _approx_message_tokens = staticmethod(approx_message_tokens)

    @staticmethod
    def _prepend_reasoning_phase(response: str, pipeline_run: PipelineRun) -> str:
        summary = pipeline_run.reasoning_phase_summary().strip()
        if not summary:
            return response
        return f"<reasoning_phase>\n{summary}\n</reasoning_phase>\n\n{response}"

    def _append_patch_preview(self, response: str, pending_patch: PendingPatch) -> str:
        preview = self.patcher.preview(
            pending_patch,
            max_chars=self.settings.max_command_output_chars,
        )
        confirmation_hint = (
            f"Escribe exactamente '{pending_patch.confirmation_token}' para escribirlo al repo."
            if pending_patch.confirmation_policy == "confirm_strict" and pending_patch.confirmation_token
            else "Escribe 'Sí, aplicar' para escribirlo al repo."
        )
        safety_hint = ""
        if pending_patch.safety_reasons:
            safety_hint = "\n".join(f"- {item}" for item in pending_patch.safety_reasons[:4])
        return (
            f"{response}\n\n"
            f"{preview}\n\n"
            f"Riesgo: {pending_patch.risk_class or 'desconocido'} ({pending_patch.confirmation_policy or 'confirm'}).\n"
            + (f"Advertencias de safety:\n{safety_hint}\n" if safety_hint else "")
            + "Usa /apply o /patch para revisar este diff otra vez. "
            + confirmation_hint
            + " Usa /cancel para descartarlo."
        )

    def _assemble_context_base(
        self,
        *,
        active_context: str,
        retrieval,
        route,
        pipeline_run,
        lean_tool_loop: bool = False,
    ) -> str:
        """Base del contexto del turno: lean (#0223, indice de rutas) o clasica
        (merge con retrieval + pipeline_context con cuerpos)."""
        if lean_tool_loop:
            return assemble_lean_context(
                active_context,
                getattr(getattr(self, "tool_registry", None), "code_graph", None),
                retrieval,
                pipeline_run,
            )
        context_text = self._merge_active_contexts(active_context, retrieval.assembled_context if retrieval else "")
        pipeline_context = self._pipeline_context_for_route(route, pipeline_run)
        if pipeline_context:
            context_text = "\n\n".join(part for part in [context_text, pipeline_context] if part)
        return context_text

    _render_pending_plan = staticmethod(render_pending_plan)
    _render_rejected_review_response = staticmethod(render_rejected_review_response)
    _sanitize_review_response = staticmethod(sanitize_review_response)
    _append_review_summary = staticmethod(append_review_summary)


def assemble_lean_context(
    active_context: str,
    graph,
    retrieval,
    pipeline_run,
    *,
    max_paths: int = 12,
) -> str:
    """Base lean del contexto del turno (#0223, tools nativas activas).

    Menciones del usuario + un indice compacto de rutas candidatas (1 linea
    por archivo, firmas ``name:line kind`` del grafo cuando esta listo), sin
    los cuerpos crudos de retrieval/pipeline: el modelo elige que leer con sus
    propias tools y el presupuesto de input queda para las observaciones.
    """
    from nexo.subagent_evidence import render_path_signature

    paths: list[str] = []
    sources = tuple(getattr(retrieval, "selected_paths", None) or ())
    sources += tuple(getattr(getattr(pipeline_run, "plan", None), "read_targets", None) or ())
    for raw in sources:
        path = str(raw)
        if path and path not in paths:
            paths.append(path)
    index = "\n".join(f"- {render_path_signature(graph, path)}" for path in paths[:max_paths])
    if not index:
        return active_context
    header = "Indice de rutas candidatas (usa read_file/document_symbols para explorar):\n" + index
    return "\n\n".join(part for part in [active_context, header] if part)
