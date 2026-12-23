from __future__ import annotations

from pathlib import Path

from nexo.context_mentions import parse_mentions
from nexo.contracts import ReasoningEffort
from nexo.inventory import ProjectInventory
from nexo.modes import build_static_system_prompt, build_system_prompt, build_turn_guidance
from nexo.pipeline import PipelineRun
from nexo.project_instructions import (
    ProjectInstructionSource,
    load_project_instructions,
    load_scoped_project_instructions,
    render_scoped_instructions,
)
from nexo.prompt_profiles import execution_strategy_text, system_prompt_guidance
from nexo.router import RouteDecision
from nexo.surgical_edits import SURGICAL_FORMAT_HINT


class PromptComposer:
    def __init__(
        self,
        *,
        base_prompt: str,
        project_name: str,
        project_root: Path,
        inventory: ProjectInventory,
    ) -> None:
        self.base_prompt = base_prompt
        self.project_name = project_name
        self.project_root = project_root
        self.inventory = inventory
        self.project_instruction_source = load_project_instructions(project_root)

    def build_execution_strategy(
        self,
        *,
        user_input: str,
        retrieval_paths: tuple[str, ...],
        route: RouteDecision,
        effective_mode: str,
        pipeline_run: PipelineRun,
        preferred_model_alias: str,
        response_style: str,
        risk_paths: tuple[str, ...],
        reasoning_effort: ReasoningEffort,
        prompt_profile: str,
    ) -> str:
        evidence = ", ".join(retrieval_paths[:4]) if retrieval_paths else "sin archivos priorizados"
        direct_reads = ", ".join(item.path for item in pipeline_run.gathered_files) or "sin lecturas dirigidas"
        subtasks = (
            "; ".join(f"{item.status}: {item.objective}" for item in pipeline_run.task_state.subtasks[:4])
            or "sin subtareas declaradas"
        )
        dynamic_state = (
            " | ".join(self.compress_dynamic_context(pipeline_run.task_state.dynamic_context))
            or "sin cambios dinamicos adicionales"
        )
        if reasoning_effort == ReasoningEffort.XHIGH and pipeline_run.evidence_ledger is not None:
            dynamic_state = (
                dynamic_state
                + " | "
                + f"hipotesis={len(pipeline_run.evidence_ledger.hypotheses)}, "
                + f"tests={len(pipeline_run.evidence_ledger.test_mapping)}, "
                + f"confianza={pipeline_run.evidence_ledger.confidence if pipeline_run.evidence_ledger.confidence is not None else 'n/a'}"
            )
        return execution_strategy_text(
            reasoning_effort=reasoning_effort,
            prompt_profile=prompt_profile,
            interpretation=self.task_interpretation(user_input, route, effective_mode),
            strategy=self.strategy_for_route(
                route, effective_mode, pipeline_run, preferred_model_alias, response_style, risk_paths
            ),
            task_state=f"paso `{pipeline_run.task_state.current_step}`, iteracion {pipeline_run.task_state.loop_iteration}",
            subtasks=subtasks,
            evidence=evidence,
            reads=direct_reads,
            dynamic_adjustment=pipeline_run.strategy_summary or "sin ajustes adicionales",
            dynamic_context=dynamic_state,
            selector_state=f"modelo `{preferred_model_alias}`, estilo={response_style}, effort={reasoning_effort.value}",
            risk_paths=", ".join(risk_paths) or "ninguno",
            outcome=self.expected_output_shape(user_input, effective_mode, pipeline_run),
        )

    @staticmethod
    def compress_dynamic_context(items: tuple[str, ...], *, limit: int = 5) -> list[str]:
        if len(items) <= limit:
            return list(items)
        scored: list[tuple[int, str]] = []
        for item in items:
            lowered = item.lower()
            score = 0
            if ".py" in item or "/" in item:
                score += 2
            if any(
                token in lowered for token in ("riesgo", "dependencia", "fallo", "rollback", "patch", "test", "modulo")
            ):
                score += 1
            if any(token in lowered for token in ("priorizo", "estrategia", "iteracion", "validacion")):
                score += 1
            scored.append((score, item))
        scored.sort(key=lambda item: (-item[0], -len(item[1]), item[1]))
        return [item for _, item in scored[:limit]]

    def build_system_prompt(
        self,
        *,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        learning_context: str,
        dream_context: str,
        recent_changes: str,
        looks_like_error_trace,
        looks_like_fix_request,
        looks_like_generate_request,
        reasoning_effort: ReasoningEffort,
        prompt_profile: str,
        skill_ids: tuple[str, ...] = (),
    ) -> str:
        """Prompt monolitico (layout `head`): bloque estatico + guia del turno en un solo mensaje."""
        turn_guidance, skill_guidance = self._turn_guidance_parts(
            user_input=user_input,
            effective_mode=effective_mode,
            route_reason=route_reason,
            learning_context=learning_context,
            dream_context=dream_context,
            recent_changes=recent_changes,
            looks_like_error_trace=looks_like_error_trace,
            looks_like_fix_request=looks_like_fix_request,
            looks_like_generate_request=looks_like_generate_request,
            reasoning_effort=reasoning_effort,
            prompt_profile=prompt_profile,
            skill_ids=skill_ids,
        )
        extra_guidance = turn_guidance
        project_guidance = self._project_instruction_guidance()
        if project_guidance:
            extra_guidance = "\n\n".join(part for part in (extra_guidance, project_guidance) if part)
        if skill_guidance:
            extra_guidance = "\n\n".join(part for part in (extra_guidance, skill_guidance) if part)
        return build_system_prompt(
            base_prompt=self.base_prompt,
            mode=effective_mode,
            project_name=self.project_name,
            project_root=self._prompt_project_reference(),
            extra_guidance=extra_guidance,
        )

    def build_static_system_prompt(self, *, tool_definitions: str = "") -> str:
        """Bloque 0 (layout `tail`): identico en todos los turnos de la sesion mientras no cambien
        las instrucciones del proyecto ni las definiciones de tools."""
        return build_static_system_prompt(
            base_prompt=self.base_prompt,
            project_name=self.project_name,
            project_root=self._prompt_project_reference(),
            project_guidance=self._project_instruction_guidance(),
            tool_definitions=tool_definitions,
        )

    def build_turn_guidance(
        self,
        *,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        learning_context: str,
        dream_context: str,
        recent_changes: str,
        looks_like_error_trace,
        looks_like_fix_request,
        looks_like_generate_request,
        reasoning_effort: ReasoningEffort,
        prompt_profile: str,
        skill_ids: tuple[str, ...] = (),
    ) -> str:
        """Todo lo que cambia por turno (modo, guia por input/effort, aprendizaje, skills)."""
        turn_guidance, skill_guidance = self._turn_guidance_parts(
            user_input=user_input,
            effective_mode=effective_mode,
            route_reason=route_reason,
            learning_context=learning_context,
            dream_context=dream_context,
            recent_changes=recent_changes,
            looks_like_error_trace=looks_like_error_trace,
            looks_like_fix_request=looks_like_fix_request,
            looks_like_generate_request=looks_like_generate_request,
            reasoning_effort=reasoning_effort,
            prompt_profile=prompt_profile,
            skill_ids=skill_ids,
        )
        extra = "\n\n".join(part for part in (turn_guidance, skill_guidance) if part)
        return build_turn_guidance(mode=effective_mode, extra_guidance=extra)

    def _turn_guidance_parts(
        self,
        *,
        user_input: str,
        effective_mode: str,
        route_reason: str,
        learning_context: str,
        dream_context: str,
        recent_changes: str,
        looks_like_error_trace,
        looks_like_fix_request,
        looks_like_generate_request,
        reasoning_effort: ReasoningEffort,
        prompt_profile: str,
        skill_ids: tuple[str, ...],
    ) -> tuple[str, str]:
        error_guidance = ""
        if looks_like_error_trace(user_input):
            error_guidance = "El usuario compartio un error o stack trace. Prioriza causa probable, evidencia, pasos de verificacion y solucion concreta."
        fix_guidance: tuple[str, ...] = ()
        if looks_like_fix_request(user_input):
            fix_guidance = (
                "Si propones un fix, indica archivos o zonas afectadas, explica el cambio y no afirmes haberlo aplicado.",
                SURGICAL_FORMAT_HINT,
            )
        generate_guidance = ""
        if looks_like_generate_request(user_input):
            generate_guidance = (
                "En solicitudes de generacion responde con contenido completo y usa bloques marcados con `path=<ruta>`."
            )
        turn_guidance = system_prompt_guidance(
            reasoning_effort=reasoning_effort,
            prompt_profile=prompt_profile,
            route_reason=route_reason,
            learning_context=learning_context,
            dream_context=dream_context,
            recent_changes=recent_changes if effective_mode == "depuracion" else "",
            error_guidance=error_guidance,
            fix_guidance=fix_guidance,
            generate_guidance=generate_guidance,
        )
        from nexo.skills.selector import render_skill_guidance, select_builtin_skills

        skill_guidance = render_skill_guidance(
            select_builtin_skills(
                self.project_root or Path.cwd(),
                user_input,
                mode=effective_mode,
                explicit_ids=skill_ids,
            ),
            # El perfil terse sigue usando el catalogo de Skills, pero solo
            # conserva una guia declarativa compacta para no desbordar su
            # presupuesto de contexto.
            max_chars=160 if prompt_profile == "terse" else 3600,
        )
        return turn_guidance, skill_guidance

    def _prompt_project_reference(self) -> str:
        parts = self.project_root.parts
        if self.project_root.name == "scratch" and "conversations" in parts:
            return "[espacio de trabajo privado de la conversacion]"
        return str(self.project_root)

    def reload_project_instructions(self) -> ProjectInstructionSource | None:
        self.project_instruction_source = load_project_instructions(self.project_root)
        return self.project_instruction_source

    def scoped_instruction_guidance(self, user_input: str, targets: tuple[str, ...], *, max_chars: int) -> str:
        mentioned = tuple(
            spec.locator
            for spec in parse_mentions(user_input).specs
            if spec.kind in {"file", "folder"} and spec.locator
        )
        selected = mentioned or targets
        if not selected:
            return ""
        layers = load_scoped_project_instructions(self.project_root, selected, max_total_chars=max_chars)
        return render_scoped_instructions(layers, max_chars=max_chars)

    def _project_instruction_guidance(self) -> str:
        source = self.project_instruction_source
        if source is None:
            return ""
        return source.render_for_prompt()

    @staticmethod
    def pre_call_reflection(
        *,
        user_input: str,
        retrieval_paths: tuple[str, ...],
        route: RouteDecision,
        effective_mode: str,
        looks_like_error_trace,
    ) -> str:
        notes = ["Reflexion previa local:"]
        if retrieval_paths:
            notes.append(f"- Evidencia prioritaria: {', '.join(retrieval_paths[:4])}.")
        else:
            notes.append("- Evidencia prioritaria: no se recuperaron archivos concretos.")
        if looks_like_error_trace(user_input):
            notes.append(
                "- Validacion: revisar causa raiz, archivo afectado, dependencias y configuracion antes de concluir."
            )
        elif effective_mode == "revision":
            notes.append("- Validacion: priorizar riesgos, regresiones y pruebas faltantes.")
        else:
            notes.append("- Validacion: responder apoyandose en evidencia y explicitar cualquier inferencia.")
        notes.append(f"- Ruta de trabajo: {route.reason}.")
        return "\n".join(notes)

    def recently_changed_files(self) -> str:
        latest = sorted(self.inventory.snapshot.files, key=lambda item: item.mtime, reverse=True)[:5]
        if not latest:
            return ""
        return "Archivos recientemente modificados: " + ", ".join(entry.path for entry in latest)

    @staticmethod
    def task_interpretation(user_input: str, route: RouteDecision, effective_mode: str) -> str:
        lowered = user_input.lower()
        if route.reason == "fix_request":
            return "el usuario espera diagnostico, causa raiz y propuesta de fix concreta"
        if effective_mode == "revision":
            return "el usuario pide una revision tecnica priorizando riesgos y pruebas faltantes"
        if any(token in lowered for token in ["traceback", "error", "exception", "stack trace"]):
            return "el usuario compartio un error real y necesita debugging basado en evidencia"
        if route.reason == "analisis_estructural":
            return "el usuario necesita comprension del repo, arquitectura o comparacion de enfoques"
        return "el usuario espera una respuesta tecnica guiada por el contexto real del proyecto"

    @staticmethod
    def strategy_for_route(
        route: RouteDecision,
        effective_mode: str,
        pipeline_run: PipelineRun,
        preferred_model_alias: str,
        response_style: str,
        risk_paths: tuple[str, ...],
    ) -> str:
        if pipeline_run.interpretation.kind == "generate_module":
            return (
                "leer archivos de referencia, inferir convenciones y generar archivo completo listo para patcher "
                f"(estilo={response_style})"
            )
        if route.reason in {"stack_trace_o_error", "fix_request"}:
            return (
                "aislar archivo y linea afectados, rastrear dependencias cercanas y proponer patch verificable "
                f"(riesgo priorizado={', '.join(risk_paths) or 'ninguno'})"
            )
        if effective_mode == "revision":
            return "buscar evidencia, enumerar hallazgos y priorizar riesgos antes que el resumen"
        if route.reason == "analisis_estructural":
            return "combinar resumenes jerarquicos, archivos clave y comparacion de alternativas"
        return (
            "recuperar contexto minimo necesario, resolver y mantener la respuesta precisa "
            f"(modelo preferido={preferred_model_alias})"
        )

    @staticmethod
    def expected_output_shape(user_input: str, effective_mode: str, pipeline_run: PipelineRun) -> str:
        lowered = user_input.lower()
        if pipeline_run.interpretation.kind == "generate_module":
            return "objetivo, notas de integracion y archivo completo marcado con path="
        if effective_mode == "revision":
            return "lista de hallazgos con riesgo, evidencia y pruebas faltantes"
        if any(token in lowered for token in ["arregla", "corrige", "soluciona", "fix"]):
            return "causa raiz, archivos afectados y propuesta de diff o cambio exacto"
        if any(token in lowered for token in ["traceback", "error", "exception", "stack trace"]):
            return "diagnostico, pasos de verificacion y solucion concreta"
        return "respuesta tecnica clara con pasos accionables y evidencia"
