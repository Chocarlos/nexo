from __future__ import annotations

import json
from typing import Any

from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.permission_policy import PermissionModeChange, PermissionModePolicy
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore


def dispatch_conversation_get(handler, parsed) -> bool:
    if parsed.path == "/conversation/cloud-policy":
        _cloud_policy(handler, change=False)
        return True
    if parsed.path != "/conversation":
        return False
    scope = _scope(handler)
    if scope is None:
        handler._json(409, {"error": "ConversationScope no disponible"})
        return True
    handler._json(200, _scope_payload(scope))
    return True


def dispatch_conversation_post(handler, parsed) -> bool:
    path = parsed.path
    try:
        if path == "/conversation/permission":
            _set_permission(handler)
        elif path == "/conversation/cloud-policy":
            _cloud_policy(handler, change=True)
        elif path == "/conversation/working-directories":
            _run_scope_tool(handler, "add_working_directory")
        elif path == "/conversation/project":
            _run_scope_tool(handler, "open_as_project")
        elif path.startswith("/searches/") and path.endswith("/cancel"):
            _cancel_search(handler, path)
        else:
            return False
    except (json.JSONDecodeError, ValueError) as exc:
        handler._json(400, {"error": str(exc)})
    return True


def _cloud_policy(handler, *, change: bool) -> None:
    engine = getattr(handler, "engine", None)
    store = getattr(engine, "conversation_scope_store", None)
    scope = _scope(handler)
    if store is None or scope is None:
        handler._json(409, {"error": "ConversationScope no disponible"})
        return
    scope = store.load(scope.conversation_id)
    try:
        policies = ProjectCloudPolicyStore(store.data_root)
        if change:
            body = handler._read_body()
            if type(body.get("enabled")) is not bool:
                raise ValueError("enabled debe ser booleano")
            if body["enabled"] and body.get("consent_version") != CURRENT_CLOUD_CONSENT_VERSION:
                handler._json(
                    409, {"requires_reconsent": True, "current_consent_version": CURRENT_CLOUD_CONSENT_VERSION}
                )
                return
            policy = policies.set(scope, enabled=body["enabled"], consent_version=CURRENT_CLOUD_CONSENT_VERSION)
        else:
            policy = policies.load(scope)
        handler._json(200, policy.to_dict())
    except (OSError, ValueError) as exc:
        handler._json(400, {"error": str(exc)})


def _set_permission(handler) -> None:
    engine = getattr(handler, "engine", None)
    scope = _scope(handler)
    store = getattr(engine, "conversation_scope_store", None)
    if engine is None or scope is None or store is None:
        handler._json(409, {"error": "ConversationScope no disponible"})
        return
    body = handler._read_body()
    try:
        mode = PermissionMode(str(body.get("mode", "") or "").strip().lower())
    except ValueError as exc:
        raise ValueError("PermissionMode invalido") from exc
    decisions: list[PermissionModeChange] = []

    def transition(current: ConversationScope) -> ConversationScope:
        change = PermissionModePolicy.request_mode_change(
            current,
            mode,
            warning_accepted=body.get("warning_accepted") is True,
        )
        decisions.append(change)
        return current if change.requires_warning_confirmation else change.scope

    updated = store.update(scope.conversation_id, transition)
    change = decisions[-1]
    if change.requires_warning_confirmation:
        handler._json(409, {"requires_warning_confirmation": True, "warning": change.warning})
        return
    engine.conversation_scope = updated
    registry = getattr(engine, "tool_registry", None)
    resolver = getattr(registry, "filesystem_scope_resolver", None)
    if resolver is not None:
        resolver.conversation_scope = updated
    handler._json(200, _scope_payload(updated))


def _run_scope_tool(handler, name: str) -> None:
    from nexo.http_handlers.tool_payloads import run_tool

    body = handler._read_body()
    tool_body = {
        "args": {"path": str(body.get("path", "") or "")},
        "approval_grant_id": str(body.get("approval_grant_id", "") or ""),
    }
    # run_tool realinea el handler y el tick tras open_as_project (A09).
    handler._json(200, run_tool(handler, name, tool_body))


def _cancel_search(handler, path: str) -> None:
    handler._discard_body()
    parts = [item for item in path.split("/") if item]
    search_id = parts[1] if len(parts) == 3 else ""
    registry = _registry(handler)
    service = getattr(registry, "live_file_search_service", None)
    cancelled = bool(service is not None and search_id and service.cancel(search_id))
    handler._json(200, {"search_id": search_id, "cancelled": cancelled})


def _registry(handler) -> Any:
    getter = getattr(handler, "_tool_registry", None)
    return getter() if callable(getter) else getattr(handler, "tool_registry", None)


def _scope(handler):
    return getattr(getattr(handler, "engine", None), "conversation_scope", None)


def _scope_payload(scope) -> dict[str, object]:
    payload = scope.to_dict()
    payload["working_directories"] = [item.to_dict() for item in scope.working_directory_statuses()]
    return payload
