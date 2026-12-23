"""Chips del compositor (F3, tui-preview-spec secciones 3 y 4).

Fila unica sobre el compositor: ``[modelo] [esfuerzo] [modo] [permisos]
[red] [adjuntos N] [contexto %]``. Cada chip es seleccionable por teclado
(flechas, Home/End) y activable con Enter o clic; publica ``ChipSelected``
al mover el cursor y ``ChipActivated`` al activarlo. Estados por chip:
``normal``, ``disabled`` (la navegacion se lo salta y el clic no hace nada)
y ``alert`` (tono ``warn``; seleccionado se pinta sobre ``badw`` para que
el aviso siga siendo legible). En ancho estrecho usa la etiqueta corta y
recorta chips por el final (menor prioridad) con indicador ``+N`` que no
es seleccionable: lo que no se ve no se puede activar.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal.widgets.turn_steps import COMPACT_BELOW_COLUMNS
from nexo.terminal_theme import terminal_literal


def _inert(value: str) -> str:
    """Representa controles literalmente y conserva una sola linea."""
    return terminal_literal(value).replace("\t", " ").replace("\n", " ")


_STYLE_BRACKET = Style(color=_FACE_THEME.dim)
_STYLE_LABEL = Style(color=_FACE_THEME.muted)
_STYLE_DISABLED = Style(color=_FACE_THEME.dim)
_STYLE_ALERT = Style(color=_FACE_THEME.warn)
_STYLE_SELECTED = Style(color=_FACE_THEME.text, bgcolor=_FACE_THEME.accw)
_STYLE_SELECTED_FOCUS = Style(color=_FACE_THEME.onf, bgcolor=_FACE_THEME.accf)
_STYLE_ALERT_SELECTED = Style(color=_FACE_THEME.bad, bgcolor=_FACE_THEME.badw)
_STYLE_HIDDEN = Style(color=_FACE_THEME.dim)


@dataclass(frozen=True)
class Chip:
    """Un chip del compositor.

    ``kind`` es el identificador estable que viaja en los mensajes (p.ej.
    ``"model"``); ``label`` es lo que se pinta; ``short`` es la variante
    para ancho estrecho (si viene vacia se usa ``label``); ``state`` admite
    "normal" | "disabled" | "alert" (desconocido = normal).
    """

    kind: str
    label: str
    short: str = ""
    state: str = "normal"


class ChipBar(Static):
    """Fila de chips seleccionables del compositor.

    Mensajes publicados (burbujean al contenedor):

    - ``ChipBar.ChipSelected(kind)``: el cursor de seleccion cambio de chip
      (teclado o clic); sirve para vista previa en vivo.
    - ``ChipBar.ChipActivated(kind)``: Enter sobre el chip seleccionado o
      clic directo; la pantalla abre su selector (modelo, esfuerzo...).

    API publica: ``chips``, ``set_chips(lista)`` (refresco en vivo),
    ``selected`` / ``selected_index``, ``select(indice)`` y ``activate()``.
    Las flechas y Home/End mueven el cursor saltando los deshabilitados;
    Enter activa. En ancho estrecho (<84 columnas) se usan las etiquetas
    cortas y los chips que no caben se ocultan con un indicador ``+N``.

    Como lo consume una pantalla: montarlo justo encima del ``Composer`` y
    escuchar ``ChipActivated`` para abrir el selector del ``kind`` (p.ej.
    la pantalla Modelos para ``"model"``); ``control`` devuelve la barra
    que publico el mensaje. El contenido de cada chip es dato inerte.
    """

    can_focus = True

    BINDINGS = [
        Binding("left", "cursor_left", "Chip anterior", show=False),
        Binding("right", "cursor_right", "Chip siguiente", show=False),
        Binding("home", "cursor_home", "Primer chip", show=False),
        Binding("end", "cursor_end", "Ultimo chip", show=False),
        Binding("enter", "activate", "Abrir chip"),
    ]

    def __init__(
        self,
        chips: list[Chip] | None = None,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self._chips: list[Chip] = list(chips or [])
        self._cursor: int | None = None
        self._ranges: list[tuple[int, int, int]] = []
        self._visible: list[int] = []

    # --- API publica ---------------------------------------------------------

    @property
    def chips(self) -> tuple[Chip, ...]:
        """Chips actuales."""
        return tuple(self._chips)

    @property
    def selected(self) -> Chip | None:
        """Chip bajo el cursor (``None`` si no hay ninguno seleccionable)."""
        if self._cursor is None or not (0 <= self._cursor < len(self._chips)):
            return None
        return self._chips[self._cursor]

    @property
    def selected_index(self) -> int | None:
        """Indice del chip bajo el cursor."""
        return self._cursor

    def set_chips(self, chips: list[Chip]) -> None:
        """Sustituye los chips y re-renderiza (llamadas repetidas OK).

        Si el chip seleccionado desaparece, el cursor pasa al primer chip
        visible seleccionable.
        """
        self._chips = list(chips)
        if self._cursor is not None and not (0 <= self._cursor < len(self._chips)):
            self._cursor = None
        if self.is_mounted:
            self._render_chips()

    def select(self, index: int) -> None:
        """Selecciona programaticamente el chip ``index`` (sin publicar)."""
        if 0 <= index < len(self._chips) and self._chips[index].state != "disabled":
            self._cursor = index
            if self.is_mounted:
                self._render_chips()

    # --- Interaccion ---------------------------------------------------------

    def action_cursor_left(self) -> None:
        self._move(-1)

    def action_cursor_right(self) -> None:
        self._move(1)

    def action_cursor_home(self) -> None:
        candidates = [i for i in self._visible if self._chips[i].state != "disabled"]
        if candidates:
            self._set_cursor(candidates[0])

    def action_cursor_end(self) -> None:
        candidates = [i for i in self._visible if self._chips[i].state != "disabled"]
        if candidates:
            self._set_cursor(candidates[-1])

    def action_activate(self) -> None:
        chip = self.selected
        if chip is not None and chip.state != "disabled":
            self.post_message(self.ChipActivated(chip.kind, self))

    def on_click(self, event: events.Click) -> None:
        offset_x = self.content_region.x - self.region.x
        x = event.x - offset_x
        for start, end, index in self._ranges:
            if start <= x < end and self._chips[index].state != "disabled":
                if self._cursor != index:
                    self._cursor = index
                    self.post_message(self.ChipSelected(self._chips[index].kind, self))
                    self._render_chips()
                self.post_message(self.ChipActivated(self._chips[index].kind, self))
                event.stop()
                return
        event.stop()

    def on_resize(self, event: events.Resize) -> None:
        self._render_chips()

    def on_mount(self) -> None:
        self._render_chips()

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()

    # --- Mensajes ------------------------------------------------------------

    @dataclass
    class ChipSelected(Message):
        """El cursor de seleccion cambio de chip."""

        kind: str
        chip_bar: ChipBar | None = None

        @property
        def control(self) -> ChipBar | None:
            """La barra que publico el mensaje."""
            return self.chip_bar

    @dataclass
    class ChipActivated(Message):
        """Se activo un chip (Enter o clic): abrir su selector."""

        kind: str
        chip_bar: ChipBar | None = None

        @property
        def control(self) -> ChipBar | None:
            """La barra que publico el mensaje."""
            return self.chip_bar

    # --- Render --------------------------------------------------------------

    def _compact(self) -> bool:
        """Modo compacto por debajo de 84 columnas de terminal."""
        try:
            return self.screen.size.width < COMPACT_BELOW_COLUMNS
        except Exception:
            return False

    def _set_cursor(self, index: int) -> None:
        if self._cursor != index:
            self._cursor = index
            self.post_message(self.ChipSelected(self._chips[index].kind, self))
            self._render_chips()

    def _move(self, direction: int) -> None:
        candidates = [i for i in self._visible if self._chips[i].state != "disabled"]
        if not candidates:
            return
        if self._cursor is None:
            self._set_cursor(candidates[0] if direction > 0 else candidates[-1])
            return
        following = [i for i in candidates if (i > self._cursor if direction > 0 else i < self._cursor)]
        if following:
            self._set_cursor(following[0] if direction > 0 else following[-1])

    def _layout(self) -> tuple[list[tuple[int, str]], int]:
        """Indices visibles con su etiqueta final y cuantos quedaron ocultos.

        La prioridad es el orden de la lista: si no caben, se recortan los
        ultimos y se anade el indicador ``+N``. Con una sola etiqueta que no
        cabe, se recorta la etiqueta con elipsis.
        """
        width = max(self.size.width, 1)
        compact = self._compact()
        labels = [_inert(chip.short or chip.label if compact else chip.label) for chip in self._chips]
        count = len(labels)
        hidden = 0
        while hidden < count:
            kept = count - hidden
            separator = kept - 1
            marker = 4 if hidden else 0  # " +N" + separador
            total = sum(len(label) + 2 for label in labels[:kept]) + separator + marker
            if total <= width or kept == 1:
                break
            hidden += 1
        kept = count - hidden
        if kept == 1:
            label = labels[0]
            room = max(width - 4 - (4 if hidden else 0) - 2, 1)
            if len(label) > room:
                labels[0] = label[: max(room - 1, 1)].rstrip() + "…"
        return list(enumerate(labels[:kept])), hidden

    def _render_chips(self) -> None:
        entries, hidden = self._layout()
        self._visible = [index for index, _ in entries]
        # Si el chip del cursor quedo fuera del recorte, salta al primer
        # visible seleccionable (lo oculto no se puede activar).
        if self._cursor is not None and self._cursor not in self._visible:
            candidates = [i for i in self._visible if self._chips[i].state != "disabled"]
            self._cursor = candidates[0] if candidates else None
        self._ranges = []
        content = Text(" ")
        cursor = self._cursor
        for position, (index, label) in enumerate(entries):
            chip = self._chips[index]
            start = content.cell_len + 1  # '['
            if chip.state == "disabled":
                content.append("[", _STYLE_BRACKET)
                content.append(label, _STYLE_DISABLED)
                content.append("]", _STYLE_BRACKET)
            elif index == cursor:
                if chip.state == "alert":
                    style = _STYLE_ALERT_SELECTED
                elif self.has_focus:
                    style = _STYLE_SELECTED_FOCUS
                else:
                    style = _STYLE_SELECTED
                content.append("[", _STYLE_BRACKET)
                content.append(label, style)
                content.append("]", _STYLE_BRACKET)
            else:
                content.append("[", _STYLE_BRACKET)
                content.append(label, _STYLE_ALERT if chip.state == "alert" else _STYLE_LABEL)
                content.append("]", _STYLE_BRACKET)
            end = content.cell_len
            self._ranges.append((start, end, index))
            if position < len(entries) - 1 or hidden:
                content.append(" ")
        if hidden:
            content.append(f"+{hidden}", _STYLE_HIDDEN)
        self.update(content)
