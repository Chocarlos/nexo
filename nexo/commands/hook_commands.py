"""Comando de usuario `/hooks` para gestionar hooks gobernados por SHA-256 (P3 / T4.1).

Es una superficie exclusiva del host/humano: el modelo nunca recibe una tool para
registrar ni aprobar hooks (regla D3). Registrar, modificar o re-aprobar exige
``confirm_strict`` tecleado por el humano en cualquier modo, incluido ``automatic``.
"""

from __future__ import annotations

import shlex

from nexo.commands.base import CommandContext, CommandResult
from nexo.hooks import (
    DEFAULT_HOOK_TIMEOUT_SECONDS,
    HOOK_EVENTS,
    HookGovernanceError,
    HookRegistry,
    HookStatusInfo,
    effective_on_failure,
)
from nexo.redaction import redact_sensitive_text

_STATUS_LABELS = {
    "ok": "OK",
    "digest_mismatch": "digest_mismatch",
    "awaiting_approval": "no aprobado",
    "revoked": "revocado",
    "missing": "archivo ausente",
    "symlink_blocked": "enlace bloqueado",
    "invalid": "invalido",
}


def hooks_help() -> str:
    events = "|".join(HOOK_EVENTS)
    return (
        "Hooks gobernados por SHA-256 (confirm_strict humano en cualquier modo):\n"
        "- /hooks [list|status]                         listar hooks y verificar su estado\n"
        f"- /hooks register <{events}> <script> [--id ID] [--matcher PATRON] [--timeout SEG] [--on-failure block|warn]\n"
        "- /hooks approve <id> <token estricto>         aprobar un hook pendiente\n"
        "- /hooks reapprove <id>                        solicitar re-aprobacion tras cambios\n"
        "- /hooks revoke <id>                           revocar un hook registrado"
    )


def _format_status(info: HookStatusInfo) -> list[str]:
    rec = info.record
    label = _STATUS_LABELS.get(info.live_status, info.live_status)
    sha_ref = (rec.approved_sha256 or rec.pending_sha256 or info.current_sha256)[:12] or "sin-hash"
    last_result = info.last_status or "sin ejecucion"
    if info.last_reason:
        last_result = f"{last_result} ({info.last_reason})"
    policy = effective_on_failure(rec)
    lines = [
        f"- {rec.hook_id} [{label}] origen={info.origin} fase={rec.event} matcher={rec.matcher} "
        f"autorizacion={rec.confirmation_policy} on_failure={policy} "
        f"script={redact_sensitive_text(rec.script_path, 200)} sha256={sha_ref} ultimo_resultado={last_result}"
    ]
    if info.last_output:
        lines.append(f"  Salida: {redact_sensitive_text(info.last_output, 200)}")
    if info.live_status == "awaiting_approval" and rec.confirmation_token:
        lines.append(f"  Token estricto: {rec.confirmation_token}")
        lines.append(f"  Aprueba con: /hooks approve {rec.hook_id} {rec.confirmation_token}")
    elif info.live_status == "digest_mismatch":
        lines.append(f"  Re-aprueba con: /hooks reapprove {rec.hook_id}")
    return lines


def _parse_register_args(tokens: list[str]) -> tuple[str, str, str, str, int, str]:
    if len(tokens) < 4:
        raise ValueError(
            "Uso: /hooks register <evento> <script> [--id ID] [--matcher PATRON] [--timeout SEG] [--on-failure block|warn]"
        )
    event, script_path = tokens[2], tokens[3]
    hook_id, matcher, timeout, on_failure = "", "*", DEFAULT_HOOK_TIMEOUT_SECONDS, ""
    idx = 4
    while idx < len(tokens):
        flag = tokens[idx]
        if idx + 1 >= len(tokens):
            raise ValueError(f"Falta valor para la opcion {flag}.")
        val = tokens[idx + 1]
        if flag == "--id":
            hook_id = val
        elif flag == "--matcher":
            matcher = val
        elif flag == "--timeout":
            try:
                timeout = int(val)
            except ValueError as exc:
                raise ValueError("El timeout debe ser un numero entero en segundos.") from exc
        elif flag == "--on-failure":
            on_failure = val.strip().lower()
        else:
            raise ValueError(f"Opcion desconocida: {flag}")
        idx += 2
    return event, script_path, hook_id, matcher, timeout, on_failure


def handle_hooks_command(user_input: str, context: CommandContext) -> CommandResult:
    project_context = getattr(context, "project_context", None)
    if project_context is None:
        return CommandResult(handled=True, user_message="No hay proyecto activo para gestionar hooks.")
    try:
        tokens = shlex.split(user_input.strip(), posix=True)
    except ValueError as exc:
        return CommandResult(handled=True, user_message=f"Argumentos invalidos para /hooks: {exc}")
    sub = tokens[1].lower() if len(tokens) > 1 else "list"
    if sub in {"help", "ayuda"}:
        return CommandResult(handled=True, user_message=hooks_help())

    registry = HookRegistry(project_context)
    scope = getattr(context, "conversation_scope", None)
    perm_mode = getattr(scope, "permission_mode", None)

    try:
        if sub in {"list", "status", "estado"}:
            statuses = registry.list_statuses()
            if not statuses:
                return CommandResult(handled=True, user_message="No hay hooks registrados en este proyecto.")
            lines = ["Hooks registrados:"]
            for info in statuses:
                lines.extend(_format_status(info))
            return CommandResult(handled=True, user_message="\n".join(lines))

        if sub in {"register", "registrar"}:
            event, script_path, hook_id, matcher, timeout, on_failure = _parse_register_args(tokens)
            res = registry.request_registration(
                event,
                script_path,
                hook_id=hook_id,
                matcher=matcher,
                timeout_seconds=timeout,
                on_failure=on_failure,
                permission_mode=perm_mode,
                origin="human",
            )
            if res.status != "awaiting_approval" or res.record is None:
                return CommandResult(
                    handled=True, user_message=f"No se pudo registrar el hook: {res.message} ({res.reason})"
                )
            msg = (
                f"Hook '{res.record.hook_id}' registrado en estado awaiting_approval (no aprobado).\n"
                f"Politica: {res.confirmation_policy} (obligatoria en cualquier modo, incluido automatic).\n"
                f"SHA-256: {res.record.pending_sha256[:12]}\n"
                f"Token estricto: {res.confirmation_token}\n"
                f"Confirma con: /hooks approve {res.record.hook_id} {res.confirmation_token}"
            )
            return CommandResult(
                handled=True, user_message=msg, memory_note=f"Hook '{res.record.hook_id}' pendiente de aprobacion."
            )

        if sub in {"approve", "aprobar"}:
            if len(tokens) < 4:
                return CommandResult(handled=True, user_message="Uso: /hooks approve <id> <token estricto>")
            hook_id = tokens[2]
            provided_token = " ".join(tokens[3:])
            res = registry.approve_registration(hook_id, confirmation_token=provided_token, origin="human")
            if res.status != "approved":
                return CommandResult(
                    handled=True, user_message=f"No se pudo aprobar '{hook_id}': {res.message} ({res.reason})"
                )
            return CommandResult(handled=True, user_message=res.message, memory_note=res.message)

        if sub in {"reapprove", "reaprobar"}:
            if len(tokens) != 3:
                return CommandResult(handled=True, user_message="Uso: /hooks reapprove <id>")
            res = registry.request_reapproval(tokens[2], permission_mode=perm_mode, origin="human")
            if res.status != "awaiting_approval" or res.record is None:
                return CommandResult(
                    handled=True, user_message=f"No se pudo solicitar re-aprobacion: {res.message} ({res.reason})"
                )
            msg = (
                f"Hook '{res.record.hook_id}' en estado awaiting_approval (no aprobado).\n"
                f"Token estricto: {res.confirmation_token}\n"
                f"Confirma con: /hooks approve {res.record.hook_id} {res.confirmation_token}"
            )
            return CommandResult(
                handled=True,
                user_message=msg,
                memory_note=f"Re-aprobacion solicitada para hook '{res.record.hook_id}'.",
            )

        if sub in {"revoke", "revocar"}:
            if len(tokens) != 3:
                return CommandResult(handled=True, user_message="Uso: /hooks revoke <id>")
            res = registry.revoke(tokens[2], origin="human")
            if res.status != "revoked":
                return CommandResult(handled=True, user_message=f"No se pudo revocar '{tokens[2]}': {res.message}")
            return CommandResult(handled=True, user_message=res.message, memory_note=res.message)
    except (HookGovernanceError, ValueError, OSError) as exc:
        return CommandResult(handled=True, user_message="Error en /hooks: " + redact_sensitive_text(str(exc), 400))

    return CommandResult(handled=True, user_message=hooks_help())
