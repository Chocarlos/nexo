"""Conversation picker and typed lifecycle confirmations."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual import on
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from nexo.terminal.conversation_state import ConversationRow
from nexo.terminal.palette import registrar_comando
from nexo.terminal_theme import terminal_literal
from nexo.turn_modes import TURN_MODES

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp


CONVERSATIONS_CSS = """
    ConversationsModal, ConversationInput, ConversationModeModal { align: center middle; }
    .conversation-dialog { width: 94%; max-width: 88; height: auto; max-height: 96%; padding: 0 1;
        background: $panel; color: $text; border: round $line; }
    .conversation-dialog Static { height: auto; color: $text; }
    .conversation-dialog Horizontal { height: auto; }
    .conversation-dialog Button { width: auto; min-width: 0; height: 1; min-height: 1;
        border: none; padding: 0 1; color: $text; background: $panel2; }
    .conversation-dialog Button:focus { color: $bg; background: $accent; }
    .conversation-dialog OptionList { height: 1fr; min-height: 4; max-height: 12; color: $text; background: $main; }
    .conversation-dialog OptionList > .option-list--option-highlighted { color: $text; background: $accw; }
    #conversation-picker { height: 90%; }
    #conversation-notice { color: $muted; }
    #conversation-details { max-height: 2; }
    """


class ConversationList(OptionList):
    def update_rows(self, rows: list[ConversationRow], locked: dict[str, str]) -> None:
        old = self.selected
        self.clear_options()
        for row in rows:
            status = "bloqueada" if row.id in locked else row.status
            parts = (row.title, status, row.updated[:10])
            self.add_option(Option(Text(terminal_literal(" · ".join(part for part in parts if part))), id=row.id))
        if rows:
            self.highlighted = next((index for index, row in enumerate(rows) if row.id == old), 0)

    @property
    def selected(self) -> str | None:
        return (
            self.get_option_at_index(self.highlighted).id
            if self.highlighted is not None and self.option_count
            else None
        )


class ConversationInput(ModalScreen[str | None]):
    BINDINGS = [("escape", "cancel", "Cancelar")]

    def __init__(self, title: str, detail: str, *, token: str | None = None, value: str = "") -> None:
        super().__init__()
        self.heading = title
        self.detail = detail
        self.token = token
        self.initial_value = terminal_literal(value)

    def compose(self) -> ComposeResult:
        with Vertical(classes="conversation-dialog"):
            yield Static(self.heading, markup=False)
            yield Static(terminal_literal(self.detail), markup=False)
            yield Input(self.initial_value, id="conversation-confirm-text")
            yield Button("Cancelar", id="conversation-confirm-cancel")
            yield Button("Confirmar", id="conversation-confirm-submit", disabled=self.token is not None)

    def on_mount(self) -> None:
        self.query_one("#conversation-confirm-text").focus()

    @on(Input.Changed)
    def verify(self, event: Input.Changed) -> None:
        if self.token is not None:
            self.query_one("#conversation-confirm-submit", Button).disabled = event.value != self.token

    @on(Input.Submitted)
    @on(Button.Pressed, "#conversation-confirm-submit")
    def accept(self) -> None:
        value = self.query_one(Input).value
        if value.strip() and (self.token is None or value == self.token):
            self.dismiss(value)

    @on(Button.Pressed, "#conversation-confirm-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ConversationsModal(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "dismiss_picker", "Cerrar"),
        Binding("ctrl+n", "create", "Nueva", priority=True),
        Binding("f2", "rename", "Renombrar", priority=True),
        Binding("delete", "archive_restore", "Archivar / restaurar"),
        Binding("shift+delete", "delete", "Borrar", priority=True),
        Binding("tab", "toggle_archive", "Activas / archivadas"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.archived = False

    @property
    def host(self) -> TerminalFaceApp:
        return cast("TerminalFaceApp", self.app)

    def compose(self) -> ComposeResult:
        with Vertical(classes="conversation-dialog", id="conversation-picker"):
            yield Static("Conversaciones", markup=False)
            with Horizontal():
                yield Button("Activas", id="conversation-active")
                yield Button("Archivadas", id="conversation-archived")
                yield Button("Nueva", id="conversation-create")
                yield Button("Actualizar", id="conversation-refresh")
            yield Input(placeholder="Buscar por titulo", id="conversation-search")
            yield ConversationList(id="conversation-list", markup=False)
            yield Static("", id="conversation-notice", markup=False)
            yield Static("", id="conversation-details", markup=False)
            with Horizontal():
                yield Button("Abrir", id="conversation-open")
                yield Button("Renombrar", id="conversation-rename")
                yield Button("Archivar", id="conversation-archive")
                yield Button("Borrar", id="conversation-delete")

    def on_mount(self) -> None:
        self.query_one(ConversationList).focus()
        self.refresh_rows()
        self.host.conversations.refresh()

    def refresh_rows(self) -> None:
        if not self.is_mounted or not self.query("#conversation-list"):
            return
        state = self.host.conversations
        search = self.query_one("#conversation-search", Input).value.casefold()
        rows = [
            row
            for row in state.rows.values()
            if state.catalog_ready and row.archived == self.archived and search in row.title.casefold()
        ]
        self.query_one(ConversationList).update_rows(rows, state.locked)
        notice = state.error or ("Consultando..." if state.pending else "")
        if not notice and not rows:
            notice = "Sin coincidencias" if search else "No hay conversaciones en esta lista"
        elif not notice:
            notice = f"{len(rows)} conversaciones"
        self.query_one("#conversation-notice", Static).update(notice)
        self.refresh_details()

    @on(OptionList.OptionHighlighted)
    def refresh_details(self) -> None:
        row = self.selected_row()
        state = self.host.conversations
        locked = state.locked.get(row.id, "") if row else ""
        summary = ""
        if row:
            summary = " · ".join(value for value in (row.model, row.status, row.updated) if value)
        self.query_one("#conversation-details", Static).update(terminal_literal(locked or summary))
        idle = state.catalog_ready and not state.pending and not self.host._busy
        self.query_one("#conversation-open", Button).disabled = not (idle and row and not self.archived)
        for selector in ("#conversation-rename", "#conversation-archive", "#conversation-delete"):
            self.query_one(selector, Button).disabled = not (idle and row and not locked)
        self.query_one("#conversation-create", Button).disabled = not idle
        self.query_one("#conversation-archive", Button).label = "Restaurar" if self.archived else "Archivar"

    def selected_row(self) -> ConversationRow | None:
        selected = self.query_one(ConversationList).selected
        return self.host.conversations.rows.get(selected) if selected else None

    @on(Input.Changed, "#conversation-search")
    def search(self) -> None:
        self.refresh_rows()

    @on(Button.Pressed, "#conversation-active")
    @on(Button.Pressed, "#conversation-archived")
    def select_tab(self, event: Button.Pressed) -> None:
        self.archived = event.button.id == "conversation-archived"
        self.refresh_rows()
        self.query_one(ConversationList).focus()

    def action_toggle_archive(self) -> None:
        if not isinstance(self.focused, ConversationList):
            raise SkipAction
        self.archived = not self.archived
        self.refresh_rows()

    @on(Button.Pressed, "#conversation-refresh")
    def refresh_catalog(self) -> None:
        self.host.conversations.refresh()

    @on(Button.Pressed, "#conversation-open")
    @on(OptionList.OptionSelected)
    def action_open(self) -> None:
        row = self.selected_row()
        if row is not None and not row.archived:
            self.host.conversations.open(row.id)

    @on(Button.Pressed, "#conversation-create")
    def action_create(self) -> None:
        self.host.conversations.create()

    @on(Button.Pressed, "#conversation-rename")
    def action_rename(self) -> None:
        row = self.selected_row()
        state = self.host.conversations
        if row is not None and not self.query_one("#conversation-rename", Button).disabled:
            self.app.push_screen(
                ConversationInput("Renombrar conversacion", "Escribe el titulo nuevo.", value=row.title),
                lambda value: state.rename(row, value) if value is not None else None,
            )

    @on(Button.Pressed, "#conversation-archive")
    def action_archive_restore(self) -> None:
        row = self.selected_row()
        state = self.host.conversations
        if row is None or self.query_one("#conversation-archive", Button).disabled:
            return
        action = "restaurar" if row.archived else "archivar"
        effect = (
            "Volvera a la lista de activas."
            if row.archived
            else "Saldra de la lista de activas. Conserva el historial."
        )
        token = f"{action} {row.id}"
        change = state.restore if row.archived else state.archive
        self.app.push_screen(
            ConversationInput(action.capitalize(), f"{effect} Escribe {token}", token=token),
            lambda value: change(row) if value == token else None,
        )

    @on(Button.Pressed, "#conversation-delete")
    def action_delete(self) -> None:
        row = self.selected_row()
        state = self.host.conversations
        if row is not None and not self.query_one("#conversation-delete", Button).disabled:
            token = f"borrar {row.id}"
            self.app.push_screen(
                ConversationInput(
                    "Borrar conversacion",
                    f"Se perderan su historial, adjuntos y datos de trabajo. Escribe {token}",
                    token=token,
                ),
                lambda value: state.delete(row, value) if value is not None else None,
            )

    def action_dismiss_picker(self) -> None:
        self.dismiss()


class ConversationModeModal(ModalScreen[str | None]):
    BINDINGS = [("escape", "cancel", "Cancelar")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="conversation-dialog"):
            yield Static("Modo de respuesta", markup=False)
            yield OptionList(*(Option(mode, id=mode) for mode in ("auto", *TURN_MODES)), markup=False)

    @on(OptionList.OptionSelected)
    def select_mode(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)

    def action_cancel(self) -> None:
        self.dismiss(None)


registrar_comando(
    "conversaciones", "Conversaciones", "Buscar y gestionar conversaciones", lambda app: app.action_sessions()
)
