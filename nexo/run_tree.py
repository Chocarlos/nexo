from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from nexo.job_memory import JobObservation, SemanticCheckpoint, memory_from_job, modified_paths_from_memory
from nexo.jobs import ACTIVE_JOB_STATUSES, AgentJob, utc_now
from nexo.mission_mode import mission_mode_from_artifacts
from nexo.mission_todo import MissionTodo, progress_for_todos, update_todos_for_job
from nexo.redaction import redact_payload_tree, redact_sensitive_text

if TYPE_CHECKING:
    from nexo.agent_runtime import AgentRuntime

JsonDict = dict[str, Any]

MAX_RUN_TREE_JOBS = 50
MAX_EVENT_NODES = 30
MAX_OBSERVATION_NODES = 12
MAX_CHECKPOINT_NODES = 10


def build_run_tree(runtime: AgentRuntime, *, limit: int = MAX_RUN_TREE_JOBS) -> JsonDict:
    jobs = tuple(sorted(runtime.list_jobs(), key=lambda item: item.updated_at, reverse=True))
    return build_run_tree_from_jobs(jobs, limit=limit)


def build_run_tree_from_jobs(jobs: Iterable[AgentJob], *, limit: int = MAX_RUN_TREE_JOBS) -> JsonDict:
    ordered = tuple(sorted(jobs, key=lambda item: item.updated_at, reverse=True))
    capped_limit = max(0, int(limit))
    visible_jobs = ordered[:capped_limit]
    children = [_mission_node(job) for job in visible_jobs]
    summary = _summary(ordered, returned=len(children), limit=capped_limit)
    return {
        "generated_at": utc_now(),
        "local_only": True,
        "summary": summary,
        "tree": {
            "id": "nexo-runtime",
            "type": "runtime",
            "label": "Nexo runtime",
            "status": summary["runtime_status"],
            "children": children,
        },
        "jobs": children,
    }


def _summary(jobs: tuple[AgentJob, ...], *, returned: int, limit: int) -> JsonDict:
    by_status: dict[str, int] = {}
    for job in jobs:
        by_status[job.status] = by_status.get(job.status, 0) + 1
    active_count = sum(1 for job in jobs if job.status in ACTIVE_JOB_STATUSES)
    runtime_status = "running" if active_count else "idle"
    if any(job.status == "awaiting_approval" for job in jobs):
        runtime_status = "awaiting_approval"
    if any(job.status == "blocked" for job in jobs):
        runtime_status = "blocked"
    return {
        "total_jobs": len(jobs),
        "returned_jobs": returned,
        "limit": limit,
        "truncated": len(jobs) > returned,
        "active_jobs": active_count,
        "by_status": by_status,
        "runtime_status": runtime_status,
    }


def _mission_node(job: AgentJob) -> JsonDict:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    memory = memory_from_job(job)
    todos = update_todos_for_job(job)
    progress = progress_for_todos(todos)
    mode = mission_mode_from_artifacts(artifacts) or str(job.kind).upper()
    return {
        "id": job.job_id,
        "type": "mission",
        "label": job.job_id[:12],
        "status": job.status,
        "mode": redact_sensitive_text(mode, 120),
        "kind": redact_sensitive_text(job.kind, 120),
        "objective": redact_sensitive_text(job.objective, 500),
        "summary": redact_sensitive_text(job.objective, 500),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "progress": progress,
        "files_modified": list(modified_paths_from_memory(memory)),
        "links": {
            "detail": f"/missions/{job.job_id}",
            "timeline": f"/missions/{job.job_id}/timeline",
            "checkpoints": f"/missions/{job.job_id}/checkpoints",
            "validation": f"/missions/{job.job_id}/validation",
        },
        "children": [
            _todo_group(job, todos),
            _checkpoint_group(job, memory.semantic_checkpoints),
            _observation_group(job, memory.observations),
            _event_group(job, job.execution_trace),
        ],
    }


def _todo_group(job: AgentJob, todos: tuple[MissionTodo, ...]) -> JsonDict:
    return {
        "id": f"{job.job_id}:todos",
        "type": "todo_group",
        "label": "MissionTodo",
        "status": _aggregate_status(todo.status for todo in todos),
        "children": [_todo_node(job, todo) for todo in todos],
    }


def _todo_node(job: AgentJob, todo: MissionTodo) -> JsonDict:
    return {
        "id": f"{job.job_id}:todo:{todo.id}",
        "type": "todo",
        "label": redact_sensitive_text(todo.title, 220),
        "status": todo.status,
        "evidence": redact_sensitive_text(todo.evidence or "", 300),
        "risk": redact_sensitive_text(todo.risk or "", 180),
        "related_action_id": todo.related_action_id or "",
        "related_checkpoint_id": todo.related_checkpoint_id or "",
        "children": [],
    }


def _checkpoint_group(job: AgentJob, checkpoints: tuple[SemanticCheckpoint, ...]) -> JsonDict:
    visible = checkpoints[-MAX_CHECKPOINT_NODES:]
    return {
        "id": f"{job.job_id}:checkpoints",
        "type": "checkpoint_group",
        "label": "Semantic checkpoints",
        "status": "available" if visible else "empty",
        "children": [_checkpoint_node(job, checkpoint) for checkpoint in visible],
    }


def _checkpoint_node(job: AgentJob, checkpoint: SemanticCheckpoint) -> JsonDict:
    return {
        "id": f"{job.job_id}:checkpoint:{checkpoint.checkpoint_id}",
        "type": "checkpoint",
        "label": redact_sensitive_text(checkpoint.phase, 160),
        "status": checkpoint.tests_status or "recorded",
        "summary": redact_sensitive_text(checkpoint.summary, 420),
        "evidence": [redact_sensitive_text(item, 300) for item in checkpoint.evidence[:6]],
        "created_at": checkpoint.created_at,
        "metadata": {
            "checkpoint_id": checkpoint.checkpoint_id,
            "state_hash": checkpoint.state_hash,
            "files_touched": [redact_sensitive_text(item, 240) for item in checkpoint.files_touched],
            "next_action_hint": redact_sensitive_text(checkpoint.next_action_hint, 240),
            "action_taken": redact_sensitive_text(checkpoint.action_taken, 240),
            "risks_detected": [redact_sensitive_text(item, 240) for item in checkpoint.risks_detected],
            "blockers": [redact_sensitive_text(item, 240) for item in checkpoint.blockers],
            "criteria_status": redact_payload_tree(checkpoint.criteria_status, max_list_items=20, max_chars=240),
        },
        "children": [],
    }


def _observation_group(job: AgentJob, observations: tuple[JobObservation, ...]) -> JsonDict:
    visible = observations[-MAX_OBSERVATION_NODES:]
    return {
        "id": f"{job.job_id}:observations",
        "type": "observation_group",
        "label": "Action observations",
        "status": "available" if visible else "empty",
        "children": [_observation_node(job, observation) for observation in visible],
    }


def _observation_node(job: AgentJob, observation: JobObservation) -> JsonDict:
    return {
        "id": f"{job.job_id}:observation:{observation.action_id}",
        "type": "observation",
        "label": redact_sensitive_text(observation.action_type, 160),
        "status": observation.status,
        "summary": redact_sensitive_text(observation.summary, 260),
        "evidence": redact_sensitive_text(observation.output_excerpt, 500),
        "created_at": observation.created_at,
        "metadata": {
            "action_id": observation.action_id,
            "paths": [redact_sensitive_text(item, 240) for item in observation.paths],
        },
        "children": [],
    }


def _event_group(job: AgentJob, events: tuple[JsonDict, ...]) -> JsonDict:
    visible = events[-MAX_EVENT_NODES:]
    return {
        "id": f"{job.job_id}:events",
        "type": "event_group",
        "label": "Execution events",
        "status": "available" if visible else "empty",
        "children": [_event_node(job, index, event) for index, event in enumerate(visible, start=1)],
    }


def _event_node(job: AgentJob, index: int, event: JsonDict) -> JsonDict:
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    return {
        "id": f"{job.job_id}:event:{index}",
        "type": "event",
        "label": redact_sensitive_text(event.get("event_type", ""), 160),
        "status": redact_sensitive_text(event.get("status", ""), 120),
        "summary": redact_sensitive_text(event.get("reason", ""), 360),
        "created_at": redact_sensitive_text(event.get("timestamp", ""), 120),
        "metadata": redact_payload_tree(metadata, max_list_items=20, max_chars=300),
        "children": [],
    }


def _aggregate_status(statuses: Iterable[str]) -> str:
    values = tuple(str(item or "") for item in statuses if str(item or ""))
    if not values:
        return "empty"
    for status in ("failed", "blocked", "running", "pending"):
        if status in values:
            return status
    if all(status == "done" for status in values):
        return "done"
    return values[-1]
