"""Present the decision offered by the leased bridge after an interruption."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from nexo.bridge import protocol
from nexo.bridge.protocol import REQ_RECOVERY_DECIDE
from nexo.terminal.screens.conversations import ConversationsModal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp
    from nexo.terminal.bridge_client import TerminalBridgeClient


class RecoveryPrompt(ModalScreen[None]):
    """Keep the checkpoint pending until the user makes an explicit choice."""

    BINDINGS = [("escape", "leave", "volver")]
    AUTO_FOCUS = "#recovery-later"
    DEFAULT_CSS = """
    RecoveryPrompt { align: center middle; }
    RecoveryPrompt #recovery-box {
        width: 58; max-width: 100%; height: auto;
        border: round $accent; background: $panel; padding: 1 2;
    }
    RecoveryPrompt #recovery-actions { height: 3; margin-top: 1; }
    RecoveryPrompt Button { width: 1fr; min-width: 10; }
    """

    def __init__(self, bridge: TerminalBridgeClient, scope: str, operation_id: str) -> None:
        super().__init__()
        self._bridge = bridge
        self._scope = scope
        self._operation_id = operation_id
        self._request_id = ""
        self._status = Static(id="recovery-status", markup=False)
        self._later_button = Button("Mas tarde", id="recovery-later")
        self._resume_button = Button("Reanudar", id="recovery-resume", variant="primary")
        self._discard_button = Button("Descartar", id="recovery-discard", variant="error")
        self._paint_offer()

    @property
    def _can_resume(self) -> bool:
        return self._operation_id.startswith("recovery:checkpoint:choose:")

    def compose(self) -> ComposeResult:
        with Vertical(id="recovery-box"):
            yield Static("Trabajo interrumpido", markup=False)
            yield self._status
            with Horizontal(id="recovery-actions"):
                yield self._later_button
                yield self._resume_button
                yield self._discard_button

    def _paint_offer(self) -> None:
        self._resume_button.disabled = not self._can_resume
        self._discard_button.disabled = False
        self._later_button.label = "Mas tarde"
        status = (
            "Puedes reanudar el trabajo o descartar su punto de recuperacion."
            if self._can_resume
            else "El trabajo no se puede reanudar con seguridad. Puedes descartar su punto de recuperacion."
        )
        self._status.update(status)

    @on(Button.Pressed, "#recovery-resume")
    def _resume(self) -> None:
        if self._can_resume:
            self._decide("resume")

    @on(Button.Pressed, "#recovery-discard")
    def _discard(self) -> None:
        self._decide("discard")

    def _decide(self, decision: Literal["resume", "discard"]) -> None:
        if self._request_id:
            return
        try:
            if self._bridge.active_conversation_id != self._scope:
                self.dismiss()
                return
            self._request_id = self._bridge.send(
                REQ_RECOVERY_DECIDE,
                conversation_id=self._scope,
                operation_id=self._operation_id,
                decision=decision,
            )
        except (RuntimeError, ValueError) as exc:
            self.notify(str(exc), severity="error")
            return
        self._resume_button.disabled = True
        self._discard_button.disabled = True
        self._later_button.label = "Detener"
        self._status.update("Procesando decision...")

    @on(Button.Pressed, "#recovery-later")
    def action_leave(self) -> None:
        if not self._request_id:
            self.dismiss()
            return
        try:
            self._bridge.send(protocol.REQ_CANCEL, conversation_id=self._scope, turn_id=self._operation_id)
        except (RuntimeError, ValueError) as exc:
            self.notify(str(exc), severity="error")

    def receive(self, event: dict[str, Any], offer: str | None) -> None:
        if event.get("conversation_id") != self._scope:
            return
        if offer is not None:
            self._operation_id = offer
            self._request_id = ""
            self._paint_offer()
        elif self._request_id and event.get("id") == self._request_id and event.get("type") == protocol.EVT_BUSY:
            self._request_id = ""
            self._paint_offer()
        elif (
            self._request_id
            and event.get("type") == protocol.EVT_RUNTIME_STATUS
            and event.get("operation_id") == self._operation_id
        ):
            if event.get("status") == protocol.RUNTIME_INTERRUPTED:
                self._request_id = ""
                self._paint_offer()
            elif event.get("status") in {
                protocol.RUNTIME_IDLE,
                protocol.RUNTIME_FAILED,
                protocol.RUNTIME_AWAITING_APPROVAL,
            }:
                self.dismiss()
        elif (
            self._request_id
            and event.get("type") == protocol.EVT_ERROR
            and event.get("id") == self._request_id
            and not event.get("operation_id")
        ):
            self.dismiss()


def route_recovery_event(app: TerminalFaceApp, event: dict[str, Any]) -> None:
    """Ignore generic interruption reports; only a checkpoint grant offers a choice."""
    if not app.screen_stack:
        return
    operation_id = event.get("operation_id")
    offer = (
        operation_id
        if event.get("type") == protocol.EVT_RUNTIME_STATUS
        and event.get("status") == protocol.RUNTIME_INTERRUPTED
        and event.get("recovery") is True
        and isinstance(operation_id, str)
        and operation_id.startswith(("recovery:checkpoint:choose:", "recovery:checkpoint:discard:"))
        else None
    )
    if isinstance(app.screen, RecoveryPrompt):
        app.screen.receive(event, offer)
    elif (
        offer is not None
        and app.bridge_mode
        and isinstance(scope := event.get("conversation_id"), str)
        and app.conversations.accepts_recovery(scope)
    ):
        if isinstance(app.screen, ConversationsModal):
            app.screen.dismiss()
        app.push_screen(RecoveryPrompt(app._bridge, scope, offer))
