"""Popup de autocompletado del compositor (F3, tui-preview-spec seccion 3).

Lista flotante para ``/comandos``, ``@archivos`` y rutas: filtrado en vivo
por ``set_query``, navegacion con flechas, ``Tab``/``Enter`` aceptan,
``Esc`` cierra, estados ``Buscando...`` y ``Sin resultados``. Los items son
datos inertes (sin markup) y el popup no toca el texto del compositor: la
pantalla escucha ``Accepted`` y aplica el reemplazo con ``value``.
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
from nexo.terminal_theme import terminal_literal

#: Items visibles a la vez; el resto queda accesible con la ventana scrollable.
VISIBLE_ROWS = 8


def _inert(value: str) -> str:
    """Representa controles literalmente y conserva una sola linea."""
    return terminal_literal(value).replace("\t", " ").replace("\n", " ")


_STYLE_LABEL = Style(color=_FACE_THEME.text)
_STYLE_LABEL_MUTED = Style(color=_FACE_THEME.muted)
_STYLE_HINT = Style(color=_FACE_THEME.muted)
_STYLE_HIGHLIGHT = Style(color=_FACE_THEME.text, bgcolor=_FACE_THEME.accw)
_STYLE_HINT_HIGHLIGHT = Style(color=_FACE_THEME.muted, bgcolor=_FACE_THEME.accw)
_STYLE_EMPTY = Style(color=_FACE_THEME.dim)


@dataclass(frozen=True)
class CompletionItem:
    """Una opcion del popup.

    ``value`` es lo que se inserta al aceptar (p.ej. ``"/attach"`` o la ruta
    completa); ``label`` es lo que se pinta (por defecto ``value``); ``hint``
    es el texto secundario alineado a la derecha (p.ej. la descripcion del
    comando). Todo se renderiza inerte.
    """

    value: str
    label: str = ""
    hint: str = ""

    @property
    def display(self) -> str:
        """Etiqueta efectiva."""
        return self.label or self.value


class CompletionPopup(Static):
    """Lista flotante de autocompletado del compositor.

    Mensajes publicados (burbujean al contenedor):

    - ``CompletionPopup.Accepted(item, kind)``: ``Tab``/``Enter`` o clic sobre
      un item; la pantalla sustituye la palabra del compositor por ``value``.
    - ``CompletionPopup.Dismissed(kind)``: ``Esc`` o ``close()``; la pantalla
      desmonta o oculta el popup.

    API publica: ``set_candidates(items)`` (catalogo completo; se filtra
    internamente), ``set_query(texto)`` (filtrado en vivo, reinicia el
    cursor), ``set_loading(bool)`` (estado ``Buscando...``), ``selected``
    (item bajo el cursor o ``None``), ``move_cursor(delta)``, ``accept()`` y
    ``close()``. Las flechas mueven, ``home``/``end`` saltan al primero y
    ultimo. Aceptar sin resultados no publica nada (falla cerrada).

    Como lo consume una pantalla: montarlo junto al ``Composer`` cuando este
    publique ``Composer.Trigger(kind, query)``; pasarle el catalogo con
    ``set_candidates``, reflejar el ``query`` con ``set_query`` y escuchar
    ``Accepted`` para reemplazar la palabra ``@``/``/`` por ``item.value`` +
    un espacio. El popup NO escribe en el compositor.
    """

    can_focus = True

    BINDINGS = [
        Binding("up", "cursor_up", "Item anterior", show=False),
        Binding("down", "cursor_down", "Item siguiente", show=False),
        Binding("home", "cursor_home", "Primer item", show=False),
        Binding("end", "cursor_end", "Ultimo item", show=False),
        Binding("enter,tab", "accept", "Aceptar"),
        Binding("escape", "close", "Cerrar"),
    ]

    def __init__(
        self,
        kind: str = "command",
        candidates: list[CompletionItem] | None = None,
        *,
        visible_rows: int = VISIBLE_ROWS,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self.kind = kind
        self._visible_rows = min(max(1, visible_rows), VISIBLE_ROWS)
        self._candidates: list[CompletionItem] = list(candidates or [])
        self._filtered: list[CompletionItem] = []
        self._query = ""
        self._loading = False
        self._cursor = 0
        self._window_start = 0

    # --- API publica ---------------------------------------------------------

    @property
    def candidates(self) -> tuple[CompletionItem, ...]:
        """Catalogo completo (sin filtrar)."""
        return tuple(self._candidates)

    @property
    def filter_query(self) -> str:
        """Texto de filtrado actual."""
        return self._query

    @property
    def selected(self) -> CompletionItem | None:
        """Item bajo el cursor, o ``None`` si no hay resultados."""
        if self._loading or not (0 <= self._cursor < len(self._filtered)):
            return None
        return self._filtered[self._cursor]

    def set_candidates(self, candidates: list[CompletionItem]) -> None:
        """Sustituye el catalogo y re-filtra con el query vigente."""
        self._candidates = list(candidates)
        self._apply_filter()

    def set_query(self, query: str) -> None:
        """Filtra en vivo; el cursor vuelve al primer resultado."""
        self._query = query
        self._apply_filter()

    def set_loading(self, loading: bool) -> None:
        """Estado ``Buscando...``: no hay items seleccionables."""
        self._loading = loading
        if self.is_mounted:
            self._render_items()

    def move_cursor(self, delta: int) -> None:
        """Mueve el cursor ``delta`` posiciones dentro de los resultados."""
        if not self._filtered:
            return
        self._cursor = min(max(self._cursor + delta, 0), len(self._filtered) - 1)
        self._render_items()

    def accept(self) -> None:
        """Publica ``Accepted`` con el item bajo el cursor (si lo hay)."""
        item = self.selected
        if item is not None:
            self.post_message(self.Accepted(item, self.kind, self))

    def close(self) -> None:
        """Publica ``Dismissed``: la pantalla decide como desmontar."""
        self.post_message(self.Dismissed(self.kind, self))

    # --- Interaccion ---------------------------------------------------------

    def action_cursor_up(self) -> None:
        self.move_cursor(-1)

    def action_cursor_down(self) -> None:
        self.move_cursor(1)

    def action_cursor_home(self) -> None:
        if self._filtered:
            self._cursor = 0
            self._render_items()

    def action_cursor_end(self) -> None:
        if self._filtered:
            self._cursor = len(self._filtered) - 1
            self._render_items()

    def action_accept(self) -> None:
        self.accept()

    def action_close(self) -> None:
        self.close()

    def on_click(self, event: events.Click) -> None:
        offset_y = self.content_region.y - self.region.y
        row = event.y - offset_y
        index = self._window_start + row
        if 0 <= row < self._visible_rows and 0 <= index < len(self._filtered):
            self._cursor = index
            self._render_items()
            self.accept()
        event.stop()

    def on_mount(self) -> None:
        # En este punto is_mounted aun es False (patron de TurnSteps): se
        # filtra y se renderiza directamente.
        self._apply_filter()
        self._render_items()

    def on_resize(self, event: events.Resize) -> None:
        self._render_items()

    # --- Mensajes ------------------------------------------------------------

    @dataclass
    class Accepted(Message):
        """Se acepto un item (Enter, Tab o clic)."""

        item: CompletionItem
        kind: str
        popup: CompletionPopup | None = None

        @property
        def control(self) -> CompletionPopup | None:
            """El popup que publico el mensaje."""
            return self.popup

    @dataclass
    class Dismissed(Message):
        """Se cerro el popup (Esc); la pantalla lo desmonta."""

        kind: str
        popup: CompletionPopup | None = None

        @property
        def control(self) -> CompletionPopup | None:
            """El popup que publico el mensaje."""
            return self.popup

    # --- Filtrado y render ---------------------------------------------------

    def _apply_filter(self) -> None:
        needle = _inert(self._query).strip().lower()
        if needle:
            self._filtered = [
                item for item in self._candidates if needle in item.value.lower() or needle in item.display.lower()
            ]
        else:
            self._filtered = list(self._candidates)
        self._cursor = 0
        self._window_start = 0
        if self.is_mounted:
            self._render_items()

    def _render_items(self) -> None:
        content = Text()
        if self._loading:
            content.append("Buscando...", _STYLE_EMPTY)
            self.update(content)
            return
        if not self._filtered:
            content.append("Sin resultados", _STYLE_EMPTY)
            self.update(content)
            return
        self._window_start = min(self._window_start, max(len(self._filtered) - 1, 0))
        if self._cursor < self._window_start:
            self._window_start = self._cursor
        elif self._cursor >= self._window_start + self._visible_rows:
            self._window_start = self._cursor - self._visible_rows + 1
        width = max(self.size.width, 12)  # size excluye el borde tall
        for position, index in enumerate(
            range(self._window_start, min(self._window_start + self._visible_rows, len(self._filtered)))
        ):
            if position:
                content.append("\n")
            item = self._filtered[index]
            highlighted = index == self._cursor
            label = _inert(item.display)
            hint = _inert(item.hint)
            room = width - (3 + len(hint) if hint else 0)
            # Sin ancho real (montaje previo al layout) no se recorta: el
            # clipping del widget contiene el desborde hasta el on_resize.
            if room > 4 and len(label) > max(room - 1, 1):
                label = label[: max(room - 1, 1)].rstrip() + "…"
            content.append(" ")
            content.append(label, _STYLE_HIGHLIGHT if highlighted else _STYLE_LABEL)
            if hint and len(label) + 3 + len(hint) <= width:
                content.append(" " * max(room - len(label), 1), _STYLE_HINT_HIGHLIGHT if highlighted else None)
                content.append(hint, _STYLE_HINT_HIGHLIGHT if highlighted else _STYLE_HINT)
        self.update(content)
