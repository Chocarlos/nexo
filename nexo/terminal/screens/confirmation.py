"""Confirmacion reutilizable de acciones destructivas."""

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from nexo.terminal_theme import terminal_literal


class ConfirmActionModal(ModalScreen[bool]):
    """El llamador describe la perdida y solo actua si el resultado es True."""

    BINDINGS = [("escape", "cancel", "Cancelar")]

    def __init__(self, title: str, consequence: str) -> None:
        super().__init__()
        self.heading = terminal_literal(title)
        self.consequence = terminal_literal(consequence)

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-action-box"):
            yield Static(self.heading, markup=False)
            yield Static(self.consequence, markup=False)
            with Horizontal():
                yield Button("Cancelar", id="confirm-cancel")
                yield Button("Confirmar", id="confirm-accept", variant="error")

    def on_mount(self) -> None:
        self.query_one("#confirm-cancel").focus()

    @on(Button.Pressed)
    def decide(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-accept")

    def action_cancel(self) -> None:
        self.dismiss(False)
