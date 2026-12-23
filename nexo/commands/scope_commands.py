from __future__ import annotations

import inspect
import json
from pathlib import Path

from nexo.approval_grants import scrub_reserved_approval_fields
from nexo.commands.base import CommandContext, CommandResult
from nexo.conversation_scope import PermissionMode, is_technical_nexo_path
from nexo.permission_policy import PermissionModePolicy


def handle_permissions_command(raw: str, context: CommandContext) -> CommandResult:
    scope = context.conversation_scope
    if scope is None:
        return CommandResult(
            handled=True,
            user_message="Esta sesion heredada no tiene ConversationScope; abre una conversacion nueva.",
        )
    parts = raw.strip().split()
    if len(parts) == 1:
        return CommandResult(
            handled=True,
            user_message=(f"Permiso actual: {scope.permission_mode.value}. Opciones: ask, accept_edits, automatic."),
        )
    aliases = {
        "ask": PermissionMode.ASK,
        "preguntar": PermissionMode.ASK,
        "accept_edits": PermissionMode.ACCEPT_EDITS,
        "accept-edits": PermissionMode.ACCEPT_EDITS,
        "aceptar_ediciones": PermissionMode.ACCEPT_EDITS,
        "automatic": PermissionMode.AUTOMATIC,
        "automatico": PermissionMode.AUTOMATIC,
        "automático": PermissionMode.AUTOMATIC,
    }
    requested = aliases.get(parts[1].casefold())
    if requested is None:
        return CommandResult(
            handled=True,
            user_message="Modo invalido. Usa: /permissions ask|accept_edits|automatic",
        )
    accepted = "--accept-warning" in parts[2:]
    change = PermissionModePolicy.request_mode_change(
        scope,
        requested,
        warning_accepted=accepted,
    )
    if change.requires_warning_confirmation:
        return CommandResult(
            handled=True,
            user_message=(
                f"ADVERTENCIA: {change.warning}\n\n"
                "Para confirmar en esta conversacion usa: /permissions automatic --accept-warning"
            ),
        )
    return CommandResult(
        handled=True,
        user_message=f"Permiso actualizado a: {requested.value}.",
        memory_note=f"Se actualizo el permiso de la conversacion a {requested.value}.",
        permission_mode=requested.value,
        automatic_warning_accepted=change.scope.automatic_warning_accepted,
    )


def handle_working_directory_command(raw: str, context: CommandContext) -> CommandResult:
    scope = context.conversation_scope
    store = context.conversation_scope_store
    if scope is None or store is None:
        return CommandResult(handled=True, user_message="Esta sesion no admite carpetas de conversacion.")
    command, _, raw_path = raw.strip().partition(" ")
    normalized = command.casefold()
    if normalized == "/working-directories":
        statuses = scope.working_directory_statuses()
        if not statuses:
            return CommandResult(handled=True, user_message="No hay carpetas de trabajo activas.")
        lines = [
            f"- {status.role}: {status.path} ({'disponible' if status.available else 'no disponible'})"
            for status in statuses
        ]
        project = str(scope.primary_working_directory) if scope.has_project else "ninguno"
        return CommandResult(
            handled=True,
            user_message="Carpetas de trabajo:\n" + "\n".join(lines) + f"\nProyecto activo: {project}",
        )
    if not raw_path.strip():
        return CommandResult(handled=True, user_message=f"Falta una ruta. Uso: {command} <carpeta>")
    target = Path(raw_path.strip().strip('"')).expanduser().resolve()
    if not target.is_dir():
        return CommandResult(handled=True, user_message=f"La carpeta no existe: {target}")
    if is_technical_nexo_path(target, data_root=store.data_root):
        return CommandResult(
            handled=True,
            user_message="La carpeta tecnica de datos de Nexo no puede usarse como proyecto o carpeta de trabajo.",
        )
    if normalized == "/open-as-project":
        return CommandResult(handled=True, open_project_path=str(target))
    return CommandResult(
        handled=True,
        user_message=f"Carpeta de trabajo anadida: {target}",
        memory_note=f"Se anadio una carpeta de trabajo: {target.name}.",
        add_working_directory_path=str(target),
    )


def _handler_accepts_confirmation_token(registry, tool_name: str) -> bool:
    getter = getattr(registry, "get", None)
    if not callable(getter):
        return False
    try:
        spec = getter(tool_name)
    except Exception:
        return False
    if "confirmation_token" in getattr(spec, "input_schema", {}):
        return True
    handler = getattr(spec, "handler", None)
    if not callable(handler):
        return False
    try:
        return "confirmation_token" in inspect.signature(handler).parameters
    except (TypeError, ValueError):
        return False


def handle_filesystem_tool_command(raw: str, context: CommandContext) -> CommandResult:
    registry = context.tool_registry
    if registry is None:
        return CommandResult(handled=True, user_message="Registro de herramientas no disponible.")
    command, _, tail = raw.strip().partition(" ")
    normalized = command.casefold()
    name = normalized.removeprefix("/")
    args: dict[str, object] = {}
    if normalized == "/approve-tool":
        approval_id, _, typed_token = tail.strip().partition(" ")
        broker = getattr(registry, "tool_approval_broker", None)
        pending = broker.consume(approval_id, confirmation_token=typed_token) if broker is not None else None
        if pending is None:
            return CommandResult(
                handled=True,
                user_message="Aprobacion de tool inexistente, expirada o con token estricto incorrecto.",
            )
        name = pending.tool_name
        args = dict(pending.args)
        exec_kwargs = dict(args)
        if pending.confirmation_token and _handler_accepts_confirmation_token(registry, name):
            exec_kwargs["confirmation_token"] = pending.confirmation_token
        result = registry.execute(
            name,
            _source="composer",
            approved=True,
            **exec_kwargs,
        )
    elif normalized == "/deny-tool":
        approval_id = tail.strip()
        broker = getattr(registry, "tool_approval_broker", None)
        denied = bool(broker is not None and broker.deny(approval_id))
        return CommandResult(
            handled=True,
            user_message=f"Aprobacion {approval_id}: {'denegada' if denied else 'no encontrada'}.",
        )
    elif normalized == "/roots":
        result = registry.execute("list_roots", _source="composer")
    elif normalized == "/search-files":
        if not tail.strip():
            return CommandResult(handled=True, user_message="Uso: /search-files <consulta>")
        result = registry.execute("search_files", _source="composer", query=tail.strip())
    elif normalized == "/read-file":
        if not tail.strip():
            return CommandResult(handled=True, user_message="Uso: /read-file <ruta>")
        result = registry.execute("read_file", _source="composer", path=tail.strip().strip('"'))
    elif normalized == "/cancel-search":
        service = getattr(registry, "live_file_search_service", None)
        search_id = tail.strip()
        cancelled = bool(service is not None and search_id and service.cancel(search_id))
        return CommandResult(
            handled=True,
            user_message=f"Busqueda {search_id}: {'cancelada' if cancelled else 'no activa'}.",
        )
    else:
        name, _, raw_args = tail.strip().partition(" ")
        if not name:
            return CommandResult(handled=True, user_message="Uso: /tool <nombre> [objeto JSON]")
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError as exc:
            return CommandResult(handled=True, user_message=f"JSON de argumentos invalido: {exc.msg}")
        if not isinstance(args, dict):
            return CommandResult(handled=True, user_message="Los argumentos deben ser un objeto JSON.")
        scrubbed = scrub_reserved_approval_fields(args)
        args = dict(scrubbed) if isinstance(scrubbed, dict) else {}
        for internal_key in ("_source", "_job_id", "_mission_id"):
            args.pop(internal_key, None)
        result = registry.execute(name, _source="composer", **args)
    details = ""
    if result.artifacts:
        details = "\n\n" + json.dumps(result.artifacts, ensure_ascii=False, indent=2, default=str)
    approval = ""
    if result.requires_approval:
        broker = getattr(registry, "tool_approval_broker", None)
        if broker is None:
            approval = "\n\nRequiere aprobacion, pero el broker de tools no esta disponible."
        else:
            artifacts = dict(result.artifacts or {})
            strict = bool(artifacts.get("strict", False) or artifacts.get("confirmation_policy") == "confirm_strict")
            path_hint = str(artifacts.get("path", "") or args.get("path", "") or args.get("destination", "") or "")
            pending = broker.create(
                name,
                args,
                strict=strict,
                path_hint=path_hint,
                confirmation_token=str(artifacts.get("confirmation_token", "") or ""),
            )
            approval = f"\n\nRequiere aprobacion ligada: /approve-tool {pending.approval_id}"
            if pending.strict:
                approval += f" {pending.confirmation_token}"
            approval += f"\nPara rechazar: /deny-tool {pending.approval_id}"
    return CommandResult(
        handled=True,
        user_message=(result.output or result.blocked_reason or result.status) + approval + details,
    )
