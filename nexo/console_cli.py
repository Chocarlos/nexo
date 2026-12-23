"""Console: superficie operacional para lanzar y revisar misiones (GAP-NEXO-003/014).

Nombre neutro propio de Nexo ("Console") — no usa terminos de productos de
terceros. Funciones transport-agnosticas reusadas por el comando `/mission` de la
CLI (in-process, sin browser-auth gap) y, mas adelante, por la Console web
(`GET /console`). Operan sobre el backend YA operativo:
- crear mision con contexto (@file/@folder/@symbol) + modelo + effort que el
  modelo REALMENTE usa (no controles fake);
- ver el diff propuesto (redactado, fence);
- localizar el reporte de la mision.

No introducen un nuevo path de escritura ni saltan approvals: create_job y los
endpoints/handlers de approval/diff existentes siguen gobernando.
"""

from __future__ import annotations

from copy import deepcopy

from nexo.context_items import ContextItemStore
from nexo.contracts import ReasoningEffort
from nexo.diff_view import build_diff_view
from nexo.git_workflow import (
    GitWorktreePlan,
    plan_managed_worktree_remove,
    resolve_managed_worktree_target,
    validate_worktree_ref,
)
from nexo.http_routes_context import build_mission_context_artifacts
from nexo.job_model_routing import KNOWN_MODEL_ALIASES, effort_to_max_steps
from nexo.jobs import ACTIVE_JOB_STATUSES

FORKABLE_ARTIFACT_KEYS = (
    "context_item_ids",
    "context_items",
    "context_preview",
    "context_token_estimate",
    "model_alias",
    "reasoning_effort",
    "max_decision_steps",
    "mission_mode",
    "requested_file_changes_enabled",
    "file_changes_enabled",
)


def _components(tool_registry):
    """(ctx, inventory, store) desde el tool_registry in-process, o None sin workspace."""
    ctx = getattr(tool_registry, "project_context", None)
    if ctx is None:
        return None
    inventory = getattr(tool_registry, "inventory", None)
    store = ContextItemStore(ctx.profile.data_dir)
    return ctx, inventory, store


def parse_mission_args(rest: str) -> dict:
    """Parsea `<objetivo/@mentions> [--model X] [--effort Y] [--worktree N] [--auto]`.

    Las flags pueden ir en cualquier posicion; el resto (objetivo + @mentions)
    queda en `text`. Quita comillas envolventes del objetivo.
    """
    tokens = str(rest or "").split()
    model_alias = ""
    reasoning_effort = ""
    worktree_name = ""
    autonomous = False
    remaining: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "--model" and i + 1 < len(tokens):
            model_alias = tokens[i + 1]
            i += 2
            continue
        if token == "--effort" and i + 1 < len(tokens):
            reasoning_effort = tokens[i + 1]
            i += 2
            continue
        if token in {"--worktree", "--worktree-name"} and i + 1 < len(tokens):
            worktree_name = tokens[i + 1]
            i += 2
            continue
        if token in {"--auto", "--autonomous"}:
            autonomous = True
            i += 1
            continue
        remaining.append(token)
        i += 1
    text = " ".join(remaining).strip().strip('"').strip("'").strip()
    return {
        "text": text,
        "model_alias": model_alias,
        "reasoning_effort": reasoning_effort,
        "worktree_name": worktree_name,
        "autonomous": autonomous,
    }


def parse_mission_fork_args(rest: str) -> dict:
    tokens = str(rest or "").split()
    source_job_id = ""
    worktree_name = ""
    remaining: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in {"--worktree", "--worktree-name"} and i + 1 < len(tokens):
            worktree_name = tokens[i + 1]
            i += 2
            continue
        if not source_job_id:
            source_job_id = token
        else:
            remaining.append(token)
        i += 1
    return {
        "source_job_id": source_job_id,
        "worktree_name": worktree_name,
        "objective": " ".join(remaining).strip().strip('"').strip("'").strip(),
    }


def _worktree_artifact(tool_registry, worktree_name: str) -> dict[str, object]:
    worktree_name = str(worktree_name or "").strip()
    if not worktree_name:
        return {}
    comp = _components(tool_registry)
    if comp is None:
        raise ValueError("worktree_name requiere un workspace activo")
    ctx, _, _ = comp
    safe_name = validate_worktree_ref(worktree_name, field="worktree_name")
    target = resolve_managed_worktree_target(ctx.profile.root_path, safe_name)
    return {"worktree": {"name": target.name}}


def build_mission_artifacts(
    tool_registry,
    *,
    mentions: str = "",
    model_alias: str = "",
    reasoning_effort: str = "",
    worktree_name: str = "",
) -> dict:
    """Construye los artifacts de la mision (contexto + model/effort), fail-closed.

    Mismo efecto real que el path HTTP (GAP-NEXO-014): `model_alias` lo consume
    `model_alias_for_job`; `reasoning_effort` -> `max_decision_steps` lo consume
    `JobExecutor._max_steps_for`. model/effort invalidos -> ValueError.
    """
    artifacts: dict[str, object] = {}
    comp = _components(tool_registry)
    mentions = str(mentions or "").strip()
    if comp is not None and mentions:
        ctx, inventory, store = comp
        artifacts.update(build_mission_context_artifacts(ctx, inventory, store, mentions=mentions))
    model_alias = str(model_alias or "").strip()
    if model_alias:
        if model_alias not in KNOWN_MODEL_ALIASES:
            raise ValueError(f"model_alias invalido: {model_alias!r} (usa /mission models para ver los validos)")
        artifacts["model_alias"] = model_alias
    reasoning_effort = str(reasoning_effort or "").strip()
    if reasoning_effort:
        effort = ReasoningEffort.from_value(reasoning_effort)
        if effort is None:
            raise ValueError(f"reasoning_effort invalido: {reasoning_effort!r}")
        artifacts["reasoning_effort"] = effort.value
        artifacts["max_decision_steps"] = effort_to_max_steps(effort)
    artifacts.update(_worktree_artifact(tool_registry, worktree_name))
    return artifacts


def console_new_mission(
    runtime,
    tool_registry,
    *,
    objective: str,
    mentions: str = "",
    model_alias: str = "",
    reasoning_effort: str = "",
    worktree_name: str = "",
    autonomous: bool = False,
):
    """Crea (y encola) una mision con contexto + modelo + effort. Devuelve el AgentJob."""
    objective = str(objective or "").strip()
    if not objective:
        raise ValueError("objetivo requerido")
    artifacts = build_mission_artifacts(
        tool_registry,
        mentions=mentions,
        model_alias=model_alias,
        reasoning_effort=reasoning_effort,
        worktree_name=worktree_name,
    )
    return runtime.create_job(
        kind="task",
        objective=objective,
        input_query=objective,
        autonomous=bool(autonomous),
        artifacts=artifacts,
    )


def console_fork_mission(
    runtime,
    tool_registry,
    *,
    source_job_id: str,
    worktree_name: str,
    objective: str = "",
):
    """Crea un fork de sesion hacia un worktree existente, sin copiar estado ejecutable."""
    source_job_id = str(source_job_id or "").strip()
    if not source_job_id:
        raise ValueError("source_job_id requerido")
    if not str(worktree_name or "").strip():
        raise ValueError("worktree_name requerido")
    source = runtime.get_job(source_job_id)
    source_artifacts = source.artifacts if isinstance(source.artifacts, dict) else {}
    artifacts = {key: deepcopy(source_artifacts[key]) for key in FORKABLE_ARTIFACT_KEYS if key in source_artifacts}
    artifacts.update(_worktree_artifact(tool_registry, worktree_name))
    artifacts["mission_fork"] = True
    artifacts["forked_from_job_id"] = source.job_id
    artifacts["forked_from_status"] = source.status
    fork_objective = str(objective or source.objective).strip()
    return runtime.create_job(
        kind=source.kind,
        objective=fork_objective,
        input_query=fork_objective if objective else source.input_query,
        priority=source.priority,
        autonomous=bool(source.autonomous),
        artifacts=artifacts,
    )


def console_cleanup_worktree_plan(runtime, tool_registry, job_id: str) -> GitWorktreePlan:
    """Prepara cleanup gobernado del worktree asociado a una mision terminal."""
    job_id = str(job_id or "").strip()
    if not job_id:
        raise ValueError("job_id requerido")
    job = runtime.get_job(job_id)
    if job.status in ACTIVE_JOB_STATUSES:
        raise ValueError(f"la mision sigue activa ({job.status}); cancela o espera el cierre antes del cleanup")
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    raw_worktree = artifacts.get("worktree")
    worktree = raw_worktree if isinstance(raw_worktree, dict) else {}
    raw_name = str(worktree.get("name", "") or "").strip()
    if not raw_name:
        raise ValueError("la mision no declara worktree gestionado")
    worktree_name = validate_worktree_ref(raw_name, field="worktree_name")
    comp = _components(tool_registry)
    if comp is None:
        raise ValueError("cleanup requiere un workspace activo")
    ctx, _, _ = comp
    return plan_managed_worktree_remove(ctx.profile.root_path, worktree_name)


def console_diff(runtime, tool_registry, job_id: str) -> dict:
    """View-model del diff propuesto de una mision (redactado, fence). Reusa build_diff_view."""
    job = runtime.get_job(str(job_id))
    ctx = getattr(tool_registry, "project_context", None)
    return build_diff_view(job, project_context=ctx)


def console_report_path(runtime, job_id: str) -> str:
    """Ruta del reporte de la mision (vacia si aun no se genero)."""
    job = runtime.get_job(str(job_id))
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    return str(artifacts.get("mission_report_path", "") or "")
