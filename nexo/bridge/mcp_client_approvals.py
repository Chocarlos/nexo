"""Identidad y propietario de solicitudes MCP salientes; nunca inicia procesos."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from nexo.approvals_inbox import mcp_approvals, stable_id
from nexo.mcp_runtime import McpRuntimeRegistry


def client_runtime(session: Any) -> McpRuntimeRegistry | None:
    runtime = getattr(getattr(session.engine, "tool_registry", None), "mcp_runtime", None)
    return runtime if isinstance(runtime, McpRuntimeRegistry) else None


def client_approval_id(project_id: str, conversation_id: str, native_id: str) -> str:
    return stable_id("mcp-client", project_id, conversation_id, native_id, "tool")


def client_items(session: Any, project_id: str):
    runtime = client_runtime(session)
    if runtime is None:
        return ()
    items = {item.id: item for item in mcp_approvals(runtime.broker, project_id)}
    result = []
    for pending in runtime.broker.pending_snapshot():
        native = str(pending["approval_id"])
        item = items.get(stable_id("mcp", project_id, "", native, "tool"))
        # Un registro de otra sesion no contiene el payload en memoria: repetir
        # la llamada, nunca ejecutarla usando solo un archivo de aprobacion.
        if item is not None and runtime.has_pending(native):
            result.append(
                replace(
                    item,
                    id=client_approval_id(project_id, session.conversation_id, native),
                    summary=f"Herramienta MCP externa pendiente: {pending['tool']}",
                    session_id=session.conversation_id,
                )
            )
    return tuple(result)


def find_client_pending(session: Any, item):
    if item.session_id != session.conversation_id:
        return None
    runtime = client_runtime(session)
    if runtime is not None:
        for row in runtime.broker.pending_snapshot():
            native = str(row["approval_id"])
            if client_approval_id(item.project_id, session.conversation_id, native) == item.id and runtime.has_pending(
                native
            ):
                pending = runtime.broker.get(native)
                if pending is not None:
                    return runtime, pending
    return None
