"""Modales compartidos de la cara Textual: diff de aprobacion, aprobacion estricta y salida."""

# pyright: reportMissingImports=false

from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Input,
    Static,
)

from nexo.approval_tokens import matches_strict_token
from nexo.terminal.approvals import PendingApproval, matches_typed_token
from nexo.terminal.widgets.diff_view import DiffView


class ApprovalDiffModal(ModalScreen):
    """Detalle inerte y desplazable; nunca decide una aprobación."""

    BINDINGS = [("escape", "cancel", "cerrar")]

    def __init__(self, item: PendingApproval) -> None:
        super().__init__()
        self._item = item

    def compose(self) -> ComposeResult:
        with Vertical(id="approval-diff-box"):
            with VerticalScroll(id="approval-diff-body"):
                yield Static(self._item.summary, markup=False)
                yield Static(self._item.risk_reason, markup=False)
                yield Static("\n".join(self._item.files), markup=False)
                yield DiffView(self._item.diff, max_lines=None)
                yield Static(self._item.egress, markup=False)
                yield Static(self._item.note, markup=False)
                yield Static(self._item.error, markup=False)
            yield Button("Cerrar (Esc)", id="approval-diff-close")

    @on(Button.Pressed, "#approval-diff-close")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ApprovalStrictModal(ModalScreen):
    """Confirmacion estricta: MUESTRA el token y EXIGE que el humano lo teclee.

    En Nexo ``confirm_strict`` es friccion deliberada, no conocimiento secreto: el
    CLI ya muestra el token; la seguridad exige el acto humano de teclearlo. Este
    modal NO autoinyecta el token: solo devuelve el comando ``/approve <id> <token>``
    cuando lo escrito coincide (via ``matches_strict_token``, misma normalizacion que
    el backend). Si no coincide, muestra un aviso y no envia nada.
    """

    BINDINGS = [("escape", "cancel", "cerrar")]

    def __init__(self, job_id: str, token: str) -> None:
        super().__init__()
        self._job_id = job_id
        self._token = token

    def compose(self) -> ComposeResult:
        with Vertical(id="strict-box"):
            yield Static("Aprobacion estricta", id="strict-title")
            yield Static(
                f"Teclea exactamente para confirmar:  {self._token}",
                id="strict-token",
                markup=False,
            )
            yield Input(placeholder="Escribe el token...", id="strict-input")
            yield Static("", id="strict-error", markup=False)

    def on_mount(self) -> None:
        self.query_one("#strict-input", Input).focus()

    @on(Input.Submitted, "#strict-input")
    def _confirm(self, event: Input.Submitted) -> None:
        typed = event.value
        # matches_strict_token: misma normalizacion (casefold + espacios) que usa el
        # backend en /approve. Nunca reconstruimos el comando con self._token: solo
        # con lo que el humano ha tecleado, y solo si coincide.
        if matches_strict_token(typed, self._token):
            self.dismiss(f"/approve {self._job_id} {typed}")
            return
        self.query_one("#strict-error", Static).update("El token no coincide. Vuelve a intentarlo.")

    def action_cancel(self) -> None:
        self.dismiss(None)


class BridgeApprovalStrictModal(ApprovalStrictModal):
    """Devuelve solo lo tecleado; la decision bridge se construye en el caller."""

    def __init__(self, item: PendingApproval) -> None:
        super().__init__(item.job_id or item.inbox_id, item.confirmation_token)
        self._item = item

    @on(Input.Submitted, "#strict-input")
    def _confirm(self, event: Input.Submitted) -> None:
        typed = event.value
        if matches_typed_token(self._item, typed):
            self.dismiss(typed)
            return
        self.query_one("#strict-error", Static).update("El token no coincide.")


class ConfirmExitModal(ModalScreen):
    """Confirma la salida cuando hay un turno en vuelo.

    El turno corre en un hilo no-daemon: si sigue trabajando, el proceso espera
    su final aunque la UI se cierre. El modal lo dice para que salir sea una
    decision informada, no un accidente.
    """

    BINDINGS = [("escape", "cancel", "cerrar")]

    def compose(self) -> ComposeResult:
        with Vertical(id="exit-box"):
            yield Static("Hay un turno en curso", id="exit-title")
            yield Static(
                "Si sales ahora, el proceso esperara a que el turno termine en segundo plano.",
                id="exit-detail",
                markup=False,
            )
            with Horizontal(id="exit-buttons"):
                yield Button("Salir igualmente", id="exit-yes", variant="error")
                yield Button("Seguir aqui", id="exit-no", variant="primary")

    @on(Button.Pressed, "#exit-yes")
    def _confirm(self, event: Button.Pressed) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#exit-no")
    def _stay(self, event: Button.Pressed) -> None:
        self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)
