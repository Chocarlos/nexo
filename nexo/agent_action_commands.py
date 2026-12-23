from __future__ import annotations

import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from nexo.approval_grants import validate_approval_grant
from nexo.permission_policy import PermissionAction, PermissionDecision, PermissionModePolicy
from nexo.risk_policy import stricter_policy
from nexo.shell_runner import PendingAction, as_agent_origin

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction


def _command_permission(executor: ActionExecutor, action_kind: str) -> PermissionDecision | None:
    resolver = getattr(executor, "permission_scope_resolver", None)
    scope = getattr(resolver, "conversation_scope", None)
    if scope is None:
        return None
    return PermissionModePolicy(scope.permission_mode).decide(PermissionAction.execute(action_kind))


def _central_pending(pending: PendingAction, permission: PermissionDecision | None) -> PendingAction:
    if permission is None or not permission.requires_approval:
        return pending
    # El modo de permisos solo puede endurecer: una politica mas estricta del
    # riesgo (confirm_strict, deny) y su token sobreviven al modo.
    policy = stricter_policy(pending.confirmation_policy, "confirm")
    return replace(
        pending,
        requires_confirmation=True,
        confirmation_policy=policy,
        confirmation_token=pending.confirmation_token if policy != "confirm" else "",
    )


def execute_run_safe_command(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    approval_grant: object | None = None,
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.shell_runner is None:
        raise ValueError("Shell runner no disponible.")
    command = str(action.args.get("command", ""))
    permission = _command_permission(executor, action.action_type)
    # Informe #25 3.2: el bypass por modo de permisos no cubre un repo untrusted
    # sin aislamiento real. En ese caso se cae al circuito normal de
    # preparacion/aprobacion, que conserva allowlist, clasificacion de riesgo y
    # los gates del runner (ademas, RunCommandService fail-close por si solo).
    if (
        permission is not None
        and permission.bypass_internal_sandbox
        and not executor.shell_runner.untrusted_without_real_isolation()
    ):
        service = getattr(executor, "run_command_service", None)
        if service is None:
            raise ValueError("RunCommandService no disponible.")
        command_result = service.run_command(command, approved=False)
        if command_result.requires_approval:
            awaiting = action.with_status(
                "awaiting_approval",
                result={
                    "command": command_result.command,
                    "preview": command_result.preview,
                    "reason": command_result.artifacts.get("reason", ""),
                    "execution_status": "awaiting_approval",
                },
            )
            return ActionExecutionResult(
                awaiting,
                "La ejecucion del comando requiere aprobacion.",
                requires_approval=True,
                blocked_reason="needs_approval",
            )
        outcome = "pass" if command_result.ok and command_result.returncode == 0 else "fail"
        execution_status = "completed" if outcome == "pass" else "failed"
        completed = action.with_status(
            execution_status,
            result={
                "command": command_result.command,
                "stdout": command_result.output[: executor.max_output_chars],
                "stderr": "",
                "returncode": command_result.returncode,
                "execution_status": execution_status,
                "outcome": outcome,
            },
        )
        return ActionExecutionResult(
            completed,
            "Comando ejecutado." if outcome == "pass" else "La ejecucion del comando fallo.",
            blocked_reason="" if outcome == "pass" else command_result.status,
        )
    pending = as_agent_origin(executor.shell_runner.prepare_command(command))
    pending = _central_pending(pending, permission)
    allowed, grant_reason = executor._approval_grant_allows(
        approval_grant,
        job_id=job_id,
        action=action,
        risk_class=pending.risk_class,
        confirmation_policy=pending.confirmation_policy,
        confirmation_token=pending.confirmation_token,
    )
    requires_grant = pending.requires_confirmation or str(pending.confirmation_policy or "").strip() not in {
        "",
        "auto_approve",
    }
    if requires_grant and not allowed:
        awaiting = action.with_status(
            "awaiting_approval",
            result={
                "command": command,
                "risk_class": pending.risk_class,
                "confirmation_policy": pending.confirmation_policy,
                "confirmation_token": pending.confirmation_token,
                "reason": grant_reason or "approval_grant_required",
            },
        )
        return ActionExecutionResult(
            awaiting,
            "El comando seguro requiere aprobacion explicita.",
            requires_approval=True,
            pending_action=pending,
        )
    result = executor.shell_runner.execute(pending)
    outcome = "pass" if result.returncode == 0 else "fail"
    execution_status = "completed" if outcome == "pass" else "failed"
    completed = action.with_status(
        execution_status,
        result={
            "command": result.command_text,
            "stdout": result.stdout[: executor.max_output_chars],
            "stderr": result.stderr[: executor.max_output_chars],
            "returncode": result.returncode,
            "outcome": outcome,
            "execution_status": execution_status,
        },
    )
    return ActionExecutionResult(
        completed,
        "Comando ejecutado." if outcome == "pass" else "La ejecucion del comando fallo.",
        blocked_reason="" if outcome == "pass" else f"returncode={result.returncode}",
    )


def execute_run_read_only_command(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    approval_grant: object | None = None,
) -> ActionExecutionResult:
    return execute_run_safe_command(executor, action, job_id=job_id, approval_grant=approval_grant)


def approval_grant_allows(
    approval_grant: object | None,
    *,
    job_id: str,
    action: AgentAction,
    risk_class: str,
    confirmation_policy: str,
    confirmation_token: str = "",
) -> tuple[bool, str]:
    return validate_approval_grant(
        approval_grant,
        job_id=job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class=risk_class,
        confirmation_policy=confirmation_policy,
        confirmation_token=confirmation_token,
    )


def resolve_test_pending(executor: ActionExecutor, explicit_command: str) -> PendingAction | None:
    if executor.shell_runner is None:
        raise ValueError("Shell runner no disponible.")
    if not explicit_command:
        return executor.shell_runner.prepare_internal_test_action()
    prepare_test_command = getattr(executor.shell_runner, "prepare_test_command", None)
    if callable(prepare_test_command):
        return cast(PendingAction, prepare_test_command(explicit_command))
    return executor.shell_runner.prepare_command(explicit_command)


def execute_run_tests(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    approval_grant: object | None = None,
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.shell_runner is None:
        raise ValueError("Shell runner no disponible.")
    explicit_command = str(action.args.get("command", "")).strip()
    pending = executor._resolve_test_pending(explicit_command)
    if pending is None:
        completed = action.with_status(
            "completed",
            result={
                "status": "SKIP",
                "execution_status": "completed",
                "outcome": "skipped",
                "returncode": None,
                "detail": "No existe tests/.",
            },
        )
        return ActionExecutionResult(completed, "No hay suite de tests local (SKIP).")
    permission = _command_permission(executor, action.action_type)
    # Mismo guardia que run_safe_command (informe #25 3.2): el bypass por modo de
    # permisos no cubre un repo untrusted sin aislamiento real. Con
    # approved=True fijo, la 2.a llamada gastaba el snapshot de la 1.a y
    # ejecutaba el repo en el host sin ningun humano.
    if (
        permission is not None
        and permission.bypass_internal_sandbox
        and not executor.shell_runner.untrusted_without_real_isolation()
    ):
        service = getattr(executor, "run_command_service", None)
        if service is None:
            raise ValueError("RunCommandService no disponible.")
        command_result = service.run_command(
            pending.argv,
            cwd=pending.cwd,
            approved=False,
            timeout_seconds=float(executor.shell_runner.timeout_seconds),
        )
        outcome = "pass" if command_result.ok and command_result.returncode == 0 else "fail"
        execution_status = (
            command_result.status
            if command_result.status in {"timed_out", "cancelled", "needs_approval"}
            else "completed"
            if command_result.returncode is not None
            else command_result.status
        )
        completed = action.with_status(
            "completed",
            result={
                "command": command_result.command,
                "cwd": str(pending.cwd),
                "execution_status": execution_status,
                "outcome": outcome,
                "returncode": command_result.returncode,
                "timed_out": command_result.status == "timed_out",
                "stdout": command_result.output[: executor.max_output_chars],
                "stderr": "",
            },
        )
        return ActionExecutionResult(
            completed,
            "Tests ejecutados: PASS (returncode=0)."
            if outcome == "pass"
            else f"Tests ejecutados: FAIL (returncode={command_result.returncode}).",
            blocked_reason="" if outcome == "pass" else command_result.status,
        )
    pending = _central_pending(pending, permission)
    allowed, grant_reason = executor._approval_grant_allows(
        approval_grant,
        job_id=job_id,
        action=action,
        risk_class=pending.risk_class,
        confirmation_policy=pending.confirmation_policy,
        confirmation_token=pending.confirmation_token,
    )
    requires_grant = pending.requires_confirmation or str(pending.confirmation_policy or "").strip() not in {
        "",
        "auto_approve",
    }
    if requires_grant and not allowed:
        awaiting = action.with_status(
            "awaiting_approval",
            result={
                "command": pending.command_text,
                "risk_class": pending.risk_class,
                "confirmation_policy": pending.confirmation_policy,
                "confirmation_token": pending.confirmation_token,
                "reason": grant_reason or "approval_grant_required",
            },
        )
        return ActionExecutionResult(
            awaiting,
            "La ejecucion de tests requiere aprobacion explicita.",
            requires_approval=True,
            pending_action=pending,
        )
    try:
        result = executor.shell_runner.execute(pending)
    except subprocess.TimeoutExpired:
        timed = action.with_status(
            "failed",
            result={
                "command": pending.command_text,
                "cwd": str(pending.cwd),
                "execution_status": "timeout",
                "outcome": "unknown",
                "returncode": None,
                "timed_out": True,
                "stderr": f"Timeout tras {executor.shell_runner.timeout_seconds}s ejecutando tests.",
            },
        )
        return ActionExecutionResult(
            timed,
            "La ejecucion de tests excedio el timeout (outcome desconocido).",
            blocked_reason="tests_timeout",
        )
    outcome = "pass" if result.returncode == 0 else "fail"
    completed = action.with_status(
        "completed",
        result={
            "command": result.command_text,
            "cwd": str(pending.cwd),
            "execution_status": "completed",
            "outcome": outcome,
            "returncode": result.returncode,
            "timed_out": False,
            "stdout": result.stdout[: executor.max_output_chars],
            "stderr": result.stderr[: executor.max_output_chars],
        },
    )
    message = (
        "Tests ejecutados: PASS (returncode=0)."
        if outcome == "pass"
        else f"Tests ejecutados: FAIL (returncode={result.returncode})."
    )
    return ActionExecutionResult(completed, message)
