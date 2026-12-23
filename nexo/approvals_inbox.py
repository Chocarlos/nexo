"""Proyecciones inmutables de aprobaciones; consultar nunca concede ni purga."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Protocol

from nexo.jobs import AgentJob
from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.redaction import redact_sensitive_text


@dataclass(frozen=True)
class ApprovalItem:
    id: str
    source: str
    kind: str
    summary: str
    risk: str
    created_at: str
    project_id: str
    session_id: str
    job_id: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class ToolApprovalSnapshot:
    approval_id: str
    name: str
    strict: bool
    created_at: float


class JobReader(Protocol):
    def list_jobs(self, *statuses: str) -> tuple[AgentJob, ...]: ...


ApprovalSource = Callable[[], Iterable[ApprovalItem]]


def stable_id(source: str, *identity: str) -> str:
    digest = hashlib.sha256(repr((source, *identity)).encode()).hexdigest()
    return f"{source}:{digest}"


def timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _item(
    source: str,
    native_id: str,
    kind: str,
    summary: str,
    risk: str,
    created_at: str,
    project_id: str,
    session_id: str = "",
    job_id: str = "",
) -> ApprovalItem:
    return ApprovalItem(
        stable_id(source, project_id, session_id, native_id, kind),
        source,
        kind,
        redact_sensitive_text(summary, 500),
        risk,
        created_at,
        project_id,
        session_id,
        job_id,
    )


class ApprovalsInbox:
    def __init__(self, sources: Iterable[ApprovalSource]) -> None:
        self._sources = tuple(sources)

    def list(self) -> tuple[ApprovalItem, ...]:
        # Fallar explicitamente si falla una fuente; nunca devolver una bandeja
        # parcial indistinguible de una vacia. No cachear grants expirables.
        items = {item.id: item for source in self._sources for item in source()}
        return tuple(sorted(items.values(), key=lambda item: (item.created_at, item.id)))

    def get(self, approval_id: str) -> ApprovalItem | None:
        return next((item for item in self.list() if item.id == approval_id), None)


def job_approvals(runtime: JobReader, project_id: str) -> tuple[ApprovalItem, ...]:
    items: list[ApprovalItem] = []
    # API publica: lee snapshots persistidos atomicamente, no los jobs mutables
    # del executor. No mover mutaciones fuera del lock del runtime.
    for job in runtime.list_jobs():
        if job.status in {"completed", "failed", "cancelled"}:
            continue
        if job.status != "awaiting_approval" and not job.pending_patch:
            continue
        kinds = [
            kind
            for key, kind in (
                ("cloud_fallback_approval", "cloud_fallback"),
                ("provider_egress_approval", "provider_egress"),
            )
            if isinstance(job.artifacts.get(key), dict) and job.artifacts[key].get("status") == "pending"
        ]
        if job.pending_patch:
            kinds.append("patch")
        if not kinds and job.status == "awaiting_approval":
            kinds.append("plan" if job.plan else "action")
        for kind in kinds:
            items.append(
                _item("jobs", job.job_id, kind, job.objective, "unknown", job.created_at, project_id, job_id=job.job_id)
            )
    return tuple(items)


def tool_approvals(
    pending: Iterable[ToolApprovalSnapshot], project_id: str, session_id: str
) -> tuple[ApprovalItem, ...]:
    return tuple(
        _item(
            "tools",
            item.approval_id,
            "tool",
            f"Herramienta pendiente: {item.name}",
            "high" if item.strict else "unknown",
            timestamp(item.created_at),
            project_id,
            session_id,
        )
        for item in pending
    )


def mcp_approvals(broker: McpApprovalBroker, project_id: str) -> tuple[ApprovalItem, ...]:
    return tuple(
        _item(
            "mcp",
            str(item["approval_id"]),
            "tool",
            f"Herramienta MCP pendiente: {item['tool']}",
            "high"
            if item.get("confirmation_policy") == "confirm_strict"
            else "medium"
            if item.get("confirmation_policy") == "confirm"
            else "unknown",
            timestamp(float(str(item["created_at"]))),
            project_id,
        )
        for item in broker.pending_snapshot()
    )
