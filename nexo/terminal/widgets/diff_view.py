"""Diff unificado coloreado (F2/F3, tui-preview-spec: tarjeta de aprobacion).

Recibe un diff unificado en texto y lo pinta con numero de linea: ``-`` en
``bad`` sobre ``delete_bg``, ``+`` en ``ok`` sobre ``add`` y contexto en
``muted``; cabecera ``+N −M``. El limite de lineas es configurable y el
indicador ``… N lineas mas`` conmuta a modo completo con Enter (o clic en
``toggle_full``). Diffs vacios, binarios o malformados se pintan sin lanzar.
"""

from __future__ import annotations

import re

from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal_theme import terminal_literal

#: Lineas de diff pintadas por defecto antes del indicador "… N lineas mas".
DEFAULT_MAX_LINES = 12

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

_STYLE_HEADER_ADD = Style(bold=True, color=_FACE_THEME.ok)
_STYLE_HEADER_DEL = Style(bold=True, color=_FACE_THEME.bad)
_STYLE_ADD = Style(color=_FACE_THEME.ok, bgcolor=_FACE_THEME.add)
_STYLE_DEL = Style(color=_FACE_THEME.bad, bgcolor=_FACE_THEME.delete_bg)
_STYLE_CONTEXT = Style(color=_FACE_THEME.muted)
_STYLE_META = Style(color=_FACE_THEME.dim)
_STYLE_HUNK = Style(color=_FACE_THEME.accent)
_STYLE_NUMBER = Style(color=_FACE_THEME.dim)
_STYLE_NUMBER_ADD = Style(color=_FACE_THEME.dim, bgcolor=_FACE_THEME.add)
_STYLE_NUMBER_DEL = Style(color=_FACE_THEME.dim, bgcolor=_FACE_THEME.delete_bg)
_STYLE_MORE = Style(color=_FACE_THEME.dim)


def _parse_diff(diff: str) -> tuple[int, int, list[tuple[str, str, str, str]]]:
    """Clasifica las lineas del diff: (anadidas, borradas, filas).

    Cada fila es ``(numero, signo, contenido, tipo)`` con tipo en
    {"add", "del", "context", "hunk", "meta"}. Las lineas sin cabecera de
    hunk conocida se pintan como meta: nunca se lanza.
    """
    added = 0
    deleted = 0
    rows: list[tuple[str, str, str, str]] = []
    old_no = 0
    new_no = 0
    old_remaining = 0
    new_remaining = 0
    for line in terminal_literal(diff).splitlines():
        if line.startswith(("diff ", "index ", "new file ", "deleted file ", "rename ", "similarity ")):
            old_remaining = new_remaining = 0
            rows.append(("", "", line, "meta"))
        elif line.startswith(("Binary files ", "GIT binary patch")) or (
            not (old_remaining or new_remaining) and line.startswith(("--- ", "+++ "))
        ):
            rows.append(("", "", line, "meta"))
        elif line.startswith("\\"):
            rows.append(("", "", line, "meta"))
        elif hunk := _HUNK_RE.match(line):
            old_no = int(hunk.group(1))
            new_no = int(hunk.group(3))
            old_remaining = int(hunk.group(2) or "1")
            new_remaining = int(hunk.group(4) or "1")
            rows.append(("", "", line, "hunk"))
        elif line.startswith("+"):
            added += 1
            rows.append((str(new_no), "+", line[1:], "add"))
            new_no += 1
            new_remaining = max(new_remaining - 1, 0)
        elif line.startswith("-"):
            deleted += 1
            rows.append((str(old_no), "-", line[1:], "del"))
            old_no += 1
            old_remaining = max(old_remaining - 1, 0)
        elif line.startswith(" "):
            rows.append((str(new_no), "", line[1:], "context"))
            old_no += 1
            new_no += 1
            old_remaining = max(old_remaining - 1, 0)
            new_remaining = max(new_remaining - 1, 0)
        else:
            rows.append(("", "", line, "meta"))
    return added, deleted, rows


class DiffView(Static):
    """Vista de un diff unificado con numero de linea y colores del diseno.

    API pública:

    - ``DiffView(diff="", *, max_lines=12, id=..., classes=...)``: ``max_lines``
      limita las líneas pintadas antes del indicador ``… N lineas mas``
      (``None`` = sin límite).
    - ``set_diff(texto)``: carga (o sustituye) el diff y re-renderiza; tolera
      vacíos, binarios y malformados sin lanzar.
    - ``diff`` / ``full_view``: estado actual; ``toggle_full()`` alterna entre
      vista acotada y completa. Enter con el foco y clic hacen lo mismo.

    No publica mensajes. Cómo lo consume una pantalla: montarlo (p. ej. dentro
    de la tarjeta de una aprobación o de un paso de parche) y llamar
    ``set_diff`` al recibir el payload del bridge.
    """

    can_focus = True

    BINDINGS = [
        Binding("enter", "toggle_full", "Diff completo"),
    ]

    def __init__(
        self,
        diff: str = "",
        *,
        max_lines: int | None = DEFAULT_MAX_LINES,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self.max_lines = max_lines
        # El render se difiere a on_mount: Static.update fuera de una app
        # activa (constructor pre-mount) no puede visualizar el renderable.
        self._diff = str(diff or "")
        self._full_view = False

    # --- API publica ---------------------------------------------------------

    @property
    def diff(self) -> str:
        """Diff unificado recibido."""
        return self._diff

    @property
    def full_view(self) -> bool:
        """True cuando se pintan todas las lineas (sin indicador de corte)."""
        return self._full_view

    def set_diff(self, diff: str) -> None:
        """Carga un diff nuevo y re-renderiza; nunca lanza."""
        self._diff = str(diff or "")
        if self.is_mounted:
            self._render_diff()

    def toggle_full(self) -> None:
        """Alterna entre el limite de lineas y el diff completo."""
        self._full_view = not self._full_view
        if self.is_mounted:
            self._render_diff()

    # --- Interaccion ---------------------------------------------------------

    def action_toggle_full(self) -> None:
        self.toggle_full()

    def on_click(self, event: events.Click) -> None:
        self.toggle_full()
        event.stop()

    def on_mount(self) -> None:
        self._render_diff()

    # --- Render --------------------------------------------------------------

    def _render_diff(self) -> None:
        try:
            content = self._build_content()
        except Exception:
            content = Text(terminal_literal(self._diff))
        self.update(content)

    def _build_content(self) -> Text:
        added, deleted, rows = _parse_diff(self._diff)
        header = Text()
        header.append(f"+{added}", _STYLE_HEADER_ADD)
        header.append(" ")
        header.append(f"−{deleted}", _STYLE_HEADER_DEL)
        gutter = self._gutter_width(rows)
        if self.max_lines is not None and not self._full_view and len(rows) > self.max_lines:
            visible, hidden = rows[: self.max_lines], len(rows) - self.max_lines
            indicator = f"… {hidden} lineas mas"
        else:
            visible, hidden = rows, 0
            indicator = ""
        for number, sign, line, kind in visible:
            header.append("\n")
            header.append_text(self._row_text(number, sign, line, kind, gutter))
        if indicator:
            header.append("\n")
            header.append(indicator, _STYLE_MORE)
        return header

    @staticmethod
    def _gutter_width(rows: list[tuple[str, str, str, str]]) -> int:
        numbers = [len(number) for number, _sign, _line, _kind in rows if number]
        return max(numbers) if numbers else 3

    @staticmethod
    def _row_text(number: str, sign: str, line: str, kind: str, gutter: int) -> Text:
        if kind == "add":
            head_style, body_style = _STYLE_NUMBER_ADD, _STYLE_ADD
        elif kind == "del":
            head_style, body_style = _STYLE_NUMBER_DEL, _STYLE_DEL
        else:
            head_style, body_style = _STYLE_NUMBER, _STYLE_CONTEXT
        row = Text()
        label = f"{number:>{gutter}} {sign}" if number else " " * (gutter + 1)
        if kind in {"hunk", "meta"}:
            row.append(" " * (gutter + 2))
            row.append((sign or "") + line, _STYLE_HUNK if kind == "hunk" else _STYLE_META)
            return row
        row.append(label + " ", head_style)
        row.append(line, body_style)
        return row
