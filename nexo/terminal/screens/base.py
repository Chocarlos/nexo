"""Contrato de las secciones persistentes del shell Textual."""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Static

from nexo.terminal_theme import terminal_literal


class TerminalSection(Vertical):
    """Una instancia por app. Textual entrega on_show/on_hide al cambiar display.

    Los eventos se entregan en el hilo UI, incluso estando oculta la seccion.
    ``event_types`` admite tipos exactos y prefijos terminados en ``*``.
    """

    section_id: ClassVar[str]
    title: ClassVar[str]
    navigation_number: ClassVar[int]
    placeholder: ClassVar[bool] = False
    event_types: ClassVar[tuple[str, ...]] = ()
    shortcuts: ClassVar[str] = "1-9 Secciones · Ctrl+K Comandos · Ctrl+B Panel · F1 Ayuda"

    def __init__(self) -> None:
        super().__init__(id=f"section-{self.section_id}", classes="terminal-section")

    def compose(self) -> ComposeResult:
        yield Static(self.title, classes="section-title", markup=False)
        yield Static("Seccion pendiente de integrar", classes="section-state", markup=False)

    def on_show(self) -> None:
        """Punto de extension para activar recursos de la vista visible."""

    def on_hide(self) -> None:
        """Punto de extension para liberar recursos ligados a la vista visible."""

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        """Consume un evento del contrato en el hilo de la UI."""

    def set_state(self, state: Literal["empty", "loading", "error", "ready"], detail: str = "") -> None:
        """Estado honesto, con texto inerte y color semantico."""
        label = {"empty": "Sin datos", "loading": "Cargando...", "error": "Error", "ready": ""}[state]
        widget = self.query_one(".section-state", Static)
        widget.update(terminal_literal(detail or label))
        widget.set_class(state == "error", "state-error")
        widget.display = state != "ready" or bool(detail)
