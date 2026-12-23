"""Compositor multilinea del chat (F2/F3, tui-preview-spec seccion 3).

``TextArea`` con el contrato de atajos que aprobo Carlos: Enter envia,
Ctrl+J / Alt+Enter insertan salto de linea, Arriba/Abajo recorren el
historial cuando el cursor esta en la primera/ultima linea. ``@`` y ``/`` al
inicio de una palabra publican ``Trigger`` para el autocompletado que se
cablea despues en ``TerminalFaceApp``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.actions import SkipAction
from textual.binding import Binding
from textual.message import Message
from textual.strip import Strip
from textual.widgets import TextArea

from nexo.terminal.theme.styles import _FACE_THEME

#: Filas de contenido maximas del compositor (el borde tall anade 2).
MAX_ROWS = 6

#: Entradas maximas del historial (las mas viejas se descartan).
MAX_HISTORY = 100

_PLACEHOLDER_STYLE = Style(color=_FACE_THEME.dim)
_TRIGGER_WORD_RE = re.compile(r"\S*$")


class Composer(TextArea):
    """``TextArea`` que envia con Enter y crece de 1 a 6 filas.

    Mensajes publicados (burbujean al contenedor):

    - ``Composer.Submitted(value)``: Enter envia el texto y no inserta salto.
    - ``Composer.Trigger(kind, query)``: la palabra del cursor empieza por
      ``@`` (archivos) o ``/`` (comandos); ``query`` es lo tecleado despues
      del disparador. Se re-publica cuando cambia (kind, query).

    API pública: ``input_history`` (histórico de entradas, tope 100) y la de
    ``TextArea`` (``text``, ``focus``...). El placeholder se pinta solo sin
    foco y sin texto: con foco el cursor ocupa la primera fila (mismo criterio
    que ``Input`` en reposo).

    Cómo lo consume una pantalla: ``yield Composer(id="composer")`` y
    escuchar ``Composer.Submitted`` (enviar el turno) y ``Composer.Trigger``
    (abrir el popup de autocompletado con ``query``); ``control`` devuelve el
    compositor que publicó.
    """

    BINDINGS = [
        Binding("enter", "submit", "Enviar", priority=True),
        Binding("ctrl+j,alt+enter", "newline", "Nueva linea", show=False),
    ]

    def __init__(
        self,
        *,
        placeholder: str = "Escribe tu objetivo...",
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(
            name=name,
            id=id,
            classes=classes,
            soft_wrap=True,
            show_line_numbers=False,
        )
        self.placeholder = placeholder
        self._history: list[str] = []
        self._history_index: int | None = None
        self._history_draft: str = ""
        self._last_trigger: tuple[str, str] | None = None

    @dataclass
    class Submitted(Message):
        """Texto enviado con Enter."""

        value: str
        composer: Composer | None = None

        @property
        def control(self) -> Composer | None:
            """El compositor que envio el mensaje."""
            return self.composer

    @dataclass
    class Trigger(Message):
        """Palabra del cursor con disparador de autocompletado."""

        kind: str
        query: str
        composer: Composer | None = None

        @property
        def control(self) -> Composer | None:
            """El compositor que publico el mensaje."""
            return self.composer

    # --- Envio y saltos de linea ---------------------------------------------

    def action_submit(self) -> None:
        """Enter: publica ``Submitted`` y vacia el compositor (sin insertar salto).

        ``priority=True`` preempta al ``_on_key`` de ``TextArea`` (que insertaria
        ``\\n``); si el foco no esta aqui (p.ej. un modal retiene la tecla), la
        tecla se cede con ``SkipAction``.
        """
        if not self.has_focus:
            raise SkipAction
        value = self.text
        if not value.strip():
            return
        self._push_history(value)
        self._history_index = None
        self._history_draft = ""
        self._last_trigger = None
        self.text = ""
        self.post_message(self.Submitted(value, self))

    def action_newline(self) -> None:
        """Ctrl+J / Alt+Enter: insertan un salto de linea sin enviar."""
        self.insert("\n")

    # --- Historial con Arriba/Abajo -------------------------------------------

    def action_cursor_up(self, select: bool = False) -> None:
        """Arriba en la primera linea sube por el historial; si no, mueve el cursor."""
        if not select and self._history and self.cursor_location[0] == 0:
            if self._history_index is None:
                self._history_draft = self.text
                self._history_index = len(self._history) - 1
            elif self._history_index > 0:
                self._history_index -= 1
            else:
                return
            self._load_history_entry()
            return
        super().action_cursor_up(select)

    def action_cursor_down(self, select: bool = False) -> None:
        """Abajo en la ultima linea baja por el historial y restaura el borrador."""
        if not select and self._history_index is not None and self.cursor_location[0] == len(self.document.lines) - 1:
            if self._history_index < len(self._history) - 1:
                self._history_index += 1
                self._load_history_entry()
            else:
                self._history_index = None
                self.text = self._history_draft
                self._cursor_to_end()
            return
        super().action_cursor_down(select)

    def _push_history(self, value: str) -> None:
        if self._history and self._history[-1] == value:
            return
        self._history.append(value)
        if len(self._history) > MAX_HISTORY:
            del self._history[0]

    def _load_history_entry(self) -> None:
        index = self._history_index
        if index is None:
            return
        self.text = self._history[index]
        self._cursor_to_end()

    def _cursor_to_end(self) -> None:
        last = len(self.document.lines) - 1
        self.move_cursor((last, len(self.document.lines[last])))

    @property
    def input_history(self) -> tuple[str, ...]:
        """Historial de entradas enviadas (la mas reciente al final).

        Se llama ``input_history`` porque ``TextArea`` ya usa ``history`` para
        su pila de undo.
        """
        return tuple(self._history)

    # --- Ctrl+C sin seleccion sube a la app (mismo patron que PromptInput) ----

    def action_copy(self) -> None:
        if not self.selected_text:
            raise SkipAction
        super().action_copy()

    # --- Altura, placeholder y triggers al cambiar el texto -------------------

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self._apply_auto_height()
        self._maybe_trigger()
        self.refresh()

    def on_mount(self) -> None:
        self._apply_auto_height()

    def _apply_auto_height(self) -> None:
        """Altura = filas de texto (1..6) + 2 del borde tall."""
        rows = self.text.count("\n") + 1 if self.text else 1
        self.styles.height = min(max(rows, 1), MAX_ROWS) + 2

    def _maybe_trigger(self) -> None:
        """Publica ``Trigger`` si la palabra del cursor empieza por @ o /."""
        row, column = self.cursor_location
        before_cursor = self.document.lines[row][:column] if row < len(self.document.lines) else ""
        match = _TRIGGER_WORD_RE.search(before_cursor)
        word = match.group() if match else ""
        if word[:1] not in {"@", "/"}:
            self._last_trigger = None
            return
        kind = "file" if word[0] == "@" else "command"
        current = (kind, word[1:])
        if current != self._last_trigger:
            self._last_trigger = current
            self.post_message(self.Trigger(kind, word[1:], self))

    # --- Placeholder pintado sobre la primera fila ----------------------------

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        if self.placeholder and not self.text and not self.has_focus and y == 0:
            return self._placeholder_strip(strip.cell_length)
        return strip

    def _placeholder_strip(self, width: int) -> Strip:
        text = self.placeholder[: max(width - 2, 0)]
        pad = max(width - Text(text).cell_len, 0)
        segments: list[Segment] = []
        if text:
            segments.append(Segment(text, _PLACEHOLDER_STYLE))
        if pad:
            segments.append(Segment(" " * pad))
        return Strip(segments, width)

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()
