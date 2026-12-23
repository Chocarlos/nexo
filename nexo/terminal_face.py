"""Cara terminal unificada de Nexo (Fase C): conversacion + paneles en vivo.

La TUI usa el bridge in-process y sus pantallas comparten los servicios del
runtime. Requiere Textual (extra opcional ``[tui]``) y una terminal interactiva. Sin ellos no
hay cara de respaldo: la TUI clasica de paneles se retiro el 04-11-2026 y el arranque
explica que instalar o que comando usar (``nexo exec``) en vez de fallar en silencio.

Este modulo contiene la logica agnostica de UI (testeable sin Textual):
- ``textual_available()``: deteccion del backend opcional.
- ``run_terminal_face()``: punto de entrada; lanza Textual o explica el reemplazo.

La app Textual concreta (widgets, layout tipo tmux) vive en ``terminal.app``
(Fase C2) y solo se importa si Textual esta disponible, para no acoplar el arranque
a una dependencia opcional.
"""

from __future__ import annotations

import sys


def textual_available() -> bool:
    """True si el extra opcional ``[tui]`` (Textual) esta instalado."""
    try:
        import textual  # type: ignore[reportMissingImports] # noqa: F401
    except ModuleNotFoundError:
        return False
    return True


def should_auto_launch_terminal_face() -> bool:
    """True solo con Textual instalado y una terminal interactiva (stdin y stdout en un TTY).

    Sin esas dos condiciones no existe cara terminal: la TUI clasica de paneles se retiro
    el 04-11-2026 (decision 2 de Carlos, NEXO-7d6.11).
    """
    return textual_available() and sys.stdout.isatty() and sys.stdin.isatty()


def run_textual_face(*, conversation: str | None = None, new: bool = False) -> int:
    """Carga perezosamente la app Textual para mantener opcional el extra `[tui]`."""
    from nexo.terminal.app import run_textual_face as _run_textual_face

    return _run_textual_face(conversation=conversation, new=new)


NO_TEXTUAL_MESSAGE = (
    "nexo ui necesita el extra [tui] (textual): instala `pip install nexo[tui]`. "
    "Para un turno sin interfaz usa `nexo exec`."
)
NO_TTY_MESSAGE = (
    "nexo ui necesita una terminal interactiva (stdin y stdout en un TTY). Para un turno sin interfaz usa `nexo exec`."
)


def run_terminal_face(*, conversation: str | None = None, new: bool = False) -> int:
    """Punto de entrada de la cara terminal unificada (``nexo ui``).

    Con Textual instalado y una terminal interactiva lanza la app inmersiva (chat +
    paneles en una sola pantalla). El primer frame es inmediato y
    el motor se construye en segundo plano. Sin Textual o sin TTY real NO hay interfaz de
    respaldo (la TUI clasica se retiro el 04-11-2026): imprime a stderr como obtener el
    reemplazo y devuelve 2 sin construir el engine.
    """
    if should_auto_launch_terminal_face():
        if conversation is not None or new:
            return run_textual_face(conversation=conversation, new=new)
        return run_textual_face()
    print(NO_TEXTUAL_MESSAGE if not textual_available() else NO_TTY_MESSAGE, file=sys.stderr)
    return 2
