"""Banner fijo sobre el compositor (F2/F3, tui-preview-spec seccion 4).

Aprobacion pendiente en ancho estrecho, errores y avisos: ``▲ Editar
nexo/auth.py · riesgo medio · +1 −1`` con acciones por teclado ``[a
Aprobar] [r Rechazar]`` y contador ``1 de 2``. Nunca crece mas de tres
filas (titulo, cuerpo, acciones) y nunca desplaza al compositor fuera de
pantalla: la pantalla lo docka (``dock: bottom`` encima del compositor) y
el banner se encarga de truncar por ancho.

El banner NO ejecuta nada: publica ``ActionTriggered(identifier)`` cuando
la tecla/clic coincide con una accion, SOLO con el foco en el banner. La
pantalla decide (y las acciones destructivas piden confirmacion aparte,
con el token estricto si aplica).
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.style import Style
from rich.text import Text
from textual import events
from textual.message import Message
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal_theme import terminal_literal


def _inert(value: str) -> str:
    """Representa controles literalmente y conserva una sola linea."""
    return terminal_literal(value).replace("\t", " ").replace("\n", " ")


#: Icono y token por nivel; nivel desconocido = aviso (nunca silencioso).
_LEVEL_ICONS = {
    "info": ("●", "accent"),
    "warn": ("▲", "warn"),
    "error": ("✗", "bad"),
}

_LEVEL_STYLES = {
    "accent": Style(color=_FACE_THEME.accent),
    "warn": Style(color=_FACE_THEME.warn),
    "bad": Style(color=_FACE_THEME.bad),
}
_STYLE_TITLE = Style(bold=True, color=_FACE_THEME.text)
_STYLE_BODY = Style(color=_FACE_THEME.muted)
_STYLE_COUNTER = Style(color=_FACE_THEME.dim)
_STYLE_BRACKET = Style(color=_FACE_THEME.dim)
_STYLE_KEY = Style(bold=True, color=_FACE_THEME.accent)
_STYLE_KEY_DANGER = Style(bold=True, color=_FACE_THEME.bad)
_STYLE_LABEL = Style(color=_FACE_THEME.text)


@dataclass(frozen=True)
class BannerAction:
    """Una accion por teclado del banner.

    ``key`` es la tecla que la dispara (p.ej. "a", "r", "f3"); ``label`` lo
    que se pinta; ``identifier`` es el identificador estable que viaja en
    ``ActionTriggered`` (p.ej. "approve"); ``danger`` pinta la tecla en tono
    de error (la confirmacion sigue siendo cosa de la pantalla).
    """

    key: str
    label: str
    identifier: str
    danger: bool = False


class Banner(Static):
    """Banner fijo con acciones por teclado (aprobaciones, errores, avisos).

    Mensajes publicados (burbujean al contenedor):

    - ``Banner.ActionTriggered(identifier)``: tecla o clic sobre una accion.
      Las teclas de accion SOLO actuan con el foco en el banner (escribir en
      el compositor no puede aprobar nada); el banner no ejecuta nada.
    - ``Banner.Dismissed``: ``Esc`` cuando ``dismissible=True`` (avisos que
      se cierran; una aprobacion pendiente no se descarta por accidente).

    API publica: ``Banner(level, title, *, body="", actions=(), counter="",
    dismissible=False)`` con ``level`` en {"info", "warn", "error"}
    (desconocido = warn); ``set_title``, ``set_body``, ``set_actions``,
    ``set_counter`` y ``trigger(identifier)`` para disparo programatico.

    Como lo consume una pantalla: dockearlo encima del compositor (``dock:
    bottom`` antes del compositor) cuando haya algo pendiente, escuchar
    ``ActionTriggered`` y ejecutar la accion real (con confirmacion y token
    estricto si la accion lo exige). Todo el contenido es dato inerte.
    """

    can_focus = True

    def __init__(
        self,
        level: str = "info",
        title: str = "",
        *,
        body: str = "",
        actions: list[BannerAction] | None = None,
        counter: str = "",
        dismissible: bool = False,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        self._level = level if level in _LEVEL_ICONS else "warn"
        self._title = title
        self._body = body
        self._actions: list[BannerAction] = list(actions or [])
        self._counter = counter
        self._dismissible = dismissible
        self._action_ranges: list[tuple[int, int, BannerAction]] = []
        self._action_row = 0
        self._level_class = ""

    # --- API publica ---------------------------------------------------------

    @property
    def level(self) -> str:
        """Nivel actual del banner."""
        return self._level

    @property
    def actions(self) -> tuple[BannerAction, ...]:
        """Acciones actuales."""
        return tuple(self._actions)

    def set_title(self, title: str) -> None:
        """Sustituye el titulo (dato inerte)."""
        self._title = title
        self._render_banner()

    def set_body(self, body: str) -> None:
        """Sustituye la linea de cuerpo (vacia la oculta)."""
        self._body = body
        self._render_banner()

    def set_actions(self, actions: list[BannerAction]) -> None:
        """Sustituye las acciones por teclado."""
        self._actions = list(actions)
        self._render_banner()

    def set_counter(self, counter: str) -> None:
        """Sustituye el contador derecho (p.ej. ``1 de 2``; vacio lo oculta)."""
        self._counter = counter
        self._render_banner()

    def set_level(self, level: str) -> None:
        """Cambia el nivel ("info" | "warn" | "error"; desconocido = warn)."""
        self._level = level if level in _LEVEL_ICONS else "warn"
        self._render_banner()

    def trigger(self, identifier: str) -> None:
        """Publica ``ActionTriggered`` si ``identifier`` existe (programatico)."""
        for action in self._actions:
            if action.identifier == identifier:
                self.post_message(self.ActionTriggered(action.identifier, self))
                return

    # --- Interaccion ---------------------------------------------------------

    def on_key(self, event: events.Key) -> None:
        """Teclas de accion solo con el foco en el banner; Esc cierra si se puede."""
        pressed = event.key.lower()
        if pressed == "escape" and self._dismissible:
            self.post_message(self.Dismissed(self))
            event.stop()
            event.prevent_default()
            return
        for action in self._actions:
            if pressed == action.key.lower():
                self.post_message(self.ActionTriggered(action.identifier, self))
                event.stop()
                event.prevent_default()
                return

    def on_click(self, event: events.Click) -> None:
        offset_x = self.content_region.x - self.region.x
        offset_y = self.content_region.y - self.region.y
        x = event.x - offset_x
        y = event.y - offset_y
        for start, end, action in self._action_ranges:
            if start <= x < end and y == self._action_row:
                self.post_message(self.ActionTriggered(action.identifier, self))
                event.stop()
                return
        event.stop()

    def on_resize(self, event: events.Resize) -> None:
        self._render_banner()

    def on_mount(self) -> None:
        self._render_banner()

    # --- Mensajes ------------------------------------------------------------

    @dataclass
    class ActionTriggered(Message):
        """Se disparo una accion del banner (tecla con foco o clic)."""

        identifier: str
        banner: Banner | None = None

        @property
        def control(self) -> Banner | None:
            """El banner que publico el mensaje."""
            return self.banner

    @dataclass
    class Dismissed(Message):
        """Se cerro el banner con Esc (solo si era ``dismissible``)."""

        banner: Banner | None = None

        @property
        def control(self) -> Banner | None:
            """El banner que publico el mensaje."""
            return self.banner

    # --- Render --------------------------------------------------------------

    def _render_banner(self) -> None:
        icon, style_key = _LEVEL_ICONS[self._level]
        # level-* son clases propias: se quita la anterior sin tocar las que
        # haya puesto la pantalla.
        if self._level_class:
            self.remove_class(self._level_class)
        self._level_class = f"level-{self._level}"
        self.add_class(self._level_class)
        width = max(self.size.width - 2, 10)  # padding 0 1
        counter = _inert(self._counter)
        title = _inert(self._title)
        room = width - 4 - (len(counter) + 2 if counter else 0)
        if room > 4 and len(title) > room:
            title = title[: max(room - 1, 1)].rstrip() + "…"
        head = Text(no_wrap=True, overflow="crop")
        head.append(icon, _LEVEL_STYLES[style_key])
        head.append(" ")
        head.append(title, _STYLE_TITLE)
        if counter and len(title) + 4 + len(counter) + 2 <= width:
            pad = max(width - head.cell_len - len(counter) - 2, 1)
            head.append(" " * pad)
            head.append(counter, _STYLE_COUNTER)
        content = head
        body = _inert(self._body)
        if body:
            room = width - 2
            if room > 4 and len(body) > room:
                body = body[: max(room - 1, 1)].rstrip() + "…"
            content = content.copy()
            content.append("\n")
            content.append(" " + body, _STYLE_BODY)
        self._action_ranges = []
        self._action_row = 0
        if self._actions:
            self._action_row = 2 if body else 1  # fila de acciones en contenido
            actions_line = Text(" ")
            content = content.copy()
            content.append("\n")
            for action in self._actions:
                start = actions_line.cell_len + 1  # '['
                actions_line.append("[", _STYLE_BRACKET)
                actions_line.append(_inert(action.key), _STYLE_KEY_DANGER if action.danger else _STYLE_KEY)
                actions_line.append(" ")
                actions_line.append(_inert(action.label), _STYLE_LABEL)
                actions_line.append("]", _STYLE_BRACKET)
                end = actions_line.cell_len
                self._action_ranges.append((start, end, action))
                actions_line.append(" ")
            content.append_text(actions_line)
        self.update(content)
