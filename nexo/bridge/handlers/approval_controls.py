"""Seleccion explicita de approvals y decisiones host sobre el broker MCP existente."""

from __future__ import annotations

import hashlib
import json
import threading
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import nexo.bridge.events as events
from nexo.approvals_inbox import mcp_approvals, stable_id
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.handlers.approvals import inbox_for_context, project_id_for_session
from nexo.bridge.mcp_client_approvals import find_client_pending
from nexo.bridge.tool_approval import result_payload
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.redaction import redact_sensitive_text

_GRANTS = HttpActionGrantStore(ttl_seconds=300, max_grants=32)
_OWNERS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
_LOCK = threading.RLock()


def _owner(session: Any) -> str:
    with _LOCK:
        if session not in _OWNERS:
            _OWNERS[session] = uuid4().hex
        return _OWNERS[session]


def _mcp(context: RequestContext, item):
    for session in context.sessions():
        if project_id_for_session(session) != item.project_id:
            continue
        client = find_client_pending(session, item)
        if client is not None:
            runtime, pending = client
            return runtime.broker, pending, session, runtime
        profile = getattr(getattr(session.engine, "project_context", None), "profile", None)
        data_dir = getattr(profile, "data_dir", None)
        if data_dir is None:
            continue
        broker = McpApprovalBroker(approvals_dir=Path(data_dir) / "mcp_approvals")
        if any(candidate.id == item.id for candidate in mcp_approvals(broker, item.project_id)):
            for row in broker.pending_snapshot():
                # El id estable no revela el id del archivo; resolverlo solo en host.
                native = str(row["approval_id"])
                if stable_id("mcp", item.project_id, "", native, "tool") == item.id:
                    request = broker.get(native)
                    if request is not None:
                        return broker, request, session, None
    raise ValueError("Aprobacion MCP ya no pendiente")


def _run(context: RequestContext, request: Mapping[str, Any]) -> dict[str, Any] | Callable[[], dict[str, Any]]:
    if set(request) - {"type", "id", "conversation_id", "operation", "approval_id", "grant_id", "confirmation_token"}:
        raise ValueError("Campos de aprobacion invalidos")
    operation, approval_id = request.get("operation"), request.get("approval_id")
    if (
        operation not in {"open", "approve", "reject"}
        or not isinstance(approval_id, str)
        or not 0 < len(approval_id) <= 200
    ):
        raise ValueError("Seleccion de aprobacion invalida")
    item = inbox_for_context(context).get(approval_id)
    if item is None:
        raise ValueError("La aprobacion ya no esta pendiente")
    result: dict[str, Any] = {
        "status": "opened",
        "target_conversation_id": item.session_id or None,
        "approval_id": None,
        "confirmation_token": None,
        "expires_at": None,
        "details": {},
    }
    if item.source != "mcp":
        if operation != "open":
            raise ValueError("Resolver mediante la aprobacion original y su fingerprint")
        session = next((s for s in context.sessions() if s.conversation_id == item.session_id), None)
        if session is None or (item.source == "jobs" and not session.present_job_approval(item.job_id)):
            raise ValueError("La solicitud no esta disponible en su conversacion")
        return result
    broker, pending, target, client = _mcp(context, item)
    anchor = context.scope()
    details = {
        "tool": pending.tool,
        "payload_digest": pending.payload_digest,
        "risk_class": pending.risk_class,
        "confirmation_policy": pending.confirmation_policy,
        "created_at": pending.created_at,
        "ttl_seconds": pending.ttl_seconds,
        "project_id": item.project_id,
    }
    binding = [
        _owner(context.session()),
        _owner(target),
        context.conversation_id,
        str(anchor.primary_working_directory),
        target.conversation_id,
        str(target.engine.project_context.profile.data_dir),
        approval_id,
        "client" if client is not None else "server",
        details,
    ]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    token = pending.confirmation_token
    if operation == "open":
        issued = _GRANTS.issue(action_kind="approval.mcp", action_digest=digest)
        return {
            **result,
            "status": "approval_required",
            "approval_id": issued["grant_id"],
            "confirmation_token": token,
            "expires_at": issued["expires_at"],
            "details": {
                key: value
                if key == "payload_digest"
                else redact_sensitive_text(value, 300)
                if isinstance(value, str)
                else value
                for key, value in details.items()
            },
        }
    typed_token = request.get("confirmation_token")
    if not isinstance(typed_token, str) or typed_token != token or not isinstance(request.get("grant_id"), str):
        raise ValueError("Confirmacion estricta MCP incorrecta")
    accepted, _ = _GRANTS.redeem(grant_id=request["grant_id"], action_kind="approval.mcp", action_digest=digest)
    if not accepted:
        raise ValueError("Grant MCP obsoleto, ajeno o consumido")
    if client is not None:

        def execute_client() -> dict[str, Any]:
            outcome = []

            def decide(engine: Any) -> None:
                # Revalidar el runtime dentro del gate del engine: un cambio de
                # bindings no debe trasladar autoridad a otro servidor/conversacion.
                if getattr(engine.tool_registry, "mcp_runtime", None) is not client:
                    raise ValueError("El runtime MCP cambio")
                if operation == "approve":
                    executed = client.approve_from_host(pending.approval_id, confirmation_token=typed_token)
                    if executed.status != "ok":
                        raise ValueError("La llamada MCP fue bloqueada o fallo")
                    outcome.append(result_payload(executed))
                elif not client.deny_from_host(pending.approval_id):
                    raise ValueError("La aprobacion MCP expiro o cambio")

            if not target.sync_bindings_if_idle(decide):
                raise ValueError("La conversacion esta ocupada")
            if outcome:
                safe = events.tool_result(
                    target.conversation_id, f"mcp-client-{context.request_id}", pending.tool, outcome[0]
                )
                context.emit(safe)
                result["details"] = {
                    "tool": pending.tool,
                    "output": redact_sensitive_text(safe["result"]["output"], 2000),
                }
            return {**result, "status": "approved" if operation == "approve" else "rejected"}

        return execute_client
    # El broker vuelve a comprobar TTL; consumir conserva el digest y el un-solo-uso.
    success = (
        broker.approve(pending.approval_id, confirmation_token=typed_token)
        if operation == "approve"
        else broker.deny(pending.approval_id)
    )
    if not success:
        raise ValueError("La aprobacion MCP expiro o cambio")
    if operation == "approve":
        persisted = McpApprovalBroker(
            approvals_dir=Path(target.engine.project_context.profile.data_dir) / "mcp_approvals"
        ).get(pending.approval_id)
        if persisted is None or not persisted.approved or persisted.payload_digest != pending.payload_digest:
            raise ValueError("No se pudo confirmar el grant MCP persistido")
    return {**result, "status": "approved" if operation == "approve" else "rejected"}


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            with _LOCK:
                prepared = _run(context, request)
            result = prepared() if callable(prepared) else prepared
            context.emit(
                {
                    "type": "approval.action.result",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "result": result,
                }
            )
        except Exception as exc:  # noqa: BLE001 - no exponer snapshots ni rutas del host
            context.emit(
                events.error(
                    f"approval.action: {type(exc).__name__}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return {"approval.action": handle}


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"approval_controls": 1} if registry.get("approval.action") is handle else {}
