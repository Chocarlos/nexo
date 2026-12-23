"""Fila de herramienta del turno (F2/F3, tui-preview-spec seccion 3).

``✓ Leer nexo/auth.py · 2 archivos · 0,2 s``: una llamada a herramienta con
estado en curso/ok/fallo, resumen acotado y detalle expandible (lineas de
salida inertes sobre superficie ``panel2``). La fila es texto inerte; sin
detalle no se ofrece la accion de expandir (falla cerrada). En ancho
estrecho el objetivo se recorta antes que verbo, resumen y duracion.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal.widgets.turn_steps import format_seconds
from nexo.terminal_theme import terminal_literal


def _inert(value: str) -> str:
    """Representa controles literalmente y conserva una sola linea."""
    return terminal_literal(value).replace("\t", " ").replace("\n", " ")


#: Icono y token de color por estado; los estados desconocidos quedan pendientes.
_STATUS_ICONS = {
    "ok": ("✓", "ok"),
    "bad": ("✗", "bad"),
    "running": ("◐", "accent"),
    "pending": ("·", "dim"),
}

_STATUS_STYLES = {
    "ok": Style(color=_FACE_THEME.ok),
    "bad": Style(color=_FACE_THEME.bad),
    "accent": Style(color=_FACE_THEME.accent),
    "dim": Style(color=_FACE_THEME.dim),
}
_STYLE_VERB = Style(color=_FACE_THEME.dim)
_STYLE_TARGET = Style(color=_FACE_THEME.muted)
_STYLE_SUMMARY = Style(color=_FACE_THEME.muted)
_STYLE_SECONDS = Style(color=_FACE_THEME.dim)
_STYLE_ARROW = Style(color=_FACE_THEME.accent)
_STYLE_DETAIL = Style(color=_FACE_THEME.muted, bgcolor=_FACE_THEME.panel2)


class ToolRow(Static):
    """Fila de una llamada a herramienta del turno, con detalle expandible.

    API publica:

    - ``ToolRow(status, verb, target="", summary="", seconds=0.0,
      detail=None)`` con ``status`` en {"running", "ok", "bad", "pending"}
      (desconocido = pendiente) y ``detail`` una secuencia de lineas de
      salida (se renderizan inertes, sanitizadas).
    - ``set_status(estado)`` / ``set_detalle(lineas)``: refresco del turno en
      curso (llamadas repetidas OK; ``set_detalle(None)`` vacia el detalle).
    - ``status``, ``expanded``, ``has_detail``: estado actual;
      ``toggle_detail()`` pliega/despliega. Enter con el foco y clic alternan
      SOLO si hay detalle: sin detalle no se ofrece la accion.

    No publica mensajes. Como lo consume una pantalla: montarla junto a
    ``TurnSteps``/``MarkdownMessage`` del turno (o sola para una unica
    herramienta) y refrescar con ``set_status``/``set_detalle`` segun llegue
    el progreso del bridge. Todo el contenido es dato inerte.
    """

    can_focus = True

    BINDINGS = [
        Binding("enter", "toggle_detail", "Detalle"),
    ]

    def __init__(
        self,
        status: str = "pending",
        verb: str = "",
        target: str = "",
        summary: str = "",
        seconds: float | None = 0.0,
        detail: Sequence[str] | None = None,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self._status = status
        self._verb = verb
        self._target = target
        self._summary = summary
        self._seconds = seconds
        self._detail: list[str] = list(detail or [])
        self._expanded = False

    # --- API publica ---------------------------------------------------------

    @property
    def status(self) -> str:
        """Estado actual de la llamada."""
        return self._status

    @property
    def has_detail(self) -> bool:
        """True si hay lineas de detalle que expandir."""
        return bool(self._detail)

    @property
    def expanded(self) -> bool:
        """True si el detalle esta desplegado."""
        return self._expanded and self.has_detail

    @property
    def detail(self) -> tuple[str, ...]:
        """Lineas de detalle actuales."""
        return tuple(self._detail)

    def set_status(self, status: str) -> None:
        """Actualiza el estado (running -> ok/bad durante el turno)."""
        self._status = status
        self._render_row()

    def set_detalle(self, lines: Sequence[str] | None) -> None:
        """Sustituye las lineas de detalle; ``None`` vacia y pliega."""
        self._detail = list(lines or [])
        if not self._detail:
            self._expanded = False
        self._render_row()

    def toggle_detail(self) -> None:
        """Pliega/despliega el detalle (no-op sin detalle)."""
        if self.has_detail:
            self._expanded = not self._expanded
            self._render_row()

    # --- Interaccion ---------------------------------------------------------

    def action_toggle_detail(self) -> None:
        self.toggle_detail()

    def on_click(self, event: events.Click) -> None:
        self.toggle_detail()
        event.stop()

    def on_resize(self, event: events.Resize) -> None:
        self._render_row()

    def on_mount(self) -> None:
        self._render_row()

    # --- Render --------------------------------------------------------------

    def _render_row(self) -> None:
        content = self._row_text()
        if self.expanded:
            width = max(self.size.width - 2, 10)  # padding 0 1
            for line in self._detail:
                content.append("\n")
                content.append_text(self._detail_line(line, width))
        self.update(content)

    def _row_text(self) -> Text:
        """Fila: ``icon verbo objetivo ..... resumen duracion``."""
        icon, style_key = _STATUS_ICONS.get(self._status, _STATUS_ICONS["pending"])
        left = Text()
        left.append(icon, _STATUS_STYLES[style_key])
        left.append(" ")
        left.append(_inert(self._verb), _STYLE_VERB)
        target = _inert(self._target)
        right = Text()
        summary = _inert(self._summary)
        if summary:
            right.append(summary, _STYLE_SUMMARY)
            right.append("  ")
        if self._seconds is not None:
            right.append(format_seconds(self._seconds), _STYLE_SECONDS)
        if self.has_detail:
            right.append(" ")
            right.append("▾" if self._expanded else "▸", _STYLE_ARROW)
        # El objetivo (muted) absorbe el recorte; verbo y resumen se conservan.
        width = max(self.size.width - 2, 10)  # padding 0 1
        available = width - left.cell_len - right.cell_len - 2
        if available > 4 and len(target) > available:
            target = target[: max(available - 1, 1)].rstrip() + "…"
        left.append(" " + target if target else "", _STYLE_TARGET if target else None)
        left.append(" " * max(available - len(target), 1) if target else " ")
        return Text.assemble(left, right)

    def _detail_line(self, line: str, width: int) -> Text:
        """Linea de detalle inerte sobre ``panel2``, recortada al ancho."""
        text = _inert(line).rstrip() or " "
        # room: sangria de 2 + margen de 1; sin ancho real no se recorta.
        room = max(width - 3, 8)
        if len(text) > room:
            text = text[: max(room - 1, 1)].rstrip() + "…"
        line_text = Text()
        line_text.append("  ")
        line_text.append(text, _STYLE_DETAIL)
        line_text.append(" " * max(width - line_text.cell_len - 2, 0), _STYLE_DETAIL)
        return line_text
