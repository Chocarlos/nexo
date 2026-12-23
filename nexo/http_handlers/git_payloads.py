from __future__ import annotations

from pathlib import Path

from nexo.git_workflow import GitReader, GitWorktreePlan, plan_managed_worktree_add, plan_managed_worktree_remove
from nexo.http_handlers.http_action_grants import http_action_digest
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import RiskClass
from nexo.shell_runner import PendingAction, SafeShellRunner

_WORKTREE_CONFIRMATION_TOKEN = "git worktree"
_WORKTREE_GRANT_KIND = "git_worktree"


def worktrees_payload(handler) -> dict[str, object]:
    try:
        return GitReader(handler._project_root()).worktrees_payload()
    except Exception as exc:
        return {
            "schema": "nexo.git_worktrees",
            "version": "1.0",
            "local_only": True,
            "read_only": True,
            "available": False,
            "reason": redact_sensitive_text(str(exc), 400),
            "worktrees": [],
            "summary": {"total": 0, "current": 0, "detached": 0, "bare": 0},
        }


def mutate_worktree_payload(handler, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Prepare or execute a governed managed-worktree mutation over HTTP.

    Two-step per-action grant: the plan is recomputed server-side, scoped under
    ``<repo>.worktrees/``. The first request (no grant) issues an unguessable,
    single-use, TTL-bound ``approval_grant_id`` bound to the exact recomputed
    plan and returns ``428``. Only a request that redeems a matching grant
    executes. This replaces the shared constant confirm_strict token, so a grant
    for ``remove feature-x`` can never execute ``remove feature-y``.
    """
    root = Path(handler._project_root()).resolve()
    plan = _plan_from_body(root, body)
    action_digest = http_action_digest(action_kind=_WORKTREE_GRANT_KIND, argv=plan.argv)
    grants = getattr(handler, "http_action_grants", None)
    if grants is None:
        # Fail-closed: sin store de grants NUNCA se ejecuta una accion destructiva.
        payload = _plan_payload(plan)
        payload.update({"executed": False, "requires_approval": True, "reason": "approval store no disponible"})
        return 503, payload

    grant_id = str(body.get("approval_grant_id", "") or "")
    redeemed, reason = (
        grants.redeem(grant_id=grant_id, action_kind=_WORKTREE_GRANT_KIND, action_digest=action_digest)
        if grant_id
        else (False, "http_grant_missing")
    )
    if not redeemed:
        issued = grants.issue(action_kind=_WORKTREE_GRANT_KIND, action_digest=action_digest)
        payload = _plan_payload(plan)
        payload.update(
            {
                "executed": False,
                "requires_approval": True,
                "approval_grant_id": issued["grant_id"],
                "grant_expires_at": issued["expires_at"],
                "grant_ttl_seconds": issued["ttl_seconds"],
                "reason": _grant_prompt_reason(reason),
            }
        )
        return 428, payload

    pending = PendingAction(
        description=f"Ejecutar git worktree gestionado: {plan.action} {plan.name or plan.branch}",
        argv=list(plan.argv),
        cwd=str(root),
        requires_confirmation=True,
        origin="http",
        risk_class=RiskClass.SHELL_GIT_WRITE.value,
        confirmation_policy="confirm_strict",
        confirmation_token=_WORKTREE_CONFIRMATION_TOKEN,
    )
    # El grant recien redimido es la evidencia que exige el borde del runner.
    result = _shell_runner_for(handler, root).execute(pending, strict_approval_ref=grant_id)
    payload = _plan_payload(plan)
    payload.update(
        {
            "executed": True,
            "requires_approval": False,
            "returncode": result.returncode,
            "stdout": redact_sensitive_text(result.stdout, 4000),
            "stderr": redact_sensitive_text(result.stderr, 4000),
        }
    )
    if result.returncode != 0:
        payload["ok"] = False
        return 409, payload
    payload["ok"] = True
    return 200, payload


def _plan_from_body(root: Path, body: dict[str, object]) -> GitWorktreePlan:
    action = str(body.get("action", body.get("op", "create")) or "create").strip().lower()
    if action in {"create", "add", "fork"}:
        branch = str(
            body.get(
                "branch",
                body.get("worktree_name", body.get("name", "")),
            )
            or ""
        ).strip()
        if not branch:
            raise ValueError("branch requerido para crear worktree")
        name = str(body.get("name", body.get("worktree_name", "")) or "").strip()
        base_ref = str(body.get("base_ref", "HEAD") or "HEAD").strip()
        return plan_managed_worktree_add(root, branch, base_ref=base_ref, name=name)
    if action in {"remove", "rm", "delete", "cleanup"}:
        target = str(body.get("target", body.get("name", body.get("path", ""))) or "").strip()
        if not target:
            raise ValueError("target requerido para remover worktree")
        return plan_managed_worktree_remove(root, target)
    raise ValueError("action de worktree invalida; usa create o remove")


def _grant_prompt_reason(redeem_reason: str) -> str:
    mapping = {
        "http_grant_missing": "reenvia con approval_grant_id para ejecutar (grant per-accion, single-use)",
        "http_grant_unknown": "grant desconocido o ya consumido; usa el approval_grant_id recien emitido",
        "http_grant_consumed": "grant ya consumido; usa el approval_grant_id recien emitido",
        "http_grant_expired": "grant expirado; usa el approval_grant_id recien emitido",
        "http_grant_action_mismatch": "el grant no coincide con esta accion exacta; usa el recien emitido",
    }
    return mapping.get(redeem_reason, "requiere approval_grant_id valido")


def _plan_payload(plan: GitWorktreePlan) -> dict[str, object]:
    return {
        "schema": "nexo.git_worktree_mutation",
        "version": "1.0",
        "local_only": True,
        "action": plan.action,
        "risk_class": RiskClass.SHELL_GIT_WRITE.value,
        "confirmation_policy": "confirm_strict",
        "approval_method": "per_action_grant",
        "plan": plan.to_dict(),
        "worktree": {
            "name": plan.name,
            "branch": redact_sensitive_text(plan.branch, 240),
            "base_ref": redact_sensitive_text(plan.base_ref, 120),
            "path": redact_sensitive_text(plan.path, 600),
        },
    }


def _shell_runner_for(handler, root: Path):
    engine = getattr(handler, "engine", None)
    runner = getattr(engine, "shell_runner", None) if engine is not None else None
    if runner is not None:
        return runner
    return SafeShellRunner(root, timeout_seconds=30)
