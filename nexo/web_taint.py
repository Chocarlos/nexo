"""Guarda de contaminacion web (bloque 3f).

El escudo de ``web_content`` reduce el riesgo de que un modelo obedezca instrucciones
escondidas en una pagina, pero no lo elimina. Esta guarda pone la barrera donde SI
se puede garantizar: en el bucle de tools. Una vez que en un turno entro contenido web
(una web tool respondio ``ok``), las tools de ``TAINT_GATED_TOOLS`` no se ejecutan en
ese mismo turno aunque el modo de permisos las autorizara (``accept_edits`` o
``automatic``): el bucle termina con ``web_taint_blocked`` y un mensaje que dice que se
pidio y como seguir. La peticion nueva del usuario abre un bucle limpio.

Lo que NO cubre, a proposito: las ediciones de archivos siguen su modo de permisos (son
reversibles con snapshot) y las pruebas tambien; correr pruebas tras editar con contenido
web en el turno ejecuta codigo del repo. Es el limite documentado de v1.

``NEXO_WEB_TAINT_GUARD=0|false|no|off`` la apaga.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from nexo.redaction import redact_sensitive_text

ENV_SWITCH = "NEXO_WEB_TAINT_GUARD"
WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch", "docs_fetch", "package_metadata_lookup"})
# Comandos, borrados, movimientos y ampliaciones de alcance: tras contenido web no corren solos.
TAINT_GATED_TOOLS = frozenset(
    {"run_command", "delete_path", "move_path", "rename_path", "add_working_directory", "open_as_project"}
)
_SUMMARY_KEYS = ("command", "path", "source", "destination", "new_name")


def guard_enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in {"0", "false", "no", "off"}


def tainted_by_steps(steps: Iterable[object]) -> bool:
    """True si algun paso ya ejecutado fue una web tool con exito (para reanudar un checkpoint)."""
    return any(
        getattr(step, "tool_name", "") in WEB_TOOL_NAMES and getattr(step, "status", "") == "ok" for step in steps
    )


def block_message(tool_name: str, arguments: Mapping[str, object]) -> str:
    """Mensaje para el usuario: que se intento ejecutar (redactado) y como continuar."""
    details = ", ".join(
        f"{key}={redact_sensitive_text(str(arguments[key]), 160)}" for key in _SUMMARY_KEYS if arguments.get(key)
    )
    attempted = f"`{tool_name}`" + (f" ({details})" if details else "")
    return (
        f"Bloqueado por contaminacion web: este turno ya leyo contenido externo y ahora se pidio ejecutar {attempted}. "
        "Por seguridad, comandos, borrados y movimientos no se ejecutan en el mismo turno que contenido web. "
        f"Si quieres ejecutarlo, pidemelo en un mensaje nuevo; {ENV_SWITCH}=0 desactiva esta guarda."
    )
