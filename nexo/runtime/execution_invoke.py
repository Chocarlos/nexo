"""Invocacion de una accion del job con el scope de evidencia que admita el executor."""

from __future__ import annotations

import inspect
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.jobs import AgentJob


@lru_cache(maxsize=64)
def _execute_supports_scope_for(func: object) -> bool:
    try:
        params = inspect.signature(func).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if "job_id" in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def execute_supports_scope(func: object) -> bool:
    """True si execute() acepta job_id/mission_id/source (scope de evidencia)."""
    try:
        return _execute_supports_scope_for(func)
    except TypeError:
        # Funciones no hasheables (p. ej. ciertos mocks): inspecciona sin cache.
        try:
            params = inspect.signature(func).parameters  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        return "job_id" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _execute_supports_kwarg(func: object, name: str) -> bool:
    try:
        params = inspect.signature(func).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def invoke_action(action_executor: Any, job: AgentJob, action: AgentAction, *, approval_grant: Any = None) -> Any:
    from nexo.skills.execution import job_action_denial, scope_for_job
    from nexo.skills.execution_context import skill_scopes

    registry = getattr(action_executor, "tool_registry", None)
    profile = getattr(getattr(action_executor, "project_context", None), "profile", None)
    root = getattr(profile, "root_path", Path.cwd())
    with skill_scopes((scope_for_job(job, registry, root),)):
        denial = job_action_denial(registry, action.action_type)
        if denial:
            return ActionExecutionResult(
                action=replace(action, status="blocked", result={"skill_denial": denial}),
                message="La Skill activa no permite esta accion.",
                blocked_reason=denial,
            )
        return _invoke_action_unscoped(action_executor, job, action, approval_grant=approval_grant)


def _invoke_action_unscoped(
    action_executor: Any, job: AgentJob, action: AgentAction, *, approval_grant: Any = None
) -> Any:
    # Discriminamos por la FIRMA, no por el texto del TypeError: si reintentaramos
    # execute(action) ante cualquier TypeError con "unexpected keyword", un
    # TypeError lanzado DENTRO del handler perderia job_id/mission_id/source y
    # con ello el scope de evidencia en el ledger.
    if not execute_supports_scope(action_executor.execute):
        return action_executor.execute(action)
    execute_kwargs: dict[str, Any] = {
        "job_id": job.job_id,
        "mission_id": str(job.artifacts.get("mission_id", "") or ""),
        "source": "agent_runtime",
    }
    if _execute_supports_kwarg(action_executor.execute, "workspace_lock_result"):
        execute_kwargs["workspace_lock_result"] = job.artifacts.get("workspace_lock_result")
    if _execute_supports_kwarg(action_executor.execute, "workspace_lock_required"):
        execute_kwargs["workspace_lock_required"] = bool(
            action.action_type == "apply_patch" or job.affected_paths or job.artifacts.get("workspace_lock_result")
        )
    if approval_grant is not None and _execute_supports_kwarg(action_executor.execute, "approval_grant"):
        execute_kwargs["approval_grant"] = approval_grant
    return action_executor.execute(action, **execute_kwargs)
