"""Mensaje del asistente renderizado como Markdown seguro (F2/F3).

El texto del modelo NO pasa por el markup de Rich/Textual: los corchetes se
ven tal cual. Se parsea con markdown-it (mismo motor que el widget Markdown
de Textual, html deshabilitado) y se pinta con renderables Rich construidos
solo con tokens del tema. ``update_text`` acepta Markdown incompleto
(streaming) repetidamente: cada llamada re-parsea y sustituye el renderable
en un unico refresh, sin montar ni desmontar widgets.
"""

from __future__ import annotations

from markdown_it import MarkdownIt
from markdown_it.token import Token
from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual.widgets import Static

from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal_theme import terminal_literal

# html=False: el HTML crudo del modelo se muestra literal, nunca se interpreta.
# gfm-like = commonmark + tablas + tachado + listas de tareas (igual que el
# Markdown nativo de Textual). validateLink de markdown-it rechaza ademas los
# esquemas peligrosos (javascript:, vbscript:) y los deja como texto literal;
# esa garantia esta fijada por tests/test_terminal_kit_markdown.py.
_PARSER = MarkdownIt("gfm-like", {"html": False}).enable("table")

_STYLE_LINK = Style(color=_FACE_THEME.accent, underline=True)
_STYLE_CODE_INLINE = Style(color=_FACE_THEME.text, bgcolor=_FACE_THEME.panel3)
_STYLE_FENCE_TITLE = Style(color=_FACE_THEME.dim)
_STYLE_FENCE_BORDER = Style(color=_FACE_THEME.line2)
_STYLE_FENCE_BG = Style(bgcolor=_FACE_THEME.panel2)
_STYLE_QUOTE = Style(color=_FACE_THEME.line2)
_STYLE_RULE = Style(color=_FACE_THEME.line)
_STYLE_TABLE_HEADER = Style(bold=True, color=_FACE_THEME.text)
_STYLE_TABLE_BORDER = Style(color=_FACE_THEME.line2)

_INLINE_OPEN_STYLES = {
    "strong_open": Style(bold=True),
    "em_open": Style(italic=True),
    "s_open": Style(strike=True),
    "link_open": _STYLE_LINK,
}


def _merge(stack: list[Style]) -> Style | None:
    merged: Style | None = None
    for style in reversed(stack):
        merged = style if merged is None else merged + style
    return merged


def _render_inline(children: list[Token]) -> Text:
    """Tokens inline (text/strong/em/code/link) a un ``Text`` sin markup."""
    text = Text()
    style_stack: list[Style] = []
    for child in children:
        token_type = child.type
        if token_type == "code_inline":
            text.append(terminal_literal(child.content), _STYLE_CODE_INLINE)
        elif token_type in {"softbreak", "hardbreak"}:
            text.append("\n", _merge(style_stack))
        elif token_type in _INLINE_OPEN_STYLES:
            style_stack.append(_INLINE_OPEN_STYLES[token_type])
        elif token_type.endswith("_close"):
            if style_stack:
                style_stack.pop()
        elif child.content:
            # text, html_inline escapado, alt de imagen: literal, sin interpretar.
            text.append(terminal_literal(child.content), _merge(style_stack))
    return text


def _fence(info: str, code: str) -> RenderableType:
    """Bloque de codigo: Syntax + cabecera '<lenguaje> · y copiar' en dim."""
    lang = terminal_literal(info.strip().split()[0]) if info.strip() else ""
    body_code = terminal_literal(code.rstrip("\n"))
    body: RenderableType = Text(body_code)
    if lang:
        try:
            body = Syntax(body_code, lang, theme="github-dark", word_wrap=True)
        except Exception:
            body = Text(body_code)
    return Panel(
        body,
        title=Text(f"{lang or 'texto'} · y copiar", style=_STYLE_FENCE_TITLE),
        border_style=_STYLE_FENCE_BORDER,
        style=_STYLE_FENCE_BG,
        box=box.ROUNDED,
        padding=(0, 1),
    )


def _render_table(tokens: list[Token], start: int) -> tuple[Table, int]:
    """Consume una tabla GFM desde ``start`` hasta su ``table_close``."""
    table = Table(
        header_style=_STYLE_TABLE_HEADER,
        border_style=_STYLE_TABLE_BORDER,
        box=box.MINIMAL,
        padding=(0, 1),
    )
    header: list[Text] = []
    rows: list[list[Text]] = []
    current: list[Text] = []
    in_head = False
    pos = start
    while pos < len(tokens):
        token = tokens[pos]
        token_type = token.type
        if token_type == "table_close":
            pos += 1
            break
        if token_type == "thead_open":
            in_head = True
        elif token_type == "thead_close":
            in_head = False
        elif token_type == "tr_close":
            if in_head:
                header = current
            elif current:
                rows.append(current)
            current = []
        elif token_type in {"th_open", "td_open"}:
            pos += 1
            current.append(_consume_inline(tokens, pos))
            continue
        pos += 1
    columns = max([len(header)] + [len(row) for row in rows]) if header or rows else 0
    for index in range(columns):
        table.add_column(header[index] if index < len(header) else Text(""))
    for row in rows:
        padded = row + [Text("") for _ in range(columns - len(row))]
        table.add_row(*padded)
    return table, pos


def _consume_inline(tokens: list[Token], pos: int) -> Text:
    """Inline desde ``pos`` hasta el cierre de celda/parrafo/encabezado."""
    parts = Text()
    while pos < len(tokens):
        token = tokens[pos]
        if token.type in {"paragraph_close", "heading_close", "th_close", "td_close"}:
            return parts
        if token.type == "inline":
            parts.append_text(_render_inline(token.children or []))
        pos += 1
    return parts


def _render_markdown(text: str) -> RenderableType:
    """Markdown del asistente a renderables Rich; ante fallo, texto literal."""
    try:
        blocks = _walk_blocks(_PARSER.parse(text))
    except Exception:
        return Text(terminal_literal(text))
    return Group(*blocks) if blocks else Text("")


def _walk_blocks(tokens: list[Token]) -> list[RenderableType]:
    """Recorrido plano de tokens de bloque con estado de listas y citas."""
    blocks: list[RenderableType] = []
    depth = 0
    # Contador por nivel de lista: 0 = vinetas, n = siguiente numero ordenado.
    counters: list[int] = []
    indent = ""
    in_quote = False
    was_item = False
    pos = 0

    def add(block: RenderableType, *, item: bool = False) -> None:
        """Anade bloque; los items consecutivos de lista van pegados."""
        nonlocal was_item
        if blocks and not (item and was_item):
            blocks.append(Text(""))
        blocks.append(block)
        was_item = item

    while pos < len(tokens):
        token = tokens[pos]
        token_type = token.type
        if token_type in {"bullet_list_open", "ordered_list_open"}:
            depth += 1
            start = token.attrGet("start")
            if token_type == "ordered_list_open":
                counters.append(int(start) if start else 1)
            else:
                counters.append(0)
            pos += 1
        elif token_type in {"bullet_list_close", "ordered_list_close"}:
            depth = max(depth - 1, 0)
            if counters:
                counters.pop()
            was_item = False  # listas distintas se separan entre si
            pos += 1
        elif token_type == "list_item_open":
            if counters and counters[-1]:
                indent = "  " * max(depth - 1, 0) + f"{counters[-1]}. "
                counters[-1] += 1
            else:
                indent = "  " * max(depth - 1, 0) + "- "
            pos += 1
        elif token_type == "list_item_close":
            indent = ""
            pos += 1
        elif token_type in {"paragraph_open", "heading_open"}:
            content = _consume_inline(tokens, pos + 1)
            if content.plain:
                if token_type == "heading_open":
                    content.stylize(Style(bold=True))
                prefix = indent
                if in_quote:
                    prefix = "│ " + indent
                if prefix:
                    add(Text.assemble(prefix, content), item=bool(indent))
                else:
                    add(content, item=bool(indent))
            # Avanza hasta despues del cierre consumido por _consume_inline.
            while pos < len(tokens) and tokens[pos].type not in {
                "paragraph_close",
                "heading_close",
            }:
                pos += 1
            pos += 1
            # Parrafos siguientes dentro del mismo item quedan alineados.
            if indent:
                indent = " " * len(indent)
        elif token_type == "fence":
            add(_fence(token.info, token.content))
            pos += 1
        elif token_type == "code_block":
            add(_fence("", token.content))
            pos += 1
        elif token_type == "hr":
            add(Text("─" * 24, style=_STYLE_RULE))
            pos += 1
        elif token_type == "blockquote_open":
            in_quote = True
            pos += 1
        elif token_type == "blockquote_close":
            in_quote = False
            pos += 1
        elif token_type == "table_open":
            table, pos = _render_table(tokens, pos + 1)
            add(table)
        else:
            pos += 1
    return blocks


class MarkdownMessage(Static):
    """Mensaje del asistente con Markdown seguro y tolerante al streaming.

    API pública:

    - ``MarkdownMessage(texto="", *, id=..., classes=...)``: se monta una
      instancia por mensaje del asistente (el render se difiere a ``on_mount``).
    - ``update_text(texto)``: sustituye el contenido; pensado para llamarse
      una vez por delta de streaming (parciales repetidos e incompletos OK,
      nunca lanza). No publica mensajes: la pantalla no necesita escucharlo.
    - ``text``: último texto recibido.

    Cómo lo consume una pantalla: ``yield MarkdownMessage(id="respuesta")`` y,
      en el manejador del stream, ``query_one("#respuesta",
      MarkdownMessage).update_text(acumulado)``. El contenido del modelo se
      pinta inerte (sin markup de Rich, HTML crudo literal, enlaces como
      texto): nunca abre nada ni ejecuta código.
    """

    def __init__(
        self,
        text: str = "",
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", markup=False, name=name, id=id, classes=classes)
        # El render se difiere a on_mount: Static.update fuera de una app
        # activa (constructor pre-mount) no puede visualizar el renderable.
        self._text = str(text or "")

    @property
    def text(self) -> str:
        """Ultimo texto recibido (posiblemente un parcial de streaming)."""
        return self._text

    def on_mount(self) -> None:
        self._aplicar_markdown()

    def update_text(self, text: str) -> None:
        """Re-renderiza con un parcial nuevo; sin montar widgets ni lanzar."""
        text = str(text or "")
        if text == self._text:
            return
        self._text = text
        if self.is_mounted:
            self._aplicar_markdown()

    def _aplicar_markdown(self) -> None:
        """Sustituye el renderable; llamado montado (update pre-app lanza)."""
        try:
            self.update(_render_markdown(self._text))
        except Exception:
            self.update(Text(terminal_literal(self._text)))
