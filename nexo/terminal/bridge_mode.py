"""Turnos de la cara Textual por el bridge (ADR-0004).

Mixin de ``TerminalFaceApp``: el turno viaja como request ``chat`` al bridge
in-process y la UI se alimenta de los mismos eventos que el renderer de Desktop
(``turn.start``, ``phase``, ``token``, ``draft.reset``, ``message``,
``turn.end``). El bridge serializa los turnos de la conversacion, de modo que el
watchdog solo avisa: nunca libera la cara para lanzar un segundo turno.
"""

from __future__ import annotations

import logging
from typing import Any

from textual.message import Message

import nexo.bridge.protocol as protocol
from nexo.terminal.attachments import AttachmentController

LOGGER = logging.getLogger(__name__)


class TerminalBridgeEvent(Message):
    """Evento del bridge reenviado al hilo de la UI (``post_message`` es thread-safe)."""

    def __init__(self, event: dict[str, Any]) -> None:
        super().__init__()
        self.event = event


class BridgeTurnsMixin:
    """Turnos de la TUI por el bridge. Lo usa ``TerminalFaceApp``."""

    _bridge: Any
    _bridge_turn_id: str
    _bridge_final_text: str
    _bridge_chat_pending: bool
    _bridge_draft_seq: int

    def _init_bridge_state(self, bridge: Any) -> None:
        self._bridge = bridge
        self._bridge_turn_id = ""
        self._bridge_final_text = ""
        self._bridge_draft_seq = 0
        self._bridge_chat_pending = False
        self._attachment_send: tuple[str, AttachmentController, tuple[str, ...]] | None = None
        self._init_bridge_approvals()  # type: ignore[attr-defined]

    @property
    def bridge_mode(self) -> bool:
        return self._bridge is not None

    def _start_bridge(self) -> None:
        self._bridge.set_event_sink(self._post_bridge_event)
        self._bridge.start()

    def _post_bridge_event(self, event: dict[str, Any]) -> None:
        # Hilo del bridge: solo reenvio.
        self.post_message(TerminalBridgeEvent(event))  # type: ignore[attr-defined]

    # -- envio -------------------------------------------------------------

    def _bridge_send_chat(self, text: str) -> None:
        self._bridge_turn_id = ""
        self._bridge_final_text = ""
        self._bridge_draft_seq = 0
        self._bridge_chat_pending = True
        self._attachment_send = None
        try:
            if text.startswith("/"):
                self._bridge.chat(text)
                return
            batch = self.shell.chat.controls.attachments  # type: ignore[attr-defined]
            ids = tuple(batch.attachment_ids())
            if ids:
                request_id = self._bridge.chat(text, attachment_ids=ids)
                self._attachment_send = (request_id, batch, ids)
            else:
                self._bridge.chat(text)
        except Exception as exc:  # noqa: BLE001 - el turno se cierra con un error visible
            self._bridge_chat_pending = False
            self._show_response(f"[error] {type(exc).__name__}: {exc}")  # type: ignore[attr-defined]

    def _bridge_cancel(self) -> bool:
        """Pide al bridge cancelar el turno en vuelo; ``False`` si el request no salio."""
        try:
            self._bridge.cancel(self._bridge_turn_id)
        except Exception as exc:  # noqa: BLE001
            self.notify(f"no se pudo detener: {exc}", severity="error", timeout=5)  # type: ignore[attr-defined]
            return False
        self.notify("deteniendo el turno...", timeout=3)  # type: ignore[attr-defined]
        return True

    # -- eventos -------------------------------------------------------------

    def on_terminal_bridge_event(self, message: TerminalBridgeEvent) -> None:
        event = message.event
        bridge = getattr(self, "_bridge", None)
        event_cid = event.get("conversation_id")
        if bridge is not None and event_cid:
            try:
                if event_cid != bridge.active_conversation_id:
                    return
            except RuntimeError:
                return
        etype = str(event.get("type", "") or "")
        if self._handle_bridge_approval_event(event):  # type: ignore[attr-defined]
            return
        turn_id = str(event.get("turn_id", "") or "")
        if self._attachment_send is not None and event.get("id") == self._attachment_send[0]:
            _, batch, ids = self._attachment_send
            if etype == protocol.EVT_ACK:
                self._attachment_send = None
                batch.discard_sent(ids)
                self.shell.chat.controls.refresh_chips()  # type: ignore[attr-defined]
                return
            if etype in {protocol.EVT_BUSY, protocol.EVT_ERROR}:
                self._attachment_send = None
        if etype == protocol.EVT_TURN_START:
            self._bridge_turn_id = turn_id
            self._bridge_chat_pending = False
            self.shell.chat.begin_trace(turn_id)  # type: ignore[attr-defined]
            return
        if etype == protocol.EVT_BUSY:
            if self._bridge_chat_pending:
                # El bridge rechazo el chat (la conversacion seguia ocupada): el
                # eco del usuario ya esta en el scrollback; cerrar el turno local
                # para no dejar la cara ocupada para siempre con un turno que el
                # bridge nunca arranco.
                self._bridge_chat_pending = False
                self._show_response("[error] la conversacion esta ocupada; intentalo de nuevo")  # type: ignore[attr-defined]
                return
            self.notify("la conversacion tiene un turno en curso", severity="warning", timeout=4)  # type: ignore[attr-defined]
            return
        if etype == protocol.EVT_ERROR:
            self._bridge_error(turn_id, str(event.get("message", "") or "error del bridge"))
            return
        if not self._bridge_turn_id or turn_id != self._bridge_turn_id:
            return  # evento tardio o de otro turno
        if etype in (protocol.EVT_TOKEN, protocol.EVT_DRAFT_RESET):
            sequence = event.get("draft_seq", self._bridge_draft_seq + (etype == protocol.EVT_DRAFT_RESET))
            if type(sequence) is not int or sequence < self._bridge_draft_seq or self._bridge_final_text:
                return
            if sequence > self._bridge_draft_seq:
                self._bridge_draft_seq = sequence
                self._reset_draft(keep_widget=True)  # type: ignore[attr-defined]
            if etype == protocol.EVT_TOKEN:
                self._bridge_append_token(str(event.get("text", "") or ""))
        elif etype == protocol.EVT_TOOL_RESULT:
            self.shell.chat.record_tool(event)  # type: ignore[attr-defined]
        elif etype == protocol.EVT_TURN_OUTCOME:
            self.shell.chat.record_outcome(event)  # type: ignore[attr-defined]
        elif etype == protocol.EVT_PHASE:
            self.shell.chat.record_phase(event)  # type: ignore[attr-defined]
            self._on_progress_ui(  # type: ignore[attr-defined]
                str(event.get("stage", "") or ""),
                str(event.get("message", "") or ""),
                event["iteration"] if type(event.get("iteration")) is int else 0,
            )
        elif etype == protocol.EVT_MESSAGE:
            self._bridge_final_text = str(event.get("text", "") or "")
        elif etype == protocol.EVT_TURN_END:
            self._bridge_finish_turn(str(event.get("status", "") or ""))

    def _bridge_append_token(self, text: str) -> None:
        if not text or not self._busy:  # type: ignore[attr-defined]
            return
        with self._tokens_lock:  # type: ignore[attr-defined]
            self._pending_tokens.append(text)  # type: ignore[attr-defined]
            if self._flush_scheduled:  # type: ignore[attr-defined]
                return
            self._flush_scheduled = True  # type: ignore[attr-defined]
        self.set_timer(0.03, self._flush_draft)  # type: ignore[attr-defined]

    def _bridge_finish_turn(self, status: str) -> None:
        if not self._busy:  # type: ignore[attr-defined]
            return
        self.shell.chat.end_trace(status)  # type: ignore[attr-defined]
        text = self._bridge_final_text
        if status == protocol.TURN_CANCELLED:
            self._flush_draft()  # type: ignore[attr-defined]
            text = text or self._draft_text.strip()  # type: ignore[attr-defined]
            text = f"{text}\n\n(turno detenido)" if text else "(turno detenido)"
        if status == protocol.TURN_ERROR and not text:
            text = "[error] El turno termino sin respuesta"
        self._bridge_turn_id = ""
        self._bridge_final_text = ""
        self._bridge_draft_seq = 0
        self._bridge_chat_pending = False
        self._show_response(text)  # type: ignore[attr-defined]

    def _bridge_error(self, turn_id: str, text: str) -> None:
        if self._busy and self._bridge_chat_pending and not self._bridge_turn_id and not turn_id:  # type: ignore[attr-defined]
            # El chat fue rechazado antes de empezar: cerrar el turno local.
            self._bridge_chat_pending = False
            self._show_response(f"[error] {text}")  # type: ignore[attr-defined]
            return
        if turn_id and turn_id == self._bridge_turn_id:
            self._bridge_final_text = f"[error] {text}"
        self.notify(text, severity="error", timeout=6)  # type: ignore[attr-defined]
