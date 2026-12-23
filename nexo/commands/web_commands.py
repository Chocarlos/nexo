"""/web: permiso de red de la conversacion (bloque 3e).

``/web off|docs|todo`` fija hasta donde llegan las web tools del agente en ESTA conversacion.
Apagada por defecto. Sin argumentos muestra el estado: nivel, que tools cubre, ``privacy_strict``
y buscador configurado. El cambio lo aplica el engine (``CommandResult.network_access``), igual
que ``/permissions``.
"""

from __future__ import annotations

from nexo.commands.base import CommandContext, CommandResult
from nexo.conversation_scope import parse_network_access
from nexo.tool_web_specs import web_egress_notice

_LEVEL_TEXT = {
    "off": "Ninguna web tool: el agente no usa la red.",
    "docs": "docs_fetch (documentacion oficial) y package_metadata_lookup (PyPI y npm).",
    "todo": "Ademas web_fetch (paginas arbitrarias) y web_search (si hay buscador configurado).",
}


def handle_web_command(raw: str, context: CommandContext) -> CommandResult:
    scope = context.conversation_scope
    if scope is None:
        return CommandResult(
            handled=True,
            user_message="Esta sesion heredada no tiene ConversationScope; abre una conversacion nueva.",
        )
    parts = raw.split()
    service = getattr(context.tool_registry, "web_tools", None)
    state = service.describe() if service is not None else {}
    if len(parts) == 1:
        return CommandResult(handled=True, user_message=_status(scope.network_access, state))
    level = parse_network_access(parts[1], default="") if len(parts) == 2 else ""
    if not level:
        return CommandResult(handled=True, user_message="Uso: /web off|docs|todo")
    message = f"Red de la conversacion: {level}. {_LEVEL_TEXT[level]}"
    if level != "off" and state.get("privacy_strict"):
        message += " Aviso: privacy_strict esta activo y bloquea la red de forma incondicional."
    elif notice := web_egress_notice(level):
        message += f" {notice}"
        if level == "todo" and str(state.get("search", "")).startswith(("no hay", "searxng:", "brave:")):
            message += f" Buscador: {state['search']}."
    return CommandResult(
        handled=True,
        user_message=message,
        memory_note=f"Se actualizo el permiso de red de la conversacion a {level}.",
        network_access=level,
    )


def _status(level: str, state: dict[str, object]) -> str:
    lines = [
        f"Red de la conversacion: {level}. Opciones: /web off | /web docs | /web todo.",
        f"- off: {_LEVEL_TEXT['off']}",
        f"- docs: {_LEVEL_TEXT['docs']}",
        f"- todo: {_LEVEL_TEXT['todo']}",
    ]
    if state:
        lines.append(f"privacy_strict: {'si (bloquea la red)' if state.get('privacy_strict') else 'no'}.")
        lines.append(f"Buscador: {state.get('search', 'desconocido')}.")
    return "\n".join(lines)
