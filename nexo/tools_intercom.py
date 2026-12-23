"""Herramientas del bus entre conversaciones (P8 / T3.5).

Reglas C1-C4 aplicadas de raiz:
- C1: excluidas de exploradores (`FORBIDDEN_EXPLORER_PREFIXES = ("thread_", ...)`).
- C2: todas pasan por ``PermissionAction`` y ``PermissionModePolicy``; nunca amplifican permisos.
- C3: toda carga/respuesta cruzada se redacta con ``redact_sensitive_text`` y va como datos no confiables.
- C4: registradas en ``AgentToolRegistry`` para pasar por el ejecutor generico de hooks PreToolUse/PostToolUse.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nexo.conversation_bus import (
    INTERCOM_UNTRUSTED_NOTICE,
    ConversationBusError,
    IntercomRuntimeBinding,
    cap_child_permission,
    current_intercom_binding,
)
from nexo.permission_policy import PermissionAction, PermissionModePolicy
from nexo.redaction import redact_sensitive_text
from nexo.tools_runtime_views import ToolResult

if TYPE_CHECKING:
    from nexo.tools import ToolSpec


def _require_binding(registry: Any, action_name: str) -> tuple[IntercomRuntimeBinding | None, ToolResult | None]:
    binding = current_intercom_binding(registry)
    if binding is None:
        return None, ToolResult(
            action_name,
            "blocked",
            "El bus entre conversaciones no esta activo en este contexto.",
            blocked_reason="intercom_not_bound",
        )
    return binding, None


def _evaluate_policy(binding: IntercomRuntimeBinding, action: PermissionAction) -> dict[str, object]:
    decision = PermissionModePolicy(binding.permission_mode).decide(action)
    return {
        "permission_disposition": decision.disposition.value,
        "permission_reason": decision.reason,
        "parent_permission_mode": binding.permission_mode.value,
    }


def _bus_error_result(action_name: str, exc: ConversationBusError) -> ToolResult:
    return ToolResult(
        action_name,
        "blocked",
        redact_sensitive_text(str(exc), 400),
        {"error_code": exc.code},
        blocked_reason=exc.code,
    )


def register_intercom_tools(registry: Any) -> tuple[ToolSpec, ...]:
    """Construye los cinco specs ``thread_*`` conectados al ejecutor generico de hooks."""
    from nexo.tools import ToolSpec

    def thread_spawn(
        title: str = "",
        permission_mode: str = "",
        model_target_id: str = "",
        reasoning_effort: str = "",
        mission_mode: str = "",
        objective: str = "",
        file_refs: list[str] | tuple[str, ...] = (),
        context_item_ids: list[str] | tuple[str, ...] = (),
        job_id: str = "",
        auto_start: bool = True,
        wait: bool = False,
        timeout_seconds: int = 90,
    ) -> ToolResult:
        binding, err = _require_binding(registry, "thread_spawn")
        if err is not None or binding is None:
            return err  # type: ignore[return-value]
        if binding.spawn_fn is None:
            return ToolResult(
                "thread_spawn", "blocked", "Spawner de hilos no disponible.", blocked_reason="spawn_unavailable"
            )
        policy_meta = _evaluate_policy(binding, PermissionAction.mutate("thread_spawn", external=False))
        try:
            capped = cap_child_permission(binding.permission_mode, permission_mode or None)
            payload = binding.spawn_fn(
                title=str(title or ""),
                permission_mode=capped.value,
                model_target_id=model_target_id,
                reasoning_effort=reasoning_effort,
                mission_mode=mission_mode,
                objective=objective,
                file_refs=file_refs,
                context_item_ids=context_item_ids,
                job_id=job_id,
                auto_start=auto_start,
                wait=wait,
                timeout_seconds=timeout_seconds,
            )
        except ConversationBusError as exc:
            return _bus_error_result("thread_spawn", exc)
        conv = payload.get("conversation", {}) if isinstance(payload, dict) else {}
        link = payload.get("link", {}) if isinstance(payload, dict) else {}
        cid = str(link.get("thread_id") or conv.get("conversation_id") or "")
        dispatch = payload.get("dispatch", {})
        state = str(dispatch.get("status", "created"))
        return ToolResult(
            "thread_spawn",
            "ok",
            f"Hilo secundario creado: {cid} (permiso={link.get('permission_mode', capped.value)}, estado={state})",
            {**policy_meta, "conversation": conv, "link": link, "thread_id": cid, "dispatch": dispatch},
        )

    def thread_send(
        target_thread_id: str = "",
        objective: str = "",
        data: str = "",
        files_of_interest: list[str] | tuple[str, ...] = (),
        idempotency_key: str = "",
        wait: bool | None = None,
        trigger_turn: bool = True,
        mission_mode: str = "",
        target_conversation_id: str = "",
        message: str = "",
        kind: str = "task_assignment",
        subject: str = "",
        context_item_ids: list[str] | tuple[str, ...] = (),
        file_refs: list[str] | tuple[str, ...] = (),
        job_id: str = "",
        staged_patch: dict[str, object] | None = None,
        model_target_id: str = "",
        reasoning_effort: str = "",
    ) -> ToolResult:
        binding, err = _require_binding(registry, "thread_send")
        if err is not None or binding is None:
            return err  # type: ignore[return-value]
        if binding.send_fn is None:
            return ToolResult(
                "thread_send", "blocked", "Despacho intercom no disponible.", blocked_reason="send_unavailable"
            )
        policy_meta = _evaluate_policy(binding, PermissionAction.execute("thread_send"))
        target = (target_conversation_id or target_thread_id).strip()
        text = message or objective
        if not target or not text.strip():
            return ToolResult(
                "thread_send", "blocked", "Se requiere un hilo y un mensaje.", blocked_reason="invalid_handoff"
            )
        files = file_refs or files_of_interest
        try:
            result = binding.send_fn(
                target_thread_id=target,
                objective=redact_sensitive_text(text, 2000),
                data=redact_sensitive_text(data, 4000),
                files_of_interest=files,
                idempotency_key=str(idempotency_key or "").strip(),
                wait=(not bool(target_conversation_id)) if wait is None else wait,
                trigger_turn=trigger_turn,
                mission_mode=mission_mode,
                kind=kind,
                subject=subject,
                context_item_ids=context_item_ids,
                job_id=job_id,
                staged_patch=staged_patch,
                model_target_id=model_target_id,
                reasoning_effort=reasoning_effort,
            )
        except ConversationBusError as exc:
            return _bus_error_result("thread_send", exc)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                "thread_send",
                "failed",
                f"Fallo el envio al hilo destino: {redact_sensitive_text(str(exc), 300)}",
                {"target_thread_id": target},
                blocked_reason="intercom_dispatch_failed",
            )
        safe_reply = redact_sensitive_text(str(result.get("reply", "")), 4000)
        state = str(result.get("status", "ok"))
        status = {
            "error": "failed",
            "cancelled": "blocked",
            "failed": "failed",
            "blocked": "blocked",
            "awaiting_approval": "blocked",
            "timed_out": "failed",
        }.get(state, "ok")
        return ToolResult(
            "thread_send",
            status,
            f"[Encargo desde hilo {target} ({target})]\n{INTERCOM_UNTRUSTED_NOTICE}\nEstado: {state}\n{safe_reply}",
            {**policy_meta, **result, "reply": safe_reply, "untrusted_data": True},
        )

    def thread_read(
        thread_id: str = "",
        include_processed: bool = False,
        conversation_id: str = "",
        only_unread: bool = False,
        limit: int = 10,
        mark_as_read: bool = True,
    ) -> ToolResult:
        binding, err = _require_binding(registry, "thread_read")
        if err is not None or binding is None:
            return err  # type: ignore[return-value]
        if binding.read_fn is None:
            return ToolResult(
                "thread_read", "blocked", "Lectura de bandeja no disponible.", blocked_reason="read_unavailable"
            )
        policy_meta = _evaluate_policy(binding, PermissionAction.read("thread_read"))
        try:
            result = binding.read_fn(
                thread_id=(conversation_id or thread_id).strip(),
                include_processed=include_processed,
                only_unread=only_unread,
                limit=limit,
                mark_delivered=mark_as_read,
            )
        except ConversationBusError as exc:
            return _bus_error_result("thread_read", exc)
        messages = result.get("messages", [])
        lines = [f"Bandeja de {result.get('thread_id', '')} ({len(messages)} mensajes; {INTERCOM_UNTRUSTED_NOTICE}):"]
        for item in messages[:20]:
            payload = item.get("payload", {}) if isinstance(item, dict) else {}
            text = redact_sensitive_text(payload.get("rendered_message") or payload.get("text") or "", 400)
            lines.append(
                f"- [{item.get('kind', '')}] {item.get('message_id', '')} de {item.get('source_thread_id', '')}: {text}"
            )
        return ToolResult("thread_read", "ok", "\n".join(lines), {**policy_meta, **result})

    def thread_list(include_archived: bool = False, status_filter: str = "") -> ToolResult:
        binding, err = _require_binding(registry, "thread_list")
        if err is not None or binding is None:
            return err  # type: ignore[return-value]
        if binding.list_fn is None:
            return ToolResult(
                "thread_list", "blocked", "Listado de hilos no disponible.", blocked_reason="list_unavailable"
            )
        policy_meta = _evaluate_policy(binding, PermissionAction.read("thread_list"))
        try:
            result = binding.list_fn(include_archived=include_archived, status_filter=status_filter)
        except ConversationBusError as exc:
            return _bus_error_result("thread_list", exc)
        threads = result.get("threads", [])
        lines = [f"Hilos del proyecto ({len(threads)}):"]
        for item in threads:
            lines.append(
                f"- {item.get('thread_id', '')} titulo={item.get('title', '')} estado={item.get('status', '')} permisos={item.get('permission_mode', '')}"
            )
        return ToolResult("thread_list", "ok", "\n".join(lines), {**policy_meta, **result})

    def thread_configure(
        thread_id: str = "",
        permission_mode: str = "",
        status: str = "",
        model_target_id: str = "",
        reasoning_effort: str = "",
        conversation_id: str = "",
        title: str = "",
    ) -> ToolResult:
        binding, err = _require_binding(registry, "thread_configure")
        if err is not None or binding is None:
            return err  # type: ignore[return-value]
        if binding.configure_fn is None:
            return ToolResult(
                "thread_configure",
                "blocked",
                "Configuracion de hilos no disponible.",
                blocked_reason="configure_unavailable",
            )
        policy_meta = _evaluate_policy(
            binding, PermissionAction.mutate("thread_configure", external=False, overwrite=True)
        )
        try:
            if permission_mode and permission_mode.strip():
                cap_child_permission(binding.permission_mode, permission_mode)
            result = binding.configure_fn(
                thread_id=(conversation_id or thread_id).strip(),
                permission_mode=str(permission_mode or "").strip() or None,
                status=str(status or "").strip() or None,
                model_target_id=model_target_id,
                reasoning_effort=reasoning_effort,
                title=title,
            )
        except ConversationBusError as exc:
            return _bus_error_result("thread_configure", exc)
        return ToolResult(
            "thread_configure",
            "ok",
            f"Hilo {conversation_id or thread_id} actualizado.",
            {**policy_meta, **result},
        )

    return (
        ToolSpec(
            "thread_spawn",
            "Crea un hilo secundario en el proyecto sin cambiar el foco, con modelo y esfuerzo opcionales.",
            "FILE_WRITE",
            handler=thread_spawn,
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Titulo opcional del hilo."},
                    "permission_mode": {"type": "string", "description": "Modo de permisos (nunca mayor al padre)."},
                    "model_target_id": {"type": "string"},
                    "reasoning_effort": {"type": "string"},
                    "mission_mode": {"type": "string"},
                    "objective": {"type": "string"},
                    "file_refs": {"type": "array", "items": {"type": "string"}},
                    "context_item_ids": {"type": "array", "items": {"type": "string"}},
                    "job_id": {"type": "string"},
                    "auto_start": {"type": "boolean"},
                    "wait": {"type": "boolean"},
                    "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 180},
                },
                "required": ["title", "objective"],
            },
            allowed_in_modes=("ANY",),
            http_exposed=False,
            side_effects=True,
            redaction_policy="strict",
            audit_event_type="tool.thread_spawn",
        ),
        ToolSpec(
            "thread_send",
            "Envia un encargo a otro hilo del proyecto, con espera opcional y respuesta redactada.",
            "FILE_WRITE",
            handler=thread_send,
            input_schema={
                "type": "object",
                "properties": {
                    "target_conversation_id": {"type": "string", "description": "ID del hilo destino."},
                    "message": {"type": "string", "description": "Objetivo del encargo."},
                    "data": {"type": "string", "description": "Contexto de datos (se trata como no confiable)."},
                    "kind": {
                        "enum": [
                            "task_assignment",
                            "context_transfer",
                            "job_handoff",
                            "patch_review",
                            "question",
                            "reply",
                        ]
                    },
                    "subject": {"type": "string"},
                    "context_item_ids": {"type": "array", "items": {"type": "string"}},
                    "file_refs": {"type": "array", "items": {"type": "string"}},
                    "job_id": {"type": "string"},
                    "staged_patch": {"type": "object"},
                    "model_target_id": {"type": "string"},
                    "reasoning_effort": {"type": "string"},
                    "idempotency_key": {"type": "string"},
                    "trigger_turn": {"type": "boolean"},
                    "wait": {"type": "boolean"},
                    "mission_mode": {"type": "string"},
                },
                "required": ["target_conversation_id", "message"],
            },
            allowed_in_modes=("ANY",),
            http_exposed=False,
            side_effects=True,
            redaction_policy="strict",
            audit_event_type="tool.thread_send",
        ),
        ToolSpec(
            "thread_read",
            "Lee la bandeja de mensajes intercom de este hilo o de un hilo hijo del proyecto.",
            "READ_ONLY",
            handler=thread_read,
            input_schema={
                "type": "object",
                "properties": {
                    "conversation_id": {"type": "string"},
                    "include_processed": {"type": "boolean"},
                    "only_unread": {"type": "boolean"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 25},
                    "mark_as_read": {"type": "boolean"},
                },
            },
            allowed_in_modes=("ANY",),
            http_exposed=False,
            redaction_policy="strict",
            audit_event_type="tool.thread_read",
        ),
        ToolSpec(
            "thread_list",
            "Lista los hilos vinculados dentro del proyecto activo.",
            "READ_ONLY",
            handler=thread_list,
            input_schema={
                "type": "object",
                "properties": {"include_archived": {"type": "boolean"}, "status_filter": {"type": "string"}},
            },
            allowed_in_modes=("ANY",),
            http_exposed=False,
            redaction_policy="strict",
            audit_event_type="tool.thread_list",
        ),
        ToolSpec(
            "thread_configure",
            "Ajusta modelo y esfuerzo, o el estado y permiso de un hilo sin superar la autoridad del padre.",
            "FILE_WRITE",
            handler=thread_configure,
            input_schema={
                "type": "object",
                "properties": {
                    "conversation_id": {"type": "string"},
                    "permission_mode": {"type": "string"},
                    "status": {"type": "string"},
                    "model_target_id": {"type": "string"},
                    "reasoning_effort": {"type": "string"},
                    "title": {"type": "string"},
                },
                "required": ["conversation_id"],
            },
            allowed_in_modes=("ANY",),
            http_exposed=False,
            side_effects=True,
            redaction_policy="strict",
            audit_event_type="tool.thread_configure",
        ),
    )
