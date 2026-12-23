"""Intencion durable y reconciliacion de acciones con efecto ambiguo tras un corte.

Antes de ejecutar una accion el executor persiste su intencion (``running``). Si el
proceso se corta entre el efecto y el guardado del outcome, la accion queda ``running``
en disco: al reanudar se consulta el ledger por ``job_id`` + ``action_id`` en vez de
repetir el efecto a ciegas.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any, cast

from nexo.agent_actions import ActionExecutionResult, AgentAction, AgentActionParser
from nexo.jobs import AgentJob, JobStatus
from nexo.tool_evidence import ToolEvidenceRecord

LOGGER = logging.getLogger(__name__)
CheckpointSink = Callable[[AgentJob], bool]
# Repetir estas acciones no tiene efecto externo; cualquier otra con efecto ambiguo se bloquea.
_REPEATABLE_ACTION_TYPES = frozenset(
    {
        "read_file",
        "read_many_files",
        "list_dir",
        "list_roots",
        "search_repo",
        "search_files",
        "read_related_tests",
        "expand_dependencies",
        "retrieve_context",
        "inspect_inventory",
        "inspect_project",
    }
)


def persist_checkpoint(sink: CheckpointSink | None, job: AgentJob) -> bool:
    """Persiste ``job`` con el sink del runtime. False solo si el owner perdio autoridad."""
    if sink is None:
        return True
    try:
        return bool(sink(job))
    except (TimeoutError, OSError) as exc:
        LOGGER.warning("No se pudo persistir el checkpoint de %s: %s", job.job_id, exc)
        return True


def persist_action_intent(sink: CheckpointSink | None, job: AgentJob, action: AgentAction) -> str:
    """Persiste la intencion ``running`` ANTES del efecto. Falla cerrado.

    Devuelve ``""`` si quedo durable (o no hay sink), ``"lost"`` si el owner perdio autoridad
    y ``"action_intent_not_persisted"`` si no se pudo guardar (guard ocupado o disco): el efecto
    no debe ejecutarse sin intencion durable, porque un resume posterior lo repetiria. Las
    acciones de solo lectura repetibles pueden seguir: repetirlas no tiene efecto externo.
    """
    if sink is None:
        return ""
    try:
        return "" if sink(job) else "lost"
    except (TimeoutError, OSError) as exc:
        LOGGER.warning("No se pudo persistir la intencion de %s en %s: %s", action.action_id, job.job_id, exc)
        if action.risk_class == "READ_ONLY" and action.action_type in _REPEATABLE_ACTION_TYPES:
            return ""
        return "action_intent_not_persisted"


def running_intent(job: AgentJob, actions: tuple[AgentAction, ...], index: int) -> AgentJob:
    updated = list(actions)
    updated[index] = actions[index].with_status("running")
    artifacts = dict(job.artifacts)
    artifacts["actions"] = [item.to_dict() for item in updated]
    return job.with_runtime_payload(artifacts=artifacts).with_event(
        "action_started",
        reason="intencion durable antes del efecto",
        metadata={"action_id": actions[index].action_id, "action_type": actions[index].action_type},
    )


def mark_action_ambiguous(job: AgentJob, actions: tuple[AgentAction, ...], index: int, reason: str) -> AgentJob:
    """Deja la accion ``blocked`` con el motivo: el usuario decide si reintentarla (/resume)."""
    updated = list(actions)
    updated[index] = actions[index].with_status(
        "blocked",
        result={"reason": reason, "effect_ambiguous": True},
    )
    artifacts = dict(job.artifacts)
    artifacts["actions"] = [item.to_dict() for item in updated]
    return job.with_runtime_payload(artifacts=artifacts)


def reconcile_running_action(
    action_executor: Any, job: AgentJob, action: AgentAction
) -> tuple[ActionExecutionResult | None, str]:
    """Resuelve una accion que quedo ``running`` tras un corte.

    Devuelve ``(resultado, "")`` si el ledger prueba que el efecto ocurrio (no se repite),
    ``(None, "")`` si es seguro volver a ejecutarla (solo lectura) o ``(None, motivo)`` si el
    efecto es ambiguo y debe decidirlo el usuario en vez de repetirse o darse por hecho.
    """
    ledger = getattr(action_executor, "tool_evidence_ledger", None)
    finder = getattr(ledger, "find_action_record", None)
    record = cast("ToolEvidenceRecord | None", finder(job.job_id, action.action_id) if callable(finder) else None)
    if record is not None and record.status == "completed":
        payload = {
            "reconciled_from_ledger": True,
            "tool_evidence_id": record.evidence_id,
            "output_excerpt": record.output_excerpt,
        }
        completed = action.with_status("completed", result=payload)
        return ActionExecutionResult(completed, "Accion reconciliada con el ledger; el efecto no se repite."), ""
    if action.risk_class == "READ_ONLY" and action.action_type in _REPEATABLE_ACTION_TYPES:
        return None, ""
    return None, f"action_effect_ambiguous: {action.action_type} {action.action_id}"


def bind_checkpoint_sink(
    executor: object, save: Callable[[AgentJob], bool], lock_lost: threading.Event, abort_event: threading.Event
) -> None:
    if not hasattr(executor, "checkpoint_sink"):
        return

    def sink(job: AgentJob) -> bool:
        saved = save(job)
        if not saved:  # sin autoridad: el executor debe abortar antes de producir mas efectos
            lock_lost.set()
            abort_event.set()
        return saved

    executor.checkpoint_sink = sink  # type: ignore[attr-defined]


def unbind_checkpoint_sink(executor: object) -> None:
    if hasattr(executor, "checkpoint_sink"):
        executor.checkpoint_sink = None  # type: ignore[attr-defined]


def block_job_for_ledger_unavailable(
    job: AgentJob,
    transition: Callable[[AgentJob, str, str], AgentJob],
    reason: str,
) -> AgentJob:
    """Block a job durably when its execution-budget ledger fails security checks."""
    current = (
        job.transition_to(JobStatus.PLANNING.value, reason="ledger no disponible")
        if job.status == JobStatus.QUEUED.value
        else job
    )
    artifacts = dict(current.artifacts) if isinstance(current.artifacts, dict) else {}
    artifacts["budget_ledger_error"] = reason
    return transition(
        current.with_runtime_payload(artifacts=artifacts),
        JobStatus.BLOCKED.value,
        f"budget_ledger_unavailable: {reason}",
    )


def executed_step_count(job: AgentJob) -> int:
    """Number of actions actually executed in the reactive loop (monotonic artifact)."""
    raw = job.artifacts.get("executed_step_count")
    if raw is None:
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def actions_for_job(job: AgentJob) -> tuple[AgentAction, ...]:
    raw_actions = job.artifacts.get("actions")
    if isinstance(raw_actions, str):
        return AgentActionParser().parse(raw_actions)
    if isinstance(raw_actions, list):
        return tuple(AgentAction.from_dict(item) for item in raw_actions if isinstance(item, dict))
    return ()
