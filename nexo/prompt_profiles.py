from __future__ import annotations

from nexo.contracts import HONESTY_CONSTRAINT, ReasoningEffort


def system_prompt_guidance(
    *,
    reasoning_effort: ReasoningEffort,
    prompt_profile: str,
    route_reason: str,
    learning_context: str,
    dream_context: str,
    recent_changes: str,
    error_guidance: str,
    fix_guidance: tuple[str, ...],
    generate_guidance: str,
) -> str:
    density = _density_for(reasoning_effort)
    sections = [f"Ruta de trabajo actual: {route_reason}.", HONESTY_CONSTRAINT]
    if reasoning_effort == ReasoningEffort.XHIGH:
        sections.insert(
            0,
            (
                "Protocolo XHIGH obligatorio: mapear el problema, generar hipotesis tecnicas, "
                "contrastar arquitectura y contratos, mapear tests o validacion, "
                "proponer solucion con evidencia, ejecutar revision adversarial y cerrar con checklist."
            ),
        )
    if error_guidance:
        sections.append(error_guidance)
    if fix_guidance:
        sections.extend(item for item in fix_guidance if item)
    if generate_guidance:
        sections.append(generate_guidance)
    if density == "terse":
        return "\n\n".join(sections)

    if learning_context:
        sections.append(learning_context)
    if dream_context:
        sections.append(dream_context)
    sections.append("Valida internamente coherencia, cumplimiento estricto y evidencia antes de responder.")
    if density == "standard" and prompt_profile != "structured":
        return "\n\n".join(sections)

    if recent_changes:
        sections.append(recent_changes)
    if prompt_profile == "structured":
        return "\n\n".join(
            [
                "Secciones obligatorias internas: objetivo, evidencia, estrategia, riesgos, respuesta.",
                *sections,
            ]
        )
    sections.append("Incluye riesgos historicos y dependencias transitivas si afectan la respuesta.")
    return "\n\n".join(sections)


def execution_strategy_text(
    *,
    reasoning_effort: ReasoningEffort,
    prompt_profile: str,
    interpretation: str,
    strategy: str,
    task_state: str,
    subtasks: str,
    evidence: str,
    reads: str,
    dynamic_adjustment: str,
    dynamic_context: str,
    selector_state: str,
    risk_paths: str,
    outcome: str,
) -> str:
    density = _density_for(reasoning_effort)
    if density == "terse":
        return "\n".join(
            [
                f"- Objetivo: {outcome}.",
                f"- Interpretacion: {interpretation}.",
                f"- Estrategia: {strategy}.",
                f"- Evidencia: {evidence}.",
                f"- Restriccion: {HONESTY_CONSTRAINT}",
            ]
        )
    lines = [
        f"- Interpretacion: {interpretation}.",
        f"- Estrategia: {strategy}.",
        f"- Estado intra-tarea: {task_state}.",
        f"- Subtareas activas: {subtasks}.",
        f"- Evidencia objetivo: {evidence}.",
        f"- Lecturas dirigidas: {reads}.",
        f"- Ajuste dinamico: {dynamic_adjustment}.",
        f"- Contexto dinamico: {dynamic_context}.",
        f"- Selector dinamico: {selector_state}.",
        f"- Riesgo historico priorizado: {risk_paths}.",
        f"- Resultado esperado: {outcome}.",
        f"- Restriccion: {HONESTY_CONSTRAINT}",
    ]
    if reasoning_effort == ReasoningEffort.XHIGH:
        lines.insert(
            0,
            "- Protocolo xhigh: investigar por fases, contrastar hipotesis, revisar contratos/tests y cerrar con checklist.",
        )
    if density == "deep" or prompt_profile == "structured":
        lines.insert(7, f"- Registro de estrategia local: {dynamic_adjustment}.")
    return "\n".join(lines)


def _density_for(reasoning_effort: ReasoningEffort) -> str:
    if reasoning_effort in {ReasoningEffort.NONE, ReasoningEffort.LOW}:
        return "terse"
    if reasoning_effort == ReasoningEffort.MEDIUM:
        return "standard"
    return "deep"
