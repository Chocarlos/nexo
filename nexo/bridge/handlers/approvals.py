"""Bandeja de solo lectura sobre proyectos abiertos; despacho fuera del reader."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.approvals_inbox import ApprovalsInbox, ApprovalSource, job_approvals, mcp_approvals, stable_id, tool_approvals
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.mcp_client_approvals import client_items
from nexo.bridge.payload_safety import _approval_payload_from_job
from nexo.mcp_approval_broker import McpApprovalBroker


def _job_items(runtime: Any, project_id: str, session: Any):
    result = []
    jobs = {job.job_id: job for job in runtime.list_jobs()}
    for item in job_approvals(runtime, project_id):
        job = jobs.get(item.job_id)
        if job is None:
            continue
        owner = job.artifacts.get("conversation_id")
        if owner and owner != session.conversation_id:
            continue
        payload = _approval_payload_from_job(job, engine=session.engine)
        result.append(
            replace(item, session_id=session.conversation_id, risk=(payload or {}).get("risk_level", "unknown"))
        )
    return tuple(result)


def project_id_for_session(session: Any) -> str:
    engine = session.engine
    scope = engine.conversation_scope
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    return str(
        getattr(profile, "project_id", None)
        or scope.project_id
        or stable_id("project", str((scope.primary_working_directory or scope.scratch_directory).resolve()))
    )


def inbox_for_context(context: RequestContext) -> ApprovalsInbox:
    context.session()  # apertura diferida, ya en worker
    sources: list[ApprovalSource] = []
    for session in context.sessions():
        engine = session.engine
        project_id = project_id_for_session(session)
        sources.append(lambda session=session, project_id=project_id: client_items(session, project_id))
        runtime = getattr(engine, "agent_runtime", None)
        if runtime is not None:
            sources.append(
                lambda runtime=runtime, project_id=project_id, session=session: _job_items(runtime, project_id, session)
            )
        sources.append(
            lambda session=session, project_id=project_id: tool_approvals(
                session.pending_tool_approvals(), project_id, session.conversation_id
            )
        )
        profile = getattr(getattr(engine, "project_context", None), "profile", None)
        data_dir = getattr(profile, "data_dir", None)
        if data_dir is not None:
            broker = McpApprovalBroker(approvals_dir=Path(data_dir) / "mcp_approvals")
            sources.append(lambda broker=broker, project_id=project_id: mcp_approvals(broker, project_id))
    return ApprovalsInbox(sources)


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    approval_id = request.get("approval_id")

    def read() -> None:
        try:
            if context.request_type == protocol.REQ_APPROVAL_GET and (
                not isinstance(approval_id, str) or not approval_id or len(approval_id) > 200
            ):
                raise ValueError("approval_id es obligatorio y debe ser texto valido")
            inbox = inbox_for_context(context)
            result: dict[str, Any] = {"id": context.request_id, "conversation_id": context.conversation_id}
            if context.request_type == protocol.REQ_APPROVAL_LIST:
                result.update(type=protocol.EVT_APPROVAL_LIST, items=[item.to_dict() for item in inbox.list()])
            else:
                item = inbox.get(str(approval_id))
                result.update(type=protocol.EVT_APPROVAL_GET, item=item.to_dict() if item else None)
            context.emit(result)
        except Exception as exc:  # noqa: BLE001 - error correlacionado, nunca bandeja parcial
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(read)


def handlers() -> dict[str, RequestHandler]:
    return {protocol.REQ_APPROVAL_LIST: handle, protocol.REQ_APPROVAL_GET: handle}


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"approvals": 1} if all(registry.get(name) is handle for name in handlers()) else {}
