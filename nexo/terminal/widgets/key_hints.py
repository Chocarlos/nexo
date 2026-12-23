"""Pie de atajos contextuales (F2/F3, tui-preview-spec secciones 3-4).

``↑↓ Moverse   Tab Compositor   Ctrl+K Comandos ...   ● runtime listo``:
teclas en acento, descripciones en ``muted`` y estado del runtime a la
derecha. Se adapta al ancho: por debajo de 84 columnas usa las
descripciones cortas y luego va retirando los atajos de menor prioridad
(``priority`` ascendente; 0 = primera en caer) dejando ``…`` como señal de
que falta algo. No es enfocable y no publica mensajes.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.style import Style
from rich.text import Text
from textual import events
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal.widgets.turn_steps import COMPACT_BELOW_COLUMNS
from nexo.terminal_theme import terminal_literal

#: Separador entre atajos (tres espacios, como la maqueta de la spec).
_SEPARATOR = "   "


def _inert(value: str) -> str:
    """Representa controles literalmente y conserva una sola linea."""
    return terminal_literal(value).replace("\t", " ").replace("\n", " ")


_STYLE_KEY = Style(bold=True, color=_FACE_THEME.accent)
_STYLE_DESC = Style(color=_FACE_THEME.muted)
_STYLE_MORE = Style(color=_FACE_THEME.dim)
_STYLE_STATUS = Style(color=_FACE_THEME.muted)


@dataclass(frozen=True)
class KeyHint:
    """Un atajo del pie.

    ``key`` es la tecla ("Ctrl+K"), ``description`` su descripcion,
    ``short`` la variante para ancho estrecho (vacia = usar ``description``)
    y ``priority`` su prioridad de supervivencia: al estrechar se retiran
    primero las de numero mas bajo (0 cae primero).
    """

    key: str
    description: str
    short: str = ""
    priority: int = 0


class KeyHints(Static):
    """Pie de atajos contextuales que se adapta al ancho.

    API publica: ``KeyHints(hints=None, status="", *, ...)`` con ``hints``
    una lista de ``KeyHint``; ``set_hints(lista)`` y ``set_status(texto)``
    refrescan en vivo (llamadas repetidas OK); ``hints`` / ``status``
    devuelven el estado. En ancho estrecho (<84 columnas) usa las
    descripciones cortas y retira atajos de menor ``priority`` dejando
    ``…`` al final. El estado (p.ej. ``● runtime listo``) va a la derecha
    en ``muted`` y nunca se retira: es la señal de salud del runtime.

    No publica mensajes ni toma foco. Como lo consume una pantalla: dockearlo
    al pie (``dock: bottom``) y llamar ``set_hints`` al cambiar de pantalla o
    de contexto de foco, y ``set_status`` con el estado del bridge. Todo el
    contenido es dato inerte.
    """

    def __init__(
        self,
        hints: list[KeyHint] | None = None,
        status: str = "",
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self._hints: list[KeyHint] = list(hints or [])
        self._status = status

    # --- API publica ---------------------------------------------------------

    @property
    def hints(self) -> tuple[KeyHint, ...]:
        """Atajos registrados (los que puedan no caber se retiran al render)."""
        return tuple(self._hints)

    @property
    def status(self) -> str:
        """Texto de estado derecho (salud del runtime)."""
        return self._status

    def set_hints(self, hints: list[KeyHint]) -> None:
        """Sustituye los atajos y re-renderiza."""
        self._hints = list(hints)
        self._render_hints()

    def set_status(self, status: str) -> None:
        """Sustituye el estado derecho (vacio lo oculta)."""
        self._status = status
        self._render_hints()

    # --- Ciclo de vida --------------------------------------------------------

    def on_mount(self) -> None:
        self._render_hints()

    def on_resize(self, event: events.Resize) -> None:
        self._render_hints()

    # --- Render --------------------------------------------------------------

    def _compact(self) -> bool:
        """Modo compacto por debajo de 84 columnas de terminal."""
        try:
            return self.screen.size.width < COMPACT_BELOW_COLUMNS
        except Exception:
            return False

    def _kept_hints(self) -> tuple[list[KeyHint], bool]:
        """Atajos que caben (en orden original) y si se retiro alguno."""
        width = max(self.size.width, 1)
        compact = self._compact()
        entries = [(hint, (hint.short or hint.description) if compact else hint.description) for hint in self._hints]
        status_cost = len(_inert(self._status)) + 2 if self._status else 0

        def total(kept: list[tuple[KeyHint, str]]) -> int:
            hints_cost = sum(len(hint.key) + 1 + len(desc) for hint, desc in kept)
            return hints_cost + len(_SEPARATOR) * max(len(kept) - 1, 0) + status_cost

        kept = list(entries)
        dropped = False
        while kept and total(kept) + (2 if dropped else 0) > width:
            # Retira el de menor prioridad; a igualdad, el ultimo.
            victim = min(range(len(kept)), key=lambda i: (kept[i][0].priority, -i))
            kept.pop(victim)
            dropped = True
        return [hint for hint, _ in kept], dropped

    def _render_hints(self) -> None:
        kept, dropped = self._kept_hints()
        compact = self._compact()
        width = max(self.size.width, 1)
        line = Text(" ")
        position = 0
        for hint in kept:
            if position:
                line.append(_SEPARATOR)
            line.append(_inert(hint.key), _STYLE_KEY)
            line.append(" ")
            line.append(_inert((hint.short or hint.description) if compact else hint.description), _STYLE_DESC)
            position += 1
        if dropped and kept:
            line.append(_SEPARATOR)
            line.append("…", _STYLE_MORE)
        status = _inert(self._status)
        if status:
            pad = width - line.cell_len - len(status) - 2
            if pad < 1:
                # Estrecho: si el estado no cabe entero, se repliega a su
                # primera palabra (el punto de salud es lo irreducible; el
                # pie de 80x24 de la spec muestra solo el punto).
                status = status.split()[0] if status.split() else status
                pad = max(width - line.cell_len - len(status) - 1, 1)
            line.append(" " * pad)
            line.append(status, _STYLE_STATUS)
        self.update(line)
