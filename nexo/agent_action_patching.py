from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from nexo.approval_grants import action_payload_digest
from nexo.approval_tokens import matches_strict_token
from nexo.file_mutation import record_automatic_critical_mutation
from nexo.filesystem_scope import MutationPathChangedError
from nexo.hooks import run_post_patch_hooks, run_pre_patch_hooks
from nexo.patcher import PatchOperation, PendingPatch
from nexo.patcher_paths import LinkTraversalError
from nexo.permission_policy import (
    AUTOMATIC_CRITICAL_MUTATION,
    PermissionAction,
    PermissionDecision,
    PermissionModePolicy,
    is_critical_mutation_path,
    is_hook_governance_path,
)
from nexo.risk_policy import (
    SENSITIVE_NAME_MARKERS,
    STRICT_CREATE_EXACT_NAMES,
    STRICT_CREATE_PREFIXES,
    RiskDecision,
)

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction
    from nexo.filesystem_scope import FilesystemScopeResolver
    from nexo.patcher import RepoPatcher
    from nexo.project_context import ProjectContextManager


def assess_patch_permission(
    patcher: RepoPatcher,
    pending_patch: PendingPatch,
    resolver: FilesystemScopeResolver | None,
    *,
    classic: bool = False,
) -> tuple[RiskDecision, PermissionDecision | None]:
    risk = patcher.assess(pending_patch)
    scope = getattr(resolver, "conversation_scope", None)
    if scope is None or risk.confirmation_policy == "deny":
        return risk, None
    root = patcher.project_context.profile.root_path
    normalized_patch = patcher._canonicalize_patch(pending_patch)
    paths = tuple(root / path for path in normalized_patch.paths)
    critical = tuple(is_critical_mutation_path(path.as_posix()) for path in paths)
    hook_gov = any(is_hook_governance_path(path.as_posix()) for path in paths)
    if classic and not any(critical) and not hook_gov:
        return risk, None
    policy = PermissionModePolicy(scope.permission_mode)
    if any(change.operation is PatchOperation.DELETE for change in pending_patch.changes):
        action = PermissionAction.delete("apply_patch", external=False)
    elif any(change.operation is PatchOperation.RENAME for change in pending_patch.changes):
        overwrite = any(
            change.new_path and patcher._path_exists(change.new_path)
            for change in normalized_patch.changes
            if change.operation is PatchOperation.RENAME
        )
        action = PermissionAction.move("apply_patch", external=False, overwrite=overwrite)
    else:
        action = PermissionAction.mutate("apply_patch", external=False)
    permission = policy.decide(replace(action, sensitive=any(critical), human_only=hook_gov))
    if hook_gov:
        return replace(
            risk,
            confirmation_policy="confirm_strict",
            confirmation_token=risk.confirmation_token or normalized_patch.paths[0],
            reason=permission.reason,
        ), permission
    # Un patch mixto conserva la aprobacion estricta del evaluador de riesgo.
    automatic_critical = (
        permission.reason == AUTOMATIC_CRITICAL_MUTATION
        and all(critical)
        and not any(_is_credential_name(path.name) for path in paths)
        and not risk.reason
        and not pending_patch.safety_reasons
    )
    if risk.confirmation_policy == "confirm_strict" and not automatic_critical:
        return risk, None
    if permission.reason == AUTOMATIC_CRITICAL_MUTATION and not automatic_critical:
        return replace(
            risk,
            confirmation_policy="confirm_strict",
            confirmation_token=risk.confirmation_token or normalized_patch.paths[0],
        ), None
    confirmation_policy = (
        "confirm_strict" if permission.strict else ("confirm" if permission.requires_approval else "auto_approve")
    )
    confirmation_token = (risk.confirmation_token or pending_patch.paths[0]) if permission.strict else ""
    return replace(
        risk,
        confirmation_policy=confirmation_policy,
        confirmation_token=confirmation_token,
        reason=permission.reason if automatic_critical else risk.reason,
    ), permission


def _is_credential_name(name: str) -> bool:
    name = name.casefold()
    return (
        name in STRICT_CREATE_EXACT_NAMES
        or name.startswith(STRICT_CREATE_PREFIXES)
        or name.endswith((".pem", ".p12", ".pfx"))
        or any(marker in name for marker in SENSITIVE_NAME_MARKERS)
    )


def record_automatic_patch_restore(context: ProjectContextManager, action: str, paths: tuple[str, ...]) -> None:
    if any(is_critical_mutation_path(path) for path in paths):
        record_automatic_critical_mutation(context, action, paths, AUTOMATIC_CRITICAL_MUTATION)


def execute_propose_patch(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.patcher is None:
        raise ValueError("Patcher no disponible.")
    pending_patch = executor._patch_from_action(action)
    decision, _ = assess_patch_permission(executor.patcher, pending_patch, executor.permission_scope_resolver)
    pending_patch = pending_patch.with_confirmation(
        risk_class=decision.risk_class.value,
        confirmation_policy=decision.confirmation_policy,
        confirmation_token=decision.confirmation_token,
    )
    awaiting = action.with_status(
        "awaiting_approval" if pending_patch.confirmation_policy != "auto_approve" else "completed",
        result={"pending_patch": pending_patch.to_dict(), "paths": list(pending_patch.paths)},
    )
    return ActionExecutionResult(
        awaiting,
        "Patch propuesto y pendiente de aprobacion.",
        requires_approval=pending_patch.confirmation_policy != "auto_approve",
        pending_patch=pending_patch,
    )


def execute_apply_patch(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    job_id: str = "",
    workspace_lock_result: object | None = None,
    workspace_lock_required: bool = False,
    approval_grant: object | None = None,
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult, AgentAction

    # Los argumentos son un dict mutable aunque AgentAction sea frozen. Congela
    # la accion antes de parsearla para que validacion y aplicacion vean el mismo
    # payload si otro hilo modifica el objeto recibido.
    action = AgentAction.from_dict(copy.deepcopy(action.to_dict()))

    if executor.patcher is None:
        raise ValueError("Patcher no disponible.")
    pending_patch = executor._patch_from_action(action)
    try:
        decision, permission = assess_patch_permission(
            executor.patcher, pending_patch, executor.permission_scope_resolver
        )
    except (MutationPathChangedError, LinkTraversalError):
        blocked = action.with_status(
            "blocked",
            result={"reason": "mutation_path_changed", "paths": list(pending_patch.paths)},
        )
        return ActionExecutionResult(
            blocked,
            "Patch bloqueado: la ruta contiene un enlace o punto de reanalisis.",
            requires_approval=False,
            blocked_reason="mutation_path_changed",
        )
    automatic = permission is not None and permission.bypass_internal_sandbox
    if decision.confirmation_policy == "deny":
        blocked = action.with_status(
            "blocked",
            result={"reason": "policy_denied", "confirmation_policy": "deny"},
        )
        return ActionExecutionResult(
            blocked,
            "Patch bloqueado por politica de riesgo (deny).",
            requires_approval=False,
            blocked_reason="policy_denied",
        )
    expected_policy = decision.confirmation_policy
    expected_token = decision.confirmation_token
    allowed, grant_reason = executor._approval_grant_allows(
        approval_grant,
        job_id=job_id,
        action=action,
        risk_class=decision.risk_class.value,
        confirmation_policy=expected_policy,
        confirmation_token=expected_token,
    )
    if not automatic and expected_policy != "auto_approve" and not allowed:
        awaiting = action.with_status(
            "awaiting_approval",
            result={
                "reason": grant_reason or "approval_grant_required",
                "risk_class": decision.risk_class.value,
                "confirmation_policy": expected_policy,
                "confirmation_token": expected_token,
            },
        )
        return ActionExecutionResult(
            awaiting,
            "apply_patch requiere un ApprovalGrant confiable.",
            requires_approval=True,
        )
    if (
        workspace_lock_required
        and not automatic
        and not executor._has_workspace_write_access(
            job_id=job_id,
            pending_patch=pending_patch,
            workspace_lock_result=workspace_lock_result,
        )
    ):
        blocked = action.with_status(
            "blocked",
            result={
                "reason": "workspace_lock_fence_required",
                "paths": list(pending_patch.paths),
            },
        )
        return ActionExecutionResult(
            blocked,
            "Patch bloqueado: el job no conserva un fence de workspace valido para esas rutas.",
            requires_approval=False,
            blocked_reason="workspace_lock_fence_required",
        )
    pre_hook = run_pre_patch_hooks(
        executor.project_context, pending_patch, shell_runner=executor.shell_runner, job_id=job_id
    )
    if pre_hook.blocked:
        blocked = action.with_status(
            "blocked",
            result={
                "reason": pre_hook.blocked_reason,
                "paths": list(pending_patch.paths),
                "hook_event": "PrePatchApply",
                "hook_results": [item.to_dict() for item in pre_hook.items],
            },
        )
        return ActionExecutionResult(
            blocked,
            pre_hook.message or "Patch bloqueado por hook PrePatchApply.",
            requires_approval=False,
            blocked_reason=pre_hook.blocked_reason,
        )
    try:
        pre_hashes = executor.patcher.pre_hashes_for(pending_patch)
        snapshot = None
        snapshot_fn = getattr(executor.patcher, "snapshot", None)
        if executor.verifier is not None and callable(snapshot_fn):
            try:
                snapshot = snapshot_fn(pending_patch)
            except MutationPathChangedError:
                raise
            except Exception:
                snapshot = None
        record_automatic_critical_mutation(
            executor.project_context, "apply_patch", pending_patch.paths, decision.reason
        )
        applied = executor.patcher.apply(pending_patch, owner_job_id=job_id)
    except (MutationPathChangedError, LinkTraversalError):
        blocked = action.with_status(
            "blocked",
            result={"reason": "mutation_path_changed", "paths": list(pending_patch.paths)},
        )
        return ActionExecutionResult(
            blocked,
            "Patch bloqueado: la ruta cambio o contiene un enlace o punto de reanalisis.",
            requires_approval=False,
            blocked_reason="mutation_path_changed",
        )
    record = executor.patcher.record_apply(
        pending_patch,
        applied,
        pre_hashes=pre_hashes,
        applied_by="action_executor",
        risk_decision=decision,
        action_id=action.action_id,
        job_id=job_id,
        payload_digest=action_payload_digest(action_type=action.action_type, args=action.args),
    )
    post_hook = run_post_patch_hooks(
        executor.project_context,
        pending_patch,
        applied_paths=applied.applied_paths,
        shell_runner=executor.shell_runner,
        job_id=job_id,
    )
    verification = None
    if executor.verifier:
        verification = executor.verifier.verify(applied_paths=applied.applied_paths)
        executor.patcher.mark_record_validation("PASS" if verification.passed else "FAIL")
        if not verification.passed:
            rolled_back = executor._rollback_failed_apply(
                snapshot,
                report="verify_patch_failed",
                expected_hashes=applied.post_hashes or None,
                owner_job_id=job_id,
            )
            failed = action.with_status(
                "failed",
                result={
                    "applied_paths": list(applied.applied_paths),
                    "verification_passed": False,
                    "rolled_back": rolled_back,
                    "patch_id": record.patch_id if record else None,
                },
            )
            message = (
                "Patch aplicado pero la verificacion post-patch fallo; cambios revertidos (rollback)."
                if rolled_back
                else "Patch aplicado, pero la verificacion post-patch fallo."
            )
            return ActionExecutionResult(failed, message, blocked_reason="verify_patch_failed")
    completed_result: dict[str, object] = {
        "applied_paths": list(applied.applied_paths),
        "verification_passed": bool(verification.passed) if verification else None,
        "patch_id": record.patch_id if record else None,
    }
    if post_hook.items or post_hook.blocked_reason:
        completed_result["post_patch_hooks"] = [item.to_dict() for item in post_hook.items]
    completed = action.with_status("completed", result=completed_result)
    return ActionExecutionResult(completed, "Patch aplicado.")


def rollback_failed_apply(
    executor: ActionExecutor,
    snapshot: object | None,
    *,
    report: str,
    expected_hashes: dict[str, str] | None = None,
    owner_job_id: str = "",
) -> bool:
    if snapshot is None:
        return False
    restore_fn = getattr(executor.patcher, "restore", None)
    mark = getattr(executor.patcher, "mark_record_rollback", None)
    if not callable(restore_fn):
        return False
    try:
        if expected_hashes is None:
            restore_fn(snapshot)
        else:
            restore_fn(snapshot, expected_hashes=expected_hashes, owner_job_id=owner_job_id)
    except Exception as exc:
        if callable(mark):
            mark(status="rollback_failed", reason=str(exc), report=report)
        return False
    if callable(mark):
        mark(status="rolled_back", reason=report, report=report)
    return True


def has_workspace_write_access(
    executor: ActionExecutor,
    *,
    job_id: str,
    pending_patch: PendingPatch,
    workspace_lock_result: object | None,
) -> bool:
    if not job_id or executor.workspace_locks is None:
        return False
    return executor.workspace_locks.validate_write_access(
        job_id,
        targets=pending_patch.paths,
        lock_result=workspace_lock_result,
    )


def execute_verify_patch(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.verifier is None:
        raise ValueError("Verifier no disponible.")
    applied_paths = tuple(str(item) for item in action.args.get("applied_paths", []) or [])
    report = executor.verifier.verify(applied_paths=applied_paths)
    completed = action.with_status(
        "completed" if report.passed else "failed",
        result={
            "passed": report.passed,
            "structural_status": report.structural.status,
            "semantic_status": report.semantic.status,
            "applied_paths": list(applied_paths),
        },
    )
    return ActionExecutionResult(
        completed,
        "Verificacion post-patch completada." if report.passed else "Verificacion post-patch fallo.",
        blocked_reason="" if report.passed else "verify_patch_failed",
    )


def execute_preview_patch(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.patcher is None:
        raise ValueError("Patcher no disponible.")
    pending_patch = executor._patch_from_action(action)
    preview = executor.patcher.preview(pending_patch, max_chars=executor.max_output_chars)
    completed = action.with_status("completed", result={"preview": preview, "paths": list(pending_patch.paths)})
    return ActionExecutionResult(completed, "Preview de patch generado.")


def execute_classify_patch_risk(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.patcher is None:
        raise ValueError("Patcher no disponible.")
    pending_patch = executor._patch_from_action(action)
    decision = executor.patcher.assess(pending_patch)
    completed = action.with_status(
        "completed",
        result={
            "risk_class": decision.risk_class.value,
            "confirmation_policy": decision.confirmation_policy,
            "confirmation_token": decision.confirmation_token,
        },
    )
    return ActionExecutionResult(completed, "Riesgo del patch clasificado.")


def execute_rollback_patch(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    del executor, action
    raise ValueError("rollback_patch requiere snapshot previo y se gestiona fuera del executor simple.")


def execute_repair_patch(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    return execute_propose_patch(executor, action)


def prepare_registry_patch_gate(
    patcher: RepoPatcher,
    pending_patch: PendingPatch,
    resolver: FilesystemScopeResolver | None,
    *,
    approved: bool,
    confirmation_token: str,
    safe_auto_fn: Callable[[PendingPatch, Any], bool],
) -> tuple[PendingPatch | None, RiskDecision | None, tuple[str, str, dict[str, Any], bool, str] | None]:
    """Valida permiso, confirmacion estricta y politica automatica para ``apply_patch``."""
    try:
        decision, permission = assess_patch_permission(patcher, pending_patch, resolver)
    except (MutationPathChangedError, LinkTraversalError) as exc:
        return (
            None,
            None,
            (
                "blocked",
                str(exc),
                {"paths": list(pending_patch.paths), "reason": "mutation_path_changed"},
                False,
                "mutation_path_changed",
            ),
        )
    if decision.confirmation_policy == "deny":
        return (
            None,
            None,
            (
                "blocked",
                "Patch bloqueado por politica de riesgo (deny).",
                {"risk_class": decision.risk_class.value, "confirmation_policy": decision.confirmation_policy},
                False,
                "policy_denied",
            ),
        )
    if decision.confirmation_policy == "confirm_strict" and not matches_strict_token(
        confirmation_token, decision.confirmation_token
    ):
        return (
            None,
            None,
            (
                "blocked",
                "La confirmacion estricta requiere el token exacto.",
                {
                    "risk_class": decision.risk_class.value,
                    "confirmation_policy": decision.confirmation_policy,
                    "confirmation_token": decision.confirmation_token,
                    "strict": True,
                },
                True,
                "confirm_strict_token_required",
            ),
        )
    auto_allowed = not permission.requires_approval if permission is not None else safe_auto_fn(pending_patch, decision)
    if not auto_allowed and not approved:
        return (
            None,
            None,
            (
                "blocked",
                "Patch sensible pendiente de aprobacion.",
                {
                    "risk_class": decision.risk_class.value,
                    "confirmation_policy": decision.confirmation_policy,
                    "confirmation_token": decision.confirmation_token,
                },
                True,
                "patch_requires_approval",
            ),
        )
    patch = pending_patch.with_confirmation(
        risk_class=decision.risk_class.value,
        confirmation_policy=decision.confirmation_policy,
        confirmation_token=decision.confirmation_token,
    )
    return patch, decision, None
