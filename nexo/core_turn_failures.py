from __future__ import annotations

from nexo.cloud_retry_store import CloudRetryStore
from nexo.contracts import TaskRuntimeState
from nexo.native_tool_state import NativeToolApprovalRequired, NativeToolLoopError
from nexo.redaction import redact_sensitive_text


def handle_cloud_fallback_approval_required(
    turn,
    *,
    turn_job,
    approval_required,
    interpretation,
    pipeline_run,
) -> str:
    request = approval_required.request
    approval_payload = request.to_dict()
    approval_payload["status"] = "pending"
    approval_payload["approved"] = False
    pending_action = turn.model_caller.cloud_fallback_pending_action(request)
    task_state = TaskRuntimeState(
        status="awaiting_approval",
        current_step="cloud_fallback_approval",
        loop_iteration=0,
        completed_steps=("interpret", "plan", "gather"),
        dynamic_context=(
            "Cloud fallback requiere aprobacion explicita antes de cualquier egress.",
            f"Proveedor solicitado: {request.provider}:{request.model}",
        ),
    )
    response = (
        f"{request.render()}\n\n"
        f"Usa /approve {turn_job.job_id} para permitir este unico intento de cloud fallback. "
        "Usa /cancel para rechazarlo."
    )
    turn.last_task_state = task_state
    turn.last_model_alias_used = "none"
    turn.model_notice = ""
    awaiting_job = turn.agent_runtime.attach_cycle_result(
        turn_job.job_id,
        plan=None,
        pending_patch=None,
        task_state=task_state.to_dict(),
        artifacts={
            "workflow_nodes": ["router", "interpret", "plan", "gather", "cloud_approval"],
            "cloud_fallback_approval": approval_payload,
            "pending_action": pending_action,
            "model_alias": request.selected_cloud_profile,
            "model_provider": request.provider,
            "model_name": request.model,
            "fallback_used": True,
            "validation_status": "PASS",
            "validation_issues": [],
        },
        affected_paths=turn._job_affected_paths_from_cycle(interpretation, pipeline_run, None),
        final_result=response[:1200],
        awaiting_approval=True,
        blocked=False,
        failed=False,
    )
    retry_snapshot = getattr(approval_required, "retry_snapshot", None)
    if retry_snapshot is None:
        # Compatibilidad para callers/tests que construyen manualmente la
        # excepcion como evento de preview. El camino real de ModelCaller siempre
        # adjunta snapshot; sin el, RuntimeApprovalPort rechazara el grant.
        turn.session.save()
        return response
    retry_store = CloudRetryStore.for_data_dir(turn.agent_runtime.data_dir)
    staged_attempt = turn.model_caller.stage_cloud_fallback_approval_from_job(
        awaiting_job,
        request,
        retry_snapshot=retry_snapshot,
        retry_store=retry_store,
    )
    if staged_attempt != request.attempt_id:
        retry_store.delete(turn_job.job_id)
        turn.agent_runtime.reject_approval(
            turn_job.job_id,
            reason="cloud fallback no pudo ligar snapshot y manifest; rechazo fail-closed",
        )
        turn.session.save()
        return "Cloud fallback fue rechazado porque su snapshot durable no coincidio con el manifest aprobado."
    turn.agent_runtime.job_store.save(awaiting_job)
    turn.session.save()
    return response


def handle_model_provider_failure(
    turn,
    *,
    turn_job,
    error,
    interpretation,
    route,
    retrieval,
) -> str:
    model_alias = str(getattr(route, "model_alias", "") or "unknown")
    message = redact_sensitive_text(str(error), 1000) or error.__class__.__name__
    native_loop = isinstance(error, NativeToolLoopError)
    approval_required = isinstance(error, NativeToolApprovalRequired)
    blocked_call = getattr(error, "blocked_call", None) if approval_required else None
    if blocked_call is not None:
        # NEXO-sv7.1: la llamada bloqueada por permisos queda como pendiente aprobable del job del turno.
        from nexo.runtime.native_tool_approval import register_blocked_call

        registered = register_blocked_call(
            turn,
            turn_job=turn_job,
            call=blocked_call,
            interpretation=interpretation,
            model_alias=model_alias,
            message=message,
        )
        if registered is not None:
            return registered
    current_step = "tool_approval" if approval_required else "tool_loop" if native_loop else "model_call"
    task_state = TaskRuntimeState(
        status="blocked",
        current_step=current_step,
        loop_iteration=0,
        completed_steps=("interpret", "plan", "gather"),
        dynamic_context=(
            "El ciclo de herramientas quedo bloqueado."
            if native_loop
            else "El proveedor de modelo fallo durante el ciclo de respuesta.",
            f"Perfil seleccionado: {model_alias}",
            f"Error: {message}",
        ),
    )
    response = (
        "No pude completar el turno porque el proveedor de modelo fallo durante la llamada local.\n\n"
        f"Perfil: {model_alias}\n"
        f"Error: {message}\n\n"
        "La mision quedo bloqueada de forma controlada. Revisa el modelo/Ollama, ajusta timeout o "
        "selecciona otro perfil y vuelve a intentar."
    )
    if native_loop:
        response = f"El ciclo de herramientas quedo bloqueado.\n\n{message}"
        if approval_required:
            response += "\n\nLa solicitud no quedo registrada para aprobacion. Reintenta el turno."
    turn.last_task_state = task_state
    turn.last_model_alias_used = model_alias
    turn.model_notice = response
    turn.agent_runtime.attach_cycle_result(
        turn_job.job_id,
        plan=None,
        pending_patch=None,
        task_state=task_state.to_dict(),
        artifacts={
            "workflow_nodes": ["router", "interpret", "plan", "gather", current_step],
            "model_alias": model_alias,
            **(
                {"tool_loop_error": message, "tool_loop_error_type": error.__class__.__name__}
                if native_loop
                else {"model_error": message, "model_error_type": error.__class__.__name__}
            ),
            "selected_paths": list(retrieval.selected_paths if retrieval else ()),
            "pipeline_kind": getattr(interpretation, "kind", ""),
            "validation_status": "BLOCKED",
            "validation_issues": [message],
        },
        affected_paths=turn._job_affected_paths_from_cycle(interpretation, None, None),
        final_result=response[:1200],
        awaiting_approval=False,
        blocked=True,
        failed=False,
    )
    turn.session.save()
    return response
