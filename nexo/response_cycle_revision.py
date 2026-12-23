from __future__ import annotations

from nexo.ollama_client import ChatClientError
from nexo.validator import ValidationResult


def revise_response(
    cycle,
    *,
    user_input: str,
    response: str,
    validation,
    route,
    effective_mode: str,
    context_text: str,
    evidence_paths: tuple[str, ...] = (),
    stream_callback=None,
) -> str:
    del evidence_paths
    revision_context = "\n".join(
        [
            "Auto-validacion detectada:",
            *(f"- {issue}" for issue in validation.issues),
            "Guia de correccion:",
            *(f"- {item}" for item in validation.guidance),
        ]
    )
    revision_messages = cycle._build_turn_messages(
        user_input=user_input,
        effective_mode=effective_mode,
        route_reason=route.reason,
        reasoning_effort=route.reasoning_effort,
        alias=route.model_alias,
        active_context="\n\n".join(part for part in [context_text, revision_context] if part),
        summary_budget_chars=min(cycle.settings.summary_max_chars, 1000),
        active_context_budget_chars=min(cycle.settings.max_context_chars, 3200),
    )
    revision_messages.append(
        {
            "role": "user",
            "content": (
                "Tu respuesta anterior tiene los siguientes problemas detectados y debes corregirlos de forma explicita.\n\n"
                f"Issues detectados:\n{cycle._format_validation_items(validation.issues)}\n\n"
                f"Guia de correccion:\n{cycle._format_validation_items(validation.guidance)}\n\n"
                f"Instruccion original del usuario:\n{user_input}\n\n"
                f"Respuesta preliminar:\n{response}\n\n"
                "Reescribela corrigiendo especificamente cada punto de la lista. "
                "Si propones cambios, indica archivos o zonas afectadas. "
                "No afirmes que aplicaste nada y no ignores ningun issue."
            ),
        }
    )
    revision_messages, _, _, _ = cycle._enforce_prompt_budget(
        revision_messages,
        cycle._model_profile(route.model_alias),
        route.reasoning_effort,
    )
    return cycle._call_model(
        revision_messages,
        route.model_alias,
        prefer_cloud_fallback=route.prefer_cloud_fallback,
        task_reason=f"revision:{route.reason}",
        fallback_message_builder=lambda alias: cycle._prepare_messages_for_alias(
            alias=alias,
            user_input=user_input,
            agent_query=user_input,
            effective_mode=effective_mode,
            route=route,
            context_text="\n\n".join(part for part in [context_text, revision_context] if part),
            active_context_budget_chars=min(cycle.settings.max_context_chars, 3200),
            summary_budget_chars=min(cycle.settings.summary_max_chars, 1000),
        )[0],
        stream_callback=stream_callback,
    )


def safe_revise_response(
    cycle,
    *,
    user_input: str,
    response: str,
    validation: ValidationResult,
    route,
    effective_mode: str,
    context_text: str,
    evidence_paths: tuple[str, ...],
    progress_callback,
    revision_attempt: int,
    stream_callback,
    completed_steps: tuple[str, ...],
) -> tuple[str, ValidationResult | None]:
    try:
        revised = cycle.revise_response(
            user_input=user_input,
            response=response,
            validation=validation,
            route=route,
            effective_mode=effective_mode,
            context_text=context_text,
            evidence_paths=evidence_paths,
            stream_callback=stream_callback,
        )
        return revised, None
    except ChatClientError as exc:
        diagnostic = (
            "Auto-revision incompleta: fallo del proveedor de modelo; "
            f"se conserva el ultimo borrador valido. Error: {exc}"
        )
        cycle.activity_logger.warning(diagnostic)
        cycle._emit_progress(
            progress_callback,
            "revise",
            "Auto-revision interrumpida por fallo del proveedor; conservando borrador previo.",
            iteration=revision_attempt,
        )
        cycle._set_task_state(
            cycle._last_task_state,
            status="partially_completed",
            current_step="self_revision",
            completed_steps=completed_steps,
            extra_dynamic_context=(diagnostic,),
            loop_iteration=revision_attempt,
        )
        degraded_validation = ValidationResult(
            status="REVISE",
            issues=(*validation.issues, diagnostic),
            guidance=validation.guidance,
        )
        return cycle._append_validation_failure_diagnostic(response, degraded_validation), degraded_validation
