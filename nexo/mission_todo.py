from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from nexo.action_contracts import FILE_MUTATION_ACTIONS
from nexo.job_memory import memory_from_job
from nexo.jobs import AgentJob, JobStatus
from nexo.mission_mode import MissionMode, mission_mode_from_artifacts

MissionTodoStatus = Literal["pending", "running", "done", "blocked", "failed", "skipped"]
TODO_STATUSES = {"pending", "running", "done", "blocked", "failed", "skipped"}


@dataclass(frozen=True)
class MissionTodo:
    id: str
    title: str
    status: MissionTodoStatus
    evidence: str | None = None
    risk: str | None = None
    related_action_id: str | None = None
    related_checkpoint_id: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("MissionTodo requiere id.")
        if self.status not in TODO_STATUSES:
            raise ValueError(f"Estado de MissionTodo invalido: {self.status}")

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "evidence": self.evidence,
            "risk": self.risk,
            "related_action_id": self.related_action_id,
            "related_checkpoint_id": self.related_checkpoint_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> MissionTodo:
        status = str(payload.get("status", "pending") or "pending")
        if status not in TODO_STATUSES:
            status = "pending"
        return cls(
            id=str(payload.get("id", "")),
            title=str(payload.get("title", "")),
            status=status,  # type: ignore[arg-type]
            evidence=_optional_str(payload.get("evidence")),
            risk=_optional_str(payload.get("risk")),
            related_action_id=_optional_str(payload.get("related_action_id")),
            related_checkpoint_id=_optional_str(payload.get("related_checkpoint_id")),
        )

    def with_status(
        self,
        status: MissionTodoStatus,
        *,
        evidence: str | None = None,
        risk: str | None = None,
        related_action_id: str | None = None,
        related_checkpoint_id: str | None = None,
    ) -> MissionTodo:
        return replace(
            self,
            status=status,
            evidence=evidence if evidence is not None else self.evidence,
            risk=risk if risk is not None else self.risk,
            related_action_id=related_action_id if related_action_id is not None else self.related_action_id,
            related_checkpoint_id=related_checkpoint_id
            if related_checkpoint_id is not None
            else self.related_checkpoint_id,
        )


def todos_from_artifacts(artifacts: dict[str, object] | None) -> tuple[MissionTodo, ...]:
    if not isinstance(artifacts, dict):
        return ()
    raw = artifacts.get("mission_todos")
    if not isinstance(raw, list):
        return ()
    todos: list[MissionTodo] = []
    for item in raw:
        if isinstance(item, dict):
            try:
                todos.append(MissionTodo.from_dict(item))
            except ValueError:
                continue
    return tuple(todos)


def serialize_todos(todos: tuple[MissionTodo, ...]) -> list[dict[str, object]]:
    return [todo.to_dict() for todo in todos]


def build_default_todos(
    objective: str,
    *,
    mode: str = "",
    expected_actions: tuple[str, ...] = (),
) -> tuple[MissionTodo, ...]:
    del objective
    mode_value = (mode or MissionMode.EXPLORE.value).upper()
    base = [
        MissionTodo("detect_intent", "Detectar tipo de tarea", "pending"),
        MissionTodo("load_instructions", "Cargar instrucciones del proyecto", "pending"),
        MissionTodo("read_context", "Leer archivos relevantes", "pending"),
    ]
    if mode_value in {MissionMode.REVIEW.value, MissionMode.EXPLORE.value, MissionMode.PLAN.value}:
        base.append(MissionTodo("analyze", "Analizar evidencia y riesgos", "pending"))
    if mode_value in {MissionMode.BUILD.value, MissionMode.DEBUG.value, MissionMode.AUTONOMOUS.value} or any(
        action in expected_actions for action in ("propose_patch", "apply_patch")
    ):
        base.extend(
            [
                MissionTodo("prepare_patch", "Preparar patch seguro", "pending"),
                MissionTodo("apply_patch", "Aplicar patch aprobado", "pending"),
            ]
        )
    if (
        mode_value in {MissionMode.DEBUG.value, MissionMode.BUILD.value, MissionMode.AUTONOMOUS.value}
        or "run_tests" in expected_actions
    ):
        base.append(MissionTodo("run_tests", "Ejecutar tests relevantes", "pending"))
    base.extend(
        [
            MissionTodo("validate", "Validar resultado contra criterios", "pending"),
            MissionTodo("report", "Generar reporte auditable", "pending"),
        ]
    )
    return tuple(base)


def ensure_job_todos(
    job: AgentJob,
    *,
    mode: str = "",
    expected_actions: tuple[str, ...] = (),
) -> tuple[MissionTodo, ...]:
    existing = todos_from_artifacts(job.artifacts)
    if existing:
        return existing
    return build_default_todos(
        job.objective, mode=mode or mission_mode_from_artifacts(job.artifacts), expected_actions=expected_actions
    )


def update_todos_for_job(job: AgentJob) -> tuple[MissionTodo, ...]:
    todos = list(ensure_job_todos(job))
    memory = memory_from_job(job)
    actions = _actions_from_artifacts(job.artifacts)
    observations = tuple(memory.observations)
    checkpoints = tuple(memory.semantic_checkpoints)

    _mark(todos, "detect_intent", "done", evidence=f"kind={job.kind}")
    if job.artifacts.get("project_instruction_source"):
        source = str(job.artifacts.get("project_instruction_source"))
        _mark(todos, "load_instructions", "done", evidence=source)

    read_paths: list[str] = []
    for observation in observations:
        if observation.action_type in {"read_file", "search_repo", "retrieve_context", "inspect_inventory"}:
            read_paths.extend(observation.paths)
    if read_paths or job.status not in {JobStatus.QUEUED.value, JobStatus.PLANNING.value}:
        _mark(
            todos, "read_context", "done" if read_paths else "running", evidence=", ".join(read_paths[:4]) or job.status
        )

    if any(
        action.get("action_type") in {"propose_patch", "preview_patch", "classify_patch_risk"} for action in actions
    ):
        action = _last_matching_action(actions, {"propose_patch", "preview_patch", "classify_patch_risk"})
        status = _todo_status_from_action(action)
        _mark(
            todos,
            "prepare_patch",
            status,
            evidence=str(action.get("status", "")),
            related_action_id=str(action.get("action_id", "")),
        )
    if job.pending_patch:
        _mark(todos, "prepare_patch", "done", evidence="pending_patch registrado")

    apply_patch_evidence = _has_apply_patch_evidence(job, actions, observations)
    if any(action.get("action_type") in FILE_MUTATION_ACTIONS for action in actions) or _has_event(
        job, "patch_applied"
    ):
        action = _last_matching_action(actions, set(FILE_MUTATION_ACTIONS))
        status = "done" if _has_event(job, "patch_applied") else _todo_status_from_action(action)
        _mark(
            todos,
            "apply_patch",
            status,
            evidence=str(action.get("status", "") or "patch_applied"),
            related_action_id=str(action.get("action_id", "")),
        )

    if any(obs.action_type == "run_tests" for obs in observations) or any(
        action.get("action_type") == "run_tests" for action in actions
    ):
        action = _last_matching_action(actions, {"run_tests"})
        obs = next((item for item in reversed(observations) if item.action_type == "run_tests"), None)
        status = "done"
        evidence = obs.summary if obs else str(action.get("status", ""))
        if obs and obs.status not in {"PASS", "completed"}:
            status = "failed"
        elif action:
            status = _todo_status_from_action(action)
        _mark(todos, "run_tests", status, evidence=evidence, related_action_id=str(action.get("action_id", "")))

    if checkpoints:
        last_checkpoint = checkpoints[-1]
        if _todo(todos, "analyze") and last_checkpoint.phase in {
            "objective_evaluation",
            "retrieve_context",
            "search_repo",
        }:
            _mark(
                todos,
                "analyze",
                "done",
                evidence=last_checkpoint.summary,
                related_checkpoint_id=last_checkpoint.checkpoint_id,
            )
        if last_checkpoint.phase == "objective_evaluation":
            status = "done" if job.status == JobStatus.COMPLETED.value else "running"
            _mark(
                todos,
                "validate",
                status,
                evidence=last_checkpoint.summary,
                related_checkpoint_id=last_checkpoint.checkpoint_id,
            )

    if isinstance(job.artifacts, dict) and job.artifacts.get("mission_report_path"):
        _mark(todos, "report", "done", evidence=str(job.artifacts.get("mission_report_path")))
    elif job.status in {
        JobStatus.COMPLETED.value,
        JobStatus.BLOCKED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }:
        _mark(todos, "report", "running", evidence="cierre de mision")

    if job.status == JobStatus.AWAITING_APPROVAL.value:
        for index, todo in enumerate(todos):
            if todo.status == "pending":
                todos[index] = todo.with_status("blocked", evidence="requiere aprobacion", risk="approval_required")
                break
    elif job.status == JobStatus.BLOCKED.value:
        _mark_pending_terminal(todos, "blocked", job.blocked_reason or "mision bloqueada")
    elif job.status == JobStatus.FAILED.value:
        _mark_pending_terminal(todos, "failed", job.blocked_reason or "mision fallida")
    elif job.status == JobStatus.CANCELLED.value:
        _mark_pending_terminal(todos, "skipped", "mision cancelada")
    elif job.status == JobStatus.COMPLETED.value:
        for index, todo in enumerate(todos):
            if todo.status in {"pending", "running"}:
                if todo.id == "apply_patch" and not apply_patch_evidence:
                    continue
                todos[index] = todo.with_status("done", evidence=todo.evidence or "mision completada")

    return tuple(todos)


def progress_for_todos(todos: tuple[MissionTodo, ...]) -> dict[str, object]:
    total = len(todos)
    done = sum(todo.status == "done" for todo in todos)
    blocked = sum(todo.status == "blocked" for todo in todos)
    failed = sum(todo.status == "failed" for todo in todos)
    running = next((todo.title for todo in todos if todo.status == "running"), "")
    percent = int(round((done / total) * 100)) if total else 0
    return {
        "total": total,
        "done": done,
        "blocked": blocked,
        "failed": failed,
        "percent": percent,
        "current": running,
    }


def render_todos(todos: tuple[MissionTodo, ...]) -> list[str]:
    marker = {
        "done": "[x]",
        "running": "[>]",
        "blocked": "[!]",
        "failed": "[!]",
        "skipped": "[-]",
        "pending": "[ ]",
    }
    return [f"{marker.get(todo.status, '[ ]')} {todo.title}" for todo in todos]


def _mark(
    todos: list[MissionTodo],
    todo_id: str,
    status: MissionTodoStatus,
    *,
    evidence: str = "",
    risk: str = "",
    related_action_id: str = "",
    related_checkpoint_id: str = "",
) -> None:
    for index, todo in enumerate(todos):
        if todo.id == todo_id:
            todos[index] = todo.with_status(
                status,
                evidence=evidence or None,
                risk=risk or None,
                related_action_id=related_action_id or None,
                related_checkpoint_id=related_checkpoint_id or None,
            )
            return


def _mark_pending_terminal(todos: list[MissionTodo], status: MissionTodoStatus, evidence: str) -> None:
    for index, todo in enumerate(todos):
        if todo.status in {"pending", "running"}:
            todos[index] = todo.with_status(status, evidence=evidence)


def _todo(todos: list[MissionTodo], todo_id: str) -> MissionTodo | None:
    return next((todo for todo in todos if todo.id == todo_id), None)


def _actions_from_artifacts(artifacts: dict[str, object]) -> tuple[dict[str, object], ...]:
    raw = artifacts.get("actions") if isinstance(artifacts, dict) else None
    if not isinstance(raw, list):
        return ()
    return tuple(item for item in raw if isinstance(item, dict))


def _last_matching_action(actions: tuple[dict[str, object], ...], names: set[str]) -> dict[str, object]:
    return next((item for item in reversed(actions) if str(item.get("action_type", "")) in names), {})


def _todo_status_from_action(action: dict[str, object]) -> MissionTodoStatus:
    raw = str(action.get("status", "pending"))
    if raw == "completed":
        return "done"
    if raw == "awaiting_approval":
        return "blocked"
    if raw in {"blocked", "failed", "pending", "running"}:
        return raw  # type: ignore[return-value]
    return "pending"


def _has_event(job: AgentJob, event_type: str) -> bool:
    return any(str(event.get("event_type", "")) == event_type for event in job.execution_trace)


def _has_apply_patch_evidence(
    job: AgentJob,
    actions: tuple[dict[str, object], ...],
    observations: tuple[object, ...],
) -> bool:
    if _has_event(job, "patch_applied"):
        return True
    if any(
        str(action.get("action_type", "")) in FILE_MUTATION_ACTIONS
        and str(action.get("status", "")).lower() in {"completed", "pass"}
        for action in actions
    ):
        return True
    return any(
        getattr(obs, "action_type", "") in FILE_MUTATION_ACTIONS
        and str(getattr(obs, "status", "")).lower() in {"completed", "pass"}
        for obs in observations
    )


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None
