"""Widgets del chat: bienvenida, mensajes, pildora de fase y bloques de codigo."""

# pyright: reportMissingImports=false

from __future__ import annotations

import logging
from typing import Any

from rich.syntax import Syntax
from textual.widgets import (
    Static,
)

from nexo.terminal_theme import terminal_literal

LOGGER = logging.getLogger(__name__)


class WelcomeCard(Static):
    """Bienvenida del chat: branding, atajos y estado de carga del motor.

    Comunica "listo" cuando el motor termina de construirse (arranque
    progresivo) y evita el chat completamente vacio al abrir.
    """

    def __init__(self) -> None:
        super().__init__("", markup=False, id="welcome-card")
        self._estado = ""

    def set_estado(self, estado: str) -> None:
        self._estado = str(estado or "")
        self.update(self._compose_text())

    def _compose_text(self) -> str:
        lines = [
            "NEXO · agente de ingenieria local-first",
            "",
            "F1 ayuda · F2 modelo · Ctrl+E effort · F4 logs · F5 doctor · Ctrl+K paleta",
            "Escribe tu objetivo o un comando /...",
        ]
        if self._estado:
            lines.extend(["", f"· {self._estado}"])
        return "\n".join(lines)

    def on_mount(self) -> None:
        self.update(self._compose_text())


class ChatMessage(Static):
    """Un mensaje de chat (asistente o usuario).

    markup=False SIEMPRE: el contenido viene del modelo o del usuario y unos
    corchetes legitimos ([OK] de /doctor, arr[i], "[error]") no deben romper el
    render con un MarkupError ni desaparecer como tags.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["markup"] = False
        if args and isinstance(args[0], str):
            args = (terminal_literal(args[0]), *args[1:])
        super().__init__(*args, **kwargs)


class PhasePill(Static):
    """Pildora de fase intercalada en el chat (markup=False: texto del runtime)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["markup"] = False
        if args and isinstance(args[0], str):
            args = (terminal_literal(args[0]), *args[1:])
        super().__init__(*args, **kwargs)


class CodeBlock(Static):
    """Bloque de codigo resaltado con rich.Syntax cuando hay lenguaje."""

    def __init__(self, body: str, lang: str) -> None:
        if lang:
            try:
                renderable: Any = Syntax(body, lang, theme="github-dark", word_wrap=True)
            except Exception:
                renderable = body
        else:
            renderable = body
        # markup=False: si cae a texto plano, el codigo con corchetes ("[i]",
        # "dict[str, str]") no debe interpretarse como tags de estilo.
        super().__init__(renderable, markup=False)
