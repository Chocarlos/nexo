"""Inicio, with recent conversations from the shared bridge catalog."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, OptionList, Static

from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.conversations import ConversationList
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp


HOME_CSS = """
    HomeSection VerticalScroll { padding: 0 2; }
    HomeSection .section-title, HomeSection .section-state { padding: 0; }
    HomeSection OptionList { height: auto; max-height: 6; color: $text; background: $main; }
    HomeSection OptionList > .option-list--option-highlighted { color: $text; background: $accw; }
    HomeSection Horizontal { height: 1; }
    HomeSection Button { height: 1; min-height: 1; width: auto; min-width: 0; border: none; padding: 0 1;
        color: $text; background: $panel2; }
    HomeSection Button:focus { color: $bg; background: $accent; }
    HomeSection .home-label { height: auto; color: $text; text-style: bold; margin-top: 1; }
    HomeSection #home-missions { height: auto; color: $muted; }
    """


@registrar_pantalla
class HomeSection(TerminalSection):
    section_id = "home"
    title = "Inicio"
    navigation_number = 1
    shortcuts = "Enter Abrir · Ctrl+O Conversaciones · Ctrl+K Comandos"

    @property
    def host(self) -> TerminalFaceApp:
        return cast("TerminalFaceApp", self.app)

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static("Inicio", classes="section-title", markup=False)
            with Horizontal():
                yield Button("Nueva conversacion", id="home-new")
                yield Button("Ver conversaciones", id="home-sessions")
            yield Static("Conversaciones recientes", classes="home-label", markup=False)
            yield Static("", classes="section-state", markup=False)
            yield ConversationList(id="home-recents", markup=False)
            yield Static("Misiones activas", classes="home-label", markup=False)
            yield Static("Listado aun no disponible", id="home-missions", markup=False)

    def on_show(self) -> None:
        if self.is_mounted:
            self.refresh_rows()
            self.host.conversations.refresh()

    def refresh_rows(self) -> None:
        if not self.query("#home-recents"):
            return
        state = self.host.conversations
        rows = sorted(
            (row for row in state.rows.values() if not row.archived), key=lambda row: row.updated, reverse=True
        )
        recent = self.query_one(ConversationList)
        recent.update_rows(rows[:6] if state.catalog_ready else [], state.locked)
        recent.display = bool(rows) and state.catalog_ready
        self.query_one("#home-new", Button).disabled = not state.catalog_ready or state.pending
        if state.error:
            self.set_state("error", state.error)
        elif not state.catalog_ready:
            self.set_state(
                "loading" if state.pending else "empty", "Cargando..." if state.pending else "Catalogo no disponible"
            )
        elif not rows:
            self.set_state("empty", "No hay conversaciones recientes")
        else:
            self.set_state("ready")

    def show_missions(self, labels: list[str]) -> None:
        """Display the active rows once the mission catalog is connected."""
        self.query_one("#home-missions", Static).update(terminal_literal("\n".join(labels) or "Sin misiones activas"))

    @on(OptionList.OptionSelected, "#home-recents")
    def open_recent(self, event: OptionList.OptionSelected) -> None:
        if event.option_id:
            self.host.conversations.open(event.option_id)

    @on(Button.Pressed, "#home-new")
    def new_conversation(self) -> None:
        self.host.conversations.create()

    @on(Button.Pressed, "#home-sessions")
    def show_sessions(self) -> None:
        self.host.action_sessions()
