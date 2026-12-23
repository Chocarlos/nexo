"""Pasos del turno del asistente, plegables (F2/F3, tui-preview-spec).

Cabecera ``▾ N pasos · T s`` (o ``▸`` colapsado) y filas con icono de
estado, verbo en ``dim``, detalle en ``muted`` y resumen/duracion alineados
a la derecha. Debajo de 84 columnas de terminal entra en modo compacto
(cabecera resumida tipo ``▸ 3 pasos · leer 2 · pytest ✗``) y se pliega
sola; Enter y clic alternan en cualquier modo.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME

#: Debajo de este ancho de terminal la cabecera se compacta y se pliega sola.
COMPACT_BELOW_COLUMNS = 84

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
_STYLE_DETAIL = Style(color=_FACE_THEME.muted)
_STYLE_SUMMARY = Style(color=_FACE_THEME.muted)
_STYLE_SECONDS = Style(color=_FACE_THEME.dim)
_STYLE_ARROW = Style(color=_FACE_THEME.accent)
_STYLE_TITLE = Style(bold=True, color=_FACE_THEME.text)
_STYLE_META = Style(color=_FACE_THEME.dim)
_STYLE_COMPACT_VERB = Style(color=_FACE_THEME.dim)
_STYLE_COMPACT_COUNT = Style(color=_FACE_THEME.muted)


@dataclass(frozen=True)
class StepRow:
    """Un paso del turno: estado, verbo, detalle, resumen y duracion.

    ``status`` admite "ok" | "bad" | "running" | "pending" (cualquier otro
    valor se pinta como pendiente).
    """

    status: str
    verb: str
    detail: str = ""
    summary: str = ""
    seconds: float = 0.0


def format_seconds(seconds: float) -> str:
    """Duracion legible: ``0,2 s``, ``18 s`` y ``m:ss`` a partir del minuto."""
    seconds = max(seconds, 0.0)
    if seconds >= 60.0:
        minutes = int(seconds // 60)
        return f"{minutes}:{int(seconds % 60):02d}"
    if float(seconds).is_integer():
        return f"{int(seconds)} s"
    return f"{seconds:.1f}".replace(".", ",") + " s"


class TurnSteps(Static):
    """Tabla plegable de los pasos de un turno del asistente.

    API pública:

    - ``TurnSteps(pasos=None, *, id=..., classes=...)`` con ``pasos`` una
      lista de ``StepRow(status, verb, detail="", summary="", seconds=0.0)``;
      ``status`` en {"ok", "bad", "running", "pending"} (desconocido =
      pendiente).
    - ``set_steps(lista)``: sustituye los pasos y re-renderiza; pensado para
      refrescar el turno en curso (llamadas repetidas OK).
    - ``steps`` / ``expanded`` / ``compact``: estado actual;
      ``set_expanded(bool)`` pliega o expande. Enter con el foco y clic
      alternan; por debajo de 84 columnas compacta la cabecera y se pliega
      solo (al volver al ancho queda plegado hasta que el usuario abra).

    No publica mensajes. Cómo lo consume una pantalla: montarlo tras (o junto
    a) cada ``MarkdownMessage`` del asistente y llamar ``set_steps`` con cada
    actualización de progreso del turno.
    """

    can_focus = True

    BINDINGS = [
        Binding("enter", "toggle_expand", "Plegar/expandir"),
    ]

    def __init__(
        self,
        steps: list[StepRow] | None = None,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self._steps: list[StepRow] = list(steps or [])
        self._expanded = True
        self._was_compact = False

    # --- API publica ---------------------------------------------------------

    @property
    def steps(self) -> tuple[StepRow, ...]:
        """Pasos actuales."""
        return tuple(self._steps)

    @property
    def expanded(self) -> bool:
        """True si las filas de pasos estan visibles."""
        return self._expanded

    @property
    def compact(self) -> bool:
        """Modo compacto: terminal por debajo de 84 columnas."""
        try:
            return self.screen.size.width < COMPACT_BELOW_COLUMNS
        except Exception:
            return False

    def set_steps(self, steps: list[StepRow]) -> None:
        """Sustituye los pasos y re-renderiza (turnos en curso incluidos)."""
        self._steps = list(steps)
        if self.is_mounted:
            self._render_steps()

    def set_expanded(self, expanded: bool) -> None:
        """Plegar/expandir programaticamente."""
        if self._expanded != expanded:
            self._expanded = expanded
            if self.is_mounted:
                self._render_steps()

    # --- Interaccion ---------------------------------------------------------

    def action_toggle_expand(self) -> None:
        self.set_expanded(not self._expanded)

    def on_click(self, event: events.Click) -> None:
        self.action_toggle_expand()
        event.stop()

    def on_resize(self, event: events.Resize) -> None:
        compact = self.compact
        if compact and not self._was_compact:
            self._expanded = False
        self._was_compact = compact
        self._render_steps()

    def on_mount(self) -> None:
        self._render_steps()

    # --- Render --------------------------------------------------------------

    def _render_steps(self) -> None:
        content = self._header_text()
        if self._expanded:
            width = max(self.size.width - 2, 10)
            for step in self._steps:
                content.append("\n")
                content.append_text(self._row_text(step, width))
        self.update(content)

    def _header_text(self) -> Text:
        count = len(self._steps)
        arrow = "▾" if self._expanded else "▸"
        header = Text()
        header.append(arrow, _STYLE_ARROW)
        header.append(f" {count} paso", _STYLE_TITLE)
        if count != 1:
            header.append("s", _STYLE_TITLE)
        header.append(" · ", _STYLE_META)
        if self.compact:
            header.append_text(self._compact_summary())
        else:
            total = sum(step.seconds for step in self._steps)
            header.append(format_seconds(total), _STYLE_META)
        return header

    def _compact_summary(self) -> Text:
        """``leer 2 · buscar 1 · pytest ✗``: verbos agrupados y fallos marcados."""
        order: list[str] = []
        grouped: dict[str, list[StepRow]] = {}
        for step in self._steps:
            verb = step.verb.strip().lower() or "?"
            if verb not in grouped:
                grouped[verb] = []
                order.append(verb)
            grouped[verb].append(step)
        summary = Text()
        for index, verb in enumerate(order):
            if index:
                summary.append(" · ", _STYLE_META)
            group = grouped[verb]
            summary.append(verb, _STYLE_COMPACT_VERB)
            if len(group) > 1:
                summary.append(f" {len(group)}", _STYLE_COMPACT_COUNT)
            if any(step.status == "bad" for step in group):
                summary.append(" ✗", _STATUS_STYLES["bad"])
        return summary

    def _row_text(self, step: StepRow, width: int) -> Text:
        """Fila del paso: ``icon verbo detalle ... resumen duracion``."""
        icon, style_key = _STATUS_ICONS.get(step.status, _STATUS_ICONS["pending"])
        left = Text()
        left.append("  ")
        left.append(icon, _STATUS_STYLES[style_key])
        left.append(" ")
        left.append(step.verb, _STYLE_VERB)
        if step.detail:
            left.append(" ")
        right = Text()
        if step.summary:
            right.append(step.summary, _STYLE_SUMMARY)
            right.append("  ")
        right.append(format_seconds(step.seconds), _STYLE_SECONDS)
        # El detalle (muted) absorbe el recorte; verbo y resumen se conservan.
        available = width - left.cell_len - right.cell_len - (1 if step.detail else 0)
        if step.detail and available >= len(step.detail):
            left.append(step.detail, _STYLE_DETAIL)
            available -= len(step.detail)
        elif step.detail and available > 3:
            left.append(step.detail[: available - 1].rstrip() + "…", _STYLE_DETAIL)
            available = 0
        elif step.detail:
            available = max(available, 0)
        left.append(" " * max(available, 0))
        row = Text.assemble(left, right)
        return row
