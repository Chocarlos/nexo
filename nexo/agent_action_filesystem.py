from __future__ import annotations

from typing import TYPE_CHECKING

from nexo.approval_grants import scrub_reserved_approval_fields
from nexo.risk_policy import RiskClass
from nexo.shell_runner import PendingAction

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction


REGISTRY_RUNTIME_ACTIONS = frozenset(
    {
        "list_roots",
        "search_files",
        "read_file",
        "read_many_files",
        "list_dir",
        "run_command",
        "write_file",
        "apply_file_diff",
        "multi_edit_file",
        "move_path",
        "rename_path",
        "delete_path",
        "add_working_directory",
        "open_as_project",
    }
)

# Estas acciones derivan su aprobacion de PermissionModePolicy en el executor.
# Los flags de confirmacion producidos por el modelo no son una autoridad.
CENTRAL_PERMISSION_ACTIONS = REGISTRY_RUNTIME_ACTIONS | frozenset(
    {
        "run_safe_command",
        "run_read_only_command",
        "run_tests",
        "propose_patch",
        "apply_patch",
        "repair_patch",
        "rollback_patch",
    }
)

_SERVER_RISK_BY_ACTION = {
    "list_roots": RiskClass.READ_ONLY.value,
    "search_files": RiskClass.READ_ONLY.value,
    "read_file": RiskClass.READ_ONLY.value,
    "read_many_files": RiskClass.READ_ONLY.value,
    "list_dir": RiskClass.READ_ONLY.value,
    "run_command": RiskClass.SHELL_BUILD_TOOL.value,
    "write_file": RiskClass.FILE_WRITE.value,
    "apply_file_diff": RiskClass.FILE_WRITE.value,
    "multi_edit_file": RiskClass.FILE_WRITE.value,
    "move_path": RiskClass.FILE_WRITE.value,
    "rename_path": RiskClass.FILE_WRITE.value,
    "delete_path": RiskClass.FILE_DELETE.value,
    "add_working_directory": RiskClass.FILE_WRITE.value,
    "open_as_project": RiskClass.FILE_WRITE.value,
}


def server_risk_for_action(action_type: str) -> str | None:
    return _SERVER_RISK_BY_ACTION.get(action_type)


def execute_registry_action(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str,
    mission_id: str,
    approval_grant: object | None,
    workspace_lock_result: object | None = None,
    workspace_lock_required: bool = False,
) -> ActionExecutionResult:
    """Ejecuta las tools de filesystem desde el runtime sin confiar en args de aprobacion."""

    from nexo.agent_actions import ActionExecutionResult

    registry = getattr(executor, "tool_registry", None)
    if registry is None:
        blocked = action.with_status("blocked", result={"error": "tool_registry_unavailable"})
        return ActionExecutionResult(
            blocked,
            "Registro de herramientas no disponible para la accion.",
            blocked_reason="tool_registry_unavailable",
        )

    scrubbed = scrub_reserved_approval_fields(action.args)
    args = {str(key): value for key, value in scrubbed.items()} if isinstance(scrubbed, dict) else {}
    call_context = {
        "_source": "agent_runtime",
        "_job_id": job_id,
        "_mission_id": mission_id,
        # El fence del job viaja con la accion: el servicio de mutacion lo revalida
        # justo antes de la operacion atomica (un grant de usuario no lo sustituye).
        "_workspace_lock_result": workspace_lock_result,
        "_workspace_lock_required": bool(workspace_lock_required),
    }
    tool_result = registry.execute(action.action_type, **call_context, **args)
    if bool(getattr(tool_result, "requires_approval", False)):
        artifacts = dict(getattr(tool_result, "artifacts", {}) or {})
        strict = bool(artifacts.get("strict", False))
        confirmation_policy = "confirm_strict" if strict else "confirm"
        confirmation_token = _confirmation_token(action) if strict else ""
        risk_class = server_risk_for_action(action.action_type) or action.risk_class
        allowed, grant_reason = executor._approval_grant_allows(
            approval_grant,
            job_id=job_id,
            action=action,
            risk_class=risk_class,
            confirmation_policy=confirmation_policy,
            confirmation_token=confirmation_token,
        )
        if not allowed:
            preview = str(artifacts.get("preview", "") or getattr(tool_result, "output", "") or "")
            result_payload = {
                **artifacts,
                "reason": grant_reason or "approval_grant_required",
                "risk_class": risk_class,
                "confirmation_policy": confirmation_policy,
                "confirmation_token": confirmation_token,
            }
            awaiting = action.with_status("awaiting_approval", result=result_payload)
            pending = PendingAction(
                description=preview or f"Aprobar {action.action_type}",
                argv=[action.action_type],
                cwd=str(executor.project_context.profile.root_path),
                requires_confirmation=True,
                risk_class=risk_class,
                confirmation_policy=confirmation_policy,
                confirmation_token=confirmation_token,
            )
            return ActionExecutionResult(
                awaiting,
                "La politica de permisos exige aprobacion antes de ejecutar la accion.",
                requires_approval=True,
                pending_action=pending,
            )
        tool_result = registry.execute(action.action_type, **call_context, **args, approved=True)

    status = str(getattr(tool_result, "status", "failed") or "failed")
    action_status = (
        "completed" if bool(getattr(tool_result, "ok", False)) else ("blocked" if status == "blocked" else "failed")
    )
    artifacts = dict(getattr(tool_result, "artifacts", {}) or {})
    output = str(getattr(tool_result, "output", "") or "")
    if output:
        artifacts.setdefault("content" if action.action_type in {"read_file", "read_many_files"} else "output", output)
    completed = action.with_status(action_status, result=artifacts)
    blocked_reason = str(getattr(tool_result, "blocked_reason", "") or "")
    return ActionExecutionResult(
        completed,
        output or blocked_reason or f"Accion {action.action_type}: {status}.",
        blocked_reason="" if action_status == "completed" else (blocked_reason or status),
    )


def _confirmation_token(action: AgentAction) -> str:
    args = action.args
    if action.action_type == "move_path":
        return f"move_path {args.get('source', '')} -> {args.get('destination', '')}".strip()
    if action.action_type == "rename_path":
        return f"rename_path {args.get('path', '')} -> {args.get('new_name', '')}".strip()
    path = str(args.get("path", "") or "").strip()
    return f"{action.action_type} {path or action.action_id}".strip()
