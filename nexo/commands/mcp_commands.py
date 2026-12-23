"""Cierre host-mediated del flujo approval_required de MCP (NX-04 / GAP-NEXO-008).

El server MCP corre en su propio proceso y su broker respalda las requests en
``<data_dir>/mcp_approvals``. Este comando opera sobre ese mismo respaldo, asi
que el humano puede listar/aprobar/denegar desde el REPL de Nexo sin compartir
proceso con el server. El modelo nunca llega aqui: /mcp es un comando de host.
"""

from __future__ import annotations

import json
from pathlib import Path

from nexo.commands.base import CommandContext, CommandResult


def mcp_help() -> str:
    return (
        "Approvals MCP (host-mediated):\n"
        "- /mcp servers               listar servidores configurados sin iniciarlos\n"
        "- /mcp connect <servidor>     iniciar servidor habilitado (decision del host)\n"
        "- /mcp review-descriptors <servidor> [pagina] revisar los descriptores pendientes\n"
        "- /mcp approve-descriptors <servidor> <huella> confirmar el cambio de descriptores revisado\n"
        "- /mcp revoke-descriptors <servidor>          revocar huellas de descriptores MCP\n"
        "- /mcp disconnect [servidor]  cerrar servidor o todas las conexiones\n"
        "- /mcp call <tool> <JSON>     solicitar una llamada externa\n"
        "- /mcp approvals             listar requests pendientes\n"
        "- /mcp approve <approval_id> [token] aprobar un write MCP (token si es estricto)\n"
        "- /mcp deny <approval_id>    denegar y descartar la request\n"
        "Tras aprobar, el cliente MCP reintenta la tool con ese approval_id."
    )


def _broker_for_context(context: CommandContext):
    from nexo.mcp_approval_broker import McpApprovalBroker

    profile = getattr(getattr(context, "project_context", None), "profile", None)
    data_dir = getattr(profile, "data_dir", None)
    if not data_dir:
        return None
    return McpApprovalBroker(approvals_dir=Path(data_dir) / "mcp_approvals")


def handle_mcp_command(user_input: str, context: CommandContext) -> CommandResult:
    parts = user_input.split(maxsplit=3)
    sub = parts[1].lower() if len(parts) > 1 else ""
    arg = parts[2] if len(parts) > 2 else ""
    token = parts[3] if len(parts) > 3 else ""

    if sub in {"", "help", "ayuda"}:
        return CommandResult(handled=True, user_message=mcp_help())
    runtime = getattr(getattr(context, "tool_registry", None), "mcp_runtime", None)
    if sub in {
        "servers",
        "connect",
        "disconnect",
        "call",
        "review-descriptors",
        "approve-descriptors",
        "revoke-descriptors",
    }:
        return _handle_client_command(user_input, runtime)
    if runtime is not None and sub in {"approve", "aprobar"} and runtime.has_pending(arg):
        return _client_result(runtime.approve_from_host(arg, confirmation_token=token))
    if runtime is not None and sub in {"deny", "denegar", "reject"} and runtime.broker.get(arg) is not None:
        denied = runtime.deny_from_host(arg)
        return CommandResult(handled=True, user_message=f"Approval {arg} {'denegada' if denied else 'no disponible'}.")
    broker = _broker_for_context(context)
    if broker is None:
        return CommandResult(handled=True, user_message="No hay perfil de proyecto activo para approvals MCP.")
    if sub in {"approvals", "pending", "list"}:
        pending = broker.pending()
        if runtime is not None:
            pending.extend(runtime.pending_items())
        if not pending:
            return CommandResult(handled=True, user_message="Sin approvals MCP pendientes.")
        lines = ["Approvals MCP pendientes:"]
        for item in pending:
            status = "aprobada (sin consumir)" if item.get("approved") else "pendiente"
            lines.append(
                f"- {item.get('approval_id')} [{status}] tool={item.get('tool')} "
                f"riesgo={item.get('risk_class')} politica={item.get('confirmation_policy')}"
            )
            if item.get("arguments_preview"):
                lines.append(f"  Argumentos: {item['arguments_preview']}")
            if item.get("confirmation_policy") == "confirm_strict":
                approval_id = str(item["approval_id"])
                request = broker.get(approval_id)
                if request is None and runtime is not None:
                    request = runtime.broker.get(approval_id)
                if request is not None:
                    lines.append(f"  Token estricto: {request.confirmation_token}")
        lines.append("Aprueba con /mcp approve <approval_id> [token].")
        return CommandResult(handled=True, user_message="\n".join(lines))
    if sub in {"approve", "aprobar"}:
        if not arg:
            return CommandResult(handled=True, user_message="Uso: /mcp approve <approval_id> [token]")
        if broker.approve(arg, confirmation_token=token):
            return CommandResult(
                handled=True,
                user_message=(
                    f"Approval {arg} aprobada. El cliente MCP puede reintentar la tool "
                    "con ese approval_id (un solo uso; expira por TTL)."
                ),
                memory_note=f"MCP: approval {arg} aprobada por el host.",
            )
        return CommandResult(
            handled=True,
            user_message=f"No se pudo aprobar {arg}. Comprueba el estado y el token con /mcp approvals.",
        )
    if sub in {"deny", "denegar", "reject"}:
        if not arg:
            return CommandResult(handled=True, user_message="Uso: /mcp deny <approval_id>")
        if broker.deny(arg):
            return CommandResult(handled=True, user_message=f"Approval {arg} denegada y descartada.")
        return CommandResult(handled=True, user_message=f"No habia approval {arg} pendiente.")
    return CommandResult(handled=True, user_message=mcp_help())


def _client_result(result) -> CommandResult:
    approval_id = result.artifacts.get("approval_id")
    if result.requires_approval and approval_id:
        message = f"MCP externo {result.name}: requiere aprobacion del host. /mcp approve {approval_id}"
    else:
        message = f"MCP {result.name}: {result.status}\n{result.output or result.blocked_reason}"
    return CommandResult(handled=True, user_message=message)


def _handle_client_command(user_input: str, runtime) -> CommandResult:
    from nexo.mcp_client import McpClientError
    from nexo.mcp_descriptor_pins import McpDescriptorReviewRequired
    from nexo.mcp_external_registry import McpExternalRegistryError
    from nexo.redaction import redact_sensitive_text

    if runtime is None:
        return CommandResult(handled=True, user_message="El registry del cliente MCP no esta disponible.")
    parts = user_input.split(maxsplit=3)
    sub = parts[1].lower()
    argument = parts[2] if len(parts) > 2 else ""
    try:
        if sub == "servers":
            servers = runtime.configured_servers()
            lines = ["Servidores MCP configurados (no se inician al listar):"]
            lines.extend(
                f"- {name}: {'deshabilitado' if disabled else 'habilitado'}" for name, disabled in servers.items()
            )
            return CommandResult(handled=True, user_message="\n".join(lines))
        if sub == "connect":
            if not argument:
                return CommandResult(handled=True, user_message="Uso: /mcp connect <servidor>")
            expected = parts[3] if len(parts) == 4 else None
            if expected is not None and (len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected)):
                raise ValueError("SHA-256 de configuracion MCP invalido")
            specs = (
                runtime.connect(argument, expected_config_digest=expected) if expected else runtime.connect(argument)
            )
            return CommandResult(
                handled=True,
                user_message=f"MCP conectado: {argument}. Tools externas: "
                + (", ".join(spec.name for spec in specs) or "ninguna"),
            )
        if sub == "review-descriptors":
            page = parts[3] if len(parts) == 4 else "1"
            if not argument or not page.isascii() or not page.isdecimal() or len(page) > 6:
                raise ValueError("Uso: /mcp review-descriptors <servidor> [pagina]")
            return CommandResult(handled=True, user_message=runtime.descriptor_review(argument, int(page)))
        if sub == "approve-descriptors":
            digest = parts[3].replace("-", "") if len(parts) == 4 else ""
            if not argument or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError("Uso: /mcp approve-descriptors <servidor> <huella>")
            specs = runtime.connect(argument, approved_descriptor_digest=digest)
            return CommandResult(
                handled=True,
                user_message=f"Descriptores MCP confirmados para {argument}. Herramientas: {len(specs)}.",
            )
        if sub == "revoke-descriptors":
            if not argument:
                raise ValueError("Uso: /mcp revoke-descriptors <servidor>")
            runtime.revoke_descriptors(argument, origin="human")
            return CommandResult(
                handled=True,
                user_message=f"Descriptores MCP revocados para {argument}; exige nueva aprobacion antes de reconectar.",
            )
        if sub == "disconnect":
            runtime.disconnect(argument) if argument else runtime.close()
            return CommandResult(handled=True, user_message="Conexion MCP cerrada; aprobaciones pendientes revocadas.")
        if len(parts) < 4 or len(parts[3].encode("utf-8")) > 256 * 1024:
            return CommandResult(handled=True, user_message="Uso: /mcp call <tool> <objeto JSON de argumentos>")
        arguments = json.loads(parts[3])
        if not isinstance(arguments, dict):
            raise ValueError("los argumentos deben ser un objeto JSON")
        return _client_result(runtime.call_from_host(argument, arguments))
    except McpDescriptorReviewRequired as exc:
        return CommandResult(
            handled=True,
            user_message=redact_sensitive_text(str(exc), 350)
            + f" Revisa con /mcp review-descriptors {exc.name} y confirma con /mcp approve-descriptors {exc.name} {exc.digest}",
        )
    except (McpClientError, McpExternalRegistryError, OSError, ValueError, TypeError, RecursionError) as exc:
        return CommandResult(
            handled=True, user_message="No se pudo completar MCP: " + redact_sensitive_text(str(exc), 500)
        )
