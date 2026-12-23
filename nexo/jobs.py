from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from nexo.state_transitions import transition_allowed

JsonDict = dict[str, Any]


class JobStatus(str, Enum):
    QUEUED = "queued"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_USER_DECISION = "awaiting_user_decision"
    RUNNING = "running"
    VALIDATING = "validating"
    REPAIRING = "repairing"
    BLOCKED = "blocked"
    FAILED = "failed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    @classmethod
    def from_value(cls, raw_value: object) -> JobStatus:
        value = str(raw_value or "").strip().lower()
        for status in cls:
            if status.value == value:
                return status
        raise ValueError(f"Estado de job invalido: {raw_value!r}")


ACTIVE_JOB_STATUSES = {
    JobStatus.QUEUED.value,
    JobStatus.PLANNING.value,
    JobStatus.AWAITING_APPROVAL.value,
    JobStatus.AWAITING_USER_DECISION.value,
    JobStatus.RUNNING.value,
    JobStatus.VALIDATING.value,
    JobStatus.REPAIRING.value,
    JobStatus.BLOCKED.value,
}

VALID_JOB_TRANSITIONS = {
    JobStatus.QUEUED.value: {JobStatus.PLANNING.value, JobStatus.CANCELLED.value},
    JobStatus.PLANNING.value: {
        JobStatus.AWAITING_APPROVAL.value,
        JobStatus.AWAITING_USER_DECISION.value,
        JobStatus.RUNNING.value,
        JobStatus.BLOCKED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.AWAITING_APPROVAL.value: {
        JobStatus.RUNNING.value,
        JobStatus.BLOCKED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.AWAITING_USER_DECISION.value: {
        JobStatus.RUNNING.value,
        JobStatus.BLOCKED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.RUNNING.value: {
        JobStatus.AWAITING_APPROVAL.value,
        JobStatus.AWAITING_USER_DECISION.value,
        JobStatus.VALIDATING.value,
        JobStatus.REPAIRING.value,
        JobStatus.BLOCKED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.VALIDATING.value: {
        JobStatus.REPAIRING.value,
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.BLOCKED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.REPAIRING.value: {
        JobStatus.VALIDATING.value,
        JobStatus.BLOCKED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.BLOCKED.value: {
        JobStatus.RUNNING.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    },
    JobStatus.FAILED.value: set(),
    JobStatus.COMPLETED.value: set(),
    JobStatus.CANCELLED.value: set(),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_job_id(prefix: str = "job") -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def attached_context_block(job: AgentJob, *, max_chars: int) -> str:
    """Bloque de contexto adjunto a la mision para inyectar en el prompt del job.

    Lee `artifacts["context_preview"]` (render redactado del ContextBundle, puesto
    al crear el job desde el composer; GAP-NEXO-003). Vacio si no hay contexto, asi
    el prompt no cambia para jobs sin adjuntos. El preview YA viene redactado; aqui
    solo se clipea para no descuadrar el presupuesto de tokens del job.
    """
    preview = str(job.artifacts.get("context_preview", "") or "").strip()
    if not preview:
        return ""
    if max_chars > 0 and len(preview) > max_chars:
        preview = preview[:max_chars] + "\n[contexto truncado]"
    return f"Contexto adjunto de la mision (seleccionado por el usuario):\n{preview}\n\n"


def can_transition(from_status: str, to_status: str) -> bool:
    source = JobStatus.from_value(from_status).value
    target = JobStatus.from_value(to_status).value
    # Algoritmo único (ver nexo.state_transitions); jobs no permite self→self.
    return transition_allowed(
        source,
        target,
        transitions=VALID_JOB_TRANSITIONS,
        active_statuses=ACTIVE_JOB_STATUSES,
        cancel_status=JobStatus.CANCELLED.value,
    )


@dataclass(frozen=True)
class AgentJob:
    job_id: str
    kind: str
    objective: str
    input_query: str
    status: str = JobStatus.QUEUED.value
    priority: int = 0
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    retry_count: int = 0
    max_retries: int = 2
    requires_approval: bool = False
    autonomous: bool = False
    approved_at: str | None = None
    blocked_reason: str = ""
    artifacts: JsonDict = field(default_factory=dict)
    affected_paths: tuple[str, ...] = ()
    plan: JsonDict | None = None
    pending_patch: JsonDict | None = None
    task_state: JsonDict | None = None
    execution_trace: tuple[JsonDict, ...] = ()
    final_result: str = ""
    last_completed_action_index: int = -1
    revision: int = 0

    def __post_init__(self) -> None:
        JobStatus.from_value(self.status)
        if not str(self.job_id).strip():
            raise ValueError("AgentJob requiere job_id.")
        if not str(self.kind).strip():
            raise ValueError("AgentJob requiere kind.")
        if not str(self.objective).strip():
            raise ValueError("AgentJob requiere objective.")
        if not str(self.input_query).strip():
            raise ValueError("AgentJob requiere input_query.")

    @classmethod
    def create(
        cls,
        *,
        kind: str,
        objective: str,
        input_query: str,
        priority: int = 0,
        requires_approval: bool = False,
        autonomous: bool = False,
        affected_paths: tuple[str, ...] = (),
        max_retries: int = 2,
        artifacts: JsonDict | None = None,
    ) -> AgentJob:
        return cls(
            job_id=new_job_id(),
            kind=kind,
            objective=objective,
            input_query=input_query,
            priority=int(priority),
            requires_approval=requires_approval,
            autonomous=autonomous,
            affected_paths=tuple(affected_paths),
            max_retries=max_retries,
            artifacts=dict(artifacts or {}),
        )

    def transition_to(
        self,
        new_status: str,
        *,
        reason: str = "",
        metadata: JsonDict | None = None,
    ) -> AgentJob:
        target = JobStatus.from_value(new_status).value
        if not can_transition(self.status, target):
            raise ValueError(f"Transicion de job invalida: {self.status} -> {target}")
        event = self.event("transition", reason=reason, metadata={"to": target, **(metadata or {})})
        approved_at = self.approved_at
        if target == JobStatus.RUNNING.value and self.status == JobStatus.AWAITING_APPROVAL.value:
            approved_at = approved_at or utc_now()
        return replace(
            self,
            status=target,
            approved_at=approved_at,
            updated_at=utc_now(),
            blocked_reason=reason if target in {JobStatus.BLOCKED.value, JobStatus.FAILED.value} else "",
            execution_trace=(*self.execution_trace, event),
        )

    def with_event(
        self,
        event_type: str,
        *,
        reason: str = "",
        metadata: JsonDict | None = None,
    ) -> AgentJob:
        return replace(
            self,
            updated_at=utc_now(),
            execution_trace=(*self.execution_trace, self.event(event_type, reason=reason, metadata=metadata or {})),
        )

    def with_runtime_payload(
        self,
        *,
        plan: JsonDict | None = None,
        pending_patch: JsonDict | None = None,
        task_state: JsonDict | None = None,
        artifacts: JsonDict | None = None,
        affected_paths: tuple[str, ...] | None = None,
        final_result: str | None = None,
        last_completed_action_index: int | None = None,
    ) -> AgentJob:
        merged_artifacts = dict(self.artifacts)
        if artifacts:
            merged_artifacts.update(artifacts)
        return replace(
            self,
            updated_at=utc_now(),
            plan=plan if plan is not None else self.plan,
            pending_patch=pending_patch if pending_patch is not None else self.pending_patch,
            task_state=task_state if task_state is not None else self.task_state,
            artifacts=merged_artifacts,
            affected_paths=tuple(affected_paths) if affected_paths is not None else self.affected_paths,
            final_result=final_result if final_result is not None else self.final_result,
            last_completed_action_index=(
                int(last_completed_action_index)
                if last_completed_action_index is not None
                else self.last_completed_action_index
            ),
        )

    def event(
        self,
        event_type: str,
        *,
        reason: str = "",
        metadata: JsonDict | None = None,
    ) -> JsonDict:
        return {
            "timestamp": utc_now(),
            "event_type": event_type,
            "status": self.status,
            "reason": reason,
            "metadata": metadata or {},
        }

    def to_dict(self) -> JsonDict:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "objective": self.objective,
            "input_query": self.input_query,
            "status": self.status,
            "priority": self.priority,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "requires_approval": self.requires_approval,
            "autonomous": self.autonomous,
            "approved_at": self.approved_at,
            "blocked_reason": self.blocked_reason,
            "artifacts": self.artifacts,
            "affected_paths": list(self.affected_paths),
            "plan": self.plan,
            "pending_patch": self.pending_patch,
            "task_state": self.task_state,
            "execution_trace": list(self.execution_trace),
            "final_result": self.final_result,
            "last_completed_action_index": self.last_completed_action_index,
            "revision": self.revision,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> AgentJob:
        required = ("job_id", "kind", "objective", "input_query")
        missing = [key for key in required if not str(payload.get(key, "")).strip()]
        if missing:
            raise ValueError("AgentJob incompleto: faltan " + ", ".join(missing))
        artifacts = _dict_from_payload(payload.get("artifacts"))
        plan = _dict_from_payload(payload.get("plan")) if isinstance(payload.get("plan"), dict) else None
        pending_patch = (
            _dict_from_payload(payload.get("pending_patch")) if isinstance(payload.get("pending_patch"), dict) else None
        )
        task_state = (
            _dict_from_payload(payload.get("task_state")) if isinstance(payload.get("task_state"), dict) else None
        )
        execution_trace = tuple(
            _dict_from_payload(item) for item in payload.get("execution_trace", []) or [] if isinstance(item, dict)
        )
        return cls(
            job_id=str(payload["job_id"]),
            kind=str(payload["kind"]),
            objective=str(payload["objective"]),
            input_query=str(payload["input_query"]),
            status=JobStatus.from_value(payload.get("status", JobStatus.QUEUED.value)).value,
            priority=int(payload.get("priority", 0) or 0),
            created_at=str(payload.get("created_at", "")) or utc_now(),
            updated_at=str(payload.get("updated_at", "")) or utc_now(),
            retry_count=int(payload.get("retry_count", 0) or 0),
            max_retries=_int_from_payload(payload.get("max_retries", 2), default=2),
            requires_approval=bool(payload.get("requires_approval", False)),
            autonomous=bool(payload.get("autonomous", False)),
            approved_at=str(payload["approved_at"]) if payload.get("approved_at") else None,
            blocked_reason=str(payload.get("blocked_reason", "")),
            artifacts=artifacts,
            affected_paths=tuple(str(item) for item in payload.get("affected_paths", []) or []),
            plan=plan,
            pending_patch=pending_patch,
            task_state=task_state,
            execution_trace=execution_trace,
            final_result=str(payload.get("final_result", "")),
            last_completed_action_index=int(payload.get("last_completed_action_index", -1) or -1),
            revision=max(0, _int_from_payload(payload.get("revision"), default=0)),
        )


def _int_from_payload(raw_value: object, *, default: int) -> int:
    if raw_value is None or raw_value == "":
        return default
    if not isinstance(raw_value, (str, int, float)):
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _dict_from_payload(raw_value: object) -> JsonDict:
    if not isinstance(raw_value, dict):
        return {}
    return {str(key): value for key, value in raw_value.items()}
