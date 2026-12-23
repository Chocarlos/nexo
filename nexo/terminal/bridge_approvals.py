"""Aprobaciones inline de la TUI alimentadas por el bridge in-process."""

# pyright: reportMissingImports=false

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from typing import Any

from textual.css.query import NoMatches

import nexo.bridge.protocol as protocol
from nexo.terminal.approvals import (
    SOURCE_JOBS,
    STATUS_PENDING,
    ApprovalError,
    ApprovalTracker,
    decision_request,
    from_event,
    list_request,
    needs_typed_token,
    open_request,
)
from nexo.terminal.screens.modals import ApprovalDiffModal, BridgeApprovalStrictModal
from nexo.terminal.widgets.approval_inline import InlineApprovalCard, supports_approval


class BridgeApprovalsMixin:
    """Estado y cableado UI de aprobaciones; todas las decisiones salen por el bridge."""

    _bridge: Any
    _busy: bool
    _approval_tracker: ApprovalTracker
    _approval_cards: dict[str, InlineApprovalCard]
    _approval_decisions: dict[str, bool]
    _approval_open_key: str
    _approval_conversation_id: str
    _approvals_available: bool
    _approval_controls_available: bool
    _approval_dock_key: str

    def _init_bridge_approvals(self) -> None:
        self._approval_tracker = ApprovalTracker()
        self._approval_cards = {}
        self._approval_decisions = {}
        self._approval_open_key = ""
        self._approval_conversation_id = ""
        self._approvals_available = False
        self._approval_controls_available = False
        self._approval_dock_key = ""
        self._approval_list_id = ""
        self._approval_inventory_invalid = False
        self._approval_finished: set[str] = set()
        self._retired_approval_turns: deque[tuple[str, str]] = deque(maxlen=128)

    def _handle_bridge_approval_event(self, event: dict[str, Any]) -> bool:
        etype = str(event.get("type", "") or "")
        conversation_id = str(event.get("conversation_id", "") or "")
        if conversation_id:
            self._approval_conversation_id = conversation_id
        if etype == protocol.EVT_APPROVAL:
            self._approvals_available = True
            live = from_event(event)
            if (live.key, live.turn_id) in self._retired_approval_turns:
                return True
            current = self._approval_tracker.get(live.key)
            if current is not None and current.turn_id and current.turn_id != live.turn_id:
                self._retired_approval_turns.append((current.key, current.turn_id))
            self._approval_tracker.apply_event(event)
            self._sync_approval_cards()
            self.notify(f"aprobacion pendiente: {event.get('summary') or 'accion pendiente'}", severity="warning")  # type: ignore[attr-defined]
            return True
        if etype == protocol.EVT_APPROVAL_LIST:
            request_id = str(event.get("id", "") or "")
            if not request_id or request_id != self._approval_list_id:
                return True
            self._approval_list_id = ""
            self._approval_tracker.resolve_request(request_id)
            raw_items = event.get("items")
            protected = frozenset(self._approval_decisions.keys() - self._approval_finished | {self._approval_open_key})
            before = {item.key: item.turn_id for item in self._approval_tracker.pending()}
            try:
                delta = self._approval_tracker.apply_list(raw_items, protected=protected)
            except ValueError as exc:
                self._approval_inventory_invalid = True
                self._sync_approval_cards()
                self.notify(str(exc), severity="error")  # type: ignore[attr-defined]
                return True
            self._approval_inventory_invalid = False
            for key in delta.removed:
                self._retired_approval_turns.append((key, before[key]))
                self._confirm_removed_approval(key)
            if not self._busy:
                self._approval_tracker.reset_sending(protected=protected)
            self._sync_approval_cards()
            self._maybe_auto_open_approval()
            return True
        if etype == protocol.EVT_APPROVAL_GET:
            request_id = str(event.get("id", "") or "")
            if request_id:
                self._approval_tracker.resolve_request(request_id)
            return True
        if etype == "approval.action.result":
            self._handle_approval_action_result(event)
            return True
        if etype == protocol.EVT_READY:
            capabilities = event.get("capabilities")
            features = capabilities.get("features") if isinstance(capabilities, Mapping) else None
            if isinstance(features, Mapping):
                self._approvals_available = bool(features.get("approvals"))
                self._approval_controls_available = bool(features.get("approval_controls"))
            self._refresh_approvals()
            return False
        if etype == protocol.EVT_RUNTIME_STATUS:
            if event.get("status") == protocol.RUNTIME_AWAITING_APPROVAL:
                self._refresh_approvals()
            return False
        if etype == protocol.EVT_TURN_END:
            if event.get("turn_id") == self._bridge_turn_id:
                self._approval_finished.update(
                    key
                    for key in self._approval_decisions
                    if (item := self._approval_tracker.get(key)) is not None and item.source == SOURCE_JOBS
                )
            self._refresh_approvals()
            return False
        if etype in {protocol.EVT_ERROR, protocol.EVT_BUSY}:
            request_id = str(event.get("id", "") or "")
            resolved = self._approval_tracker.resolve_request(request_id) if request_id else None
            if resolved is None and etype == protocol.EVT_ERROR and not request_id:
                resolved = self._job_decision_for_error(event)
            if resolved is None:
                return False
            fallback = "La conversacion esta ocupada." if etype == protocol.EVT_BUSY else "error del bridge"
            self._handle_approval_error(resolved[0], resolved[1], str(event.get("message") or fallback))
            return True
        return False

    def _job_decision_for_error(self, event: Mapping[str, Any]) -> tuple[str, str] | None:
        turn_id = str(event.get("turn_id", "") or "")
        for key, approve in self._approval_decisions.items():
            item = self._approval_tracker.get(key)
            if item is None or item.source != SOURCE_JOBS:
                continue
            owns_pending_start = self._bridge_chat_pending and (not turn_id or item.turn_id == turn_id)
            owns_live_turn = bool(turn_id and self._bridge_turn_id == turn_id)
            if owns_pending_start or owns_live_turn:
                return key, "approve" if approve else "reject"
        return None

    def _handle_approval_action_result(self, event: dict[str, Any]) -> None:
        request_id = str(event.get("id", "") or "")
        resolved = self._approval_tracker.resolve_request(request_id) if request_id else None
        if resolved is None:
            return
        key, operation = resolved
        result = event.get("result")
        if not isinstance(result, Mapping):
            self._handle_approval_error(key, operation, "approval.action.result sin resultado valido")
            return
        status = str(result.get("status", "") or "")
        if self._approval_open_key == key:
            self._approval_open_key = ""
        if (status, operation) in {("approved", "approve"), ("rejected", "reject")}:
            self._approval_tracker.remove(key)
            decision = self._approval_decisions.pop(key, None)
            if decision is not None:
                self._append_assistant(f"nexo > {'aprobado' if decision else 'rechazado'}")  # type: ignore[attr-defined]
            self._sync_approval_cards()
            self._refresh_approvals()
            return
        if operation == "open" and status in {"opened", "approval_required"}:
            self._approval_tracker.apply_open_result(key, result)
            self._sync_approval_cards()
            self._maybe_auto_open_approval()
            return
        self._handle_approval_error(key, operation, f"Resultado de aprobacion inesperado: {status or 'sin estado'}")

    def _handle_approval_error(self, key: str, operation: str, text: str) -> None:
        item = self._approval_tracker.get(key)
        if key:
            self._approval_tracker.mark_error(key, text)
        if self._approval_open_key == key:
            self._approval_open_key = ""
        self._sync_approval_cards()
        if operation in {"approve", "reject"}:
            self._approval_decisions.pop(key, None)
            if item is not None and item.source == SOURCE_JOBS and self._bridge_chat_pending:
                self._show_response(f"[error] {text}")  # type: ignore[attr-defined]
            else:
                self._append_assistant(f"nexo > [error] {text}")  # type: ignore[attr-defined]
            self._refresh_approvals()
        elif operation == "list":
            self._approval_list_id = ""
            self.notify(text, severity="error")  # type: ignore[attr-defined]

    def _confirm_removed_approval(self, key: str) -> None:
        if self._approval_open_key == key:
            self._approval_open_key = ""
        self._approval_finished.discard(key)
        decision = self._approval_decisions.pop(key, None)
        if decision is not None:
            self._append_assistant(f"nexo > {'aprobado' if decision else 'rechazado'}")  # type: ignore[attr-defined]

    def _active_approval_conversation_id(self) -> str:
        try:
            active = str(getattr(self._bridge, "active_conversation_id", "") or "")
        except Exception:  # noqa: BLE001 - el arranque aun puede no tener conversacion
            active = ""
        return active or self._approval_conversation_id

    def _refresh_approvals(self) -> None:
        if self._bridge is None or not self._approvals_available:
            return
        conversation_id = self._active_approval_conversation_id()
        if not conversation_id:
            return
        _, fields = list_request(conversation_id)
        try:
            request_id = self._bridge.send("approval.list", **fields)
        except Exception as exc:  # noqa: BLE001 - fallo visible, sin alterar pendientes conocidos
            self.notify(f"no se pudo refrescar aprobaciones: {exc}", severity="error")  # type: ignore[attr-defined]
            return
        if self._approval_list_id:
            self._approval_tracker.resolve_request(self._approval_list_id)
        self._approval_list_id = request_id
        self._approval_tracker.register_request(request_id, "", "list")

    def on_inline_approval_card_decide(self, message: InlineApprovalCard.Decide) -> None:
        if self._approval_inventory_invalid:
            return
        item = self._approval_tracker.get(message.approval_key)
        if item is None or item.status != STATUS_PENDING or not item.decidable or not supports_approval(item):
            return
        if self._busy:
            self._notify_busy()  # type: ignore[attr-defined]
            return
        if needs_typed_token(item, approve=message.approve):

            def _handle(typed: str | None) -> None:
                if typed is not None and item == self._approval_tracker.get(message.approval_key):
                    self._send_approval_decision(message.approval_key, message.approve, typed)

            self.push_screen(BridgeApprovalStrictModal(item), _handle)  # type: ignore[attr-defined]
            return
        self._send_approval_decision(message.approval_key, message.approve, "")

    def _send_approval_decision(self, key: str, approve: bool, typed_token: str) -> None:
        if self._approval_inventory_invalid:
            return
        item = self._approval_tracker.get(key)
        if item is None or item.status != STATUS_PENDING or not supports_approval(item):
            return
        if self._busy or (
            item.source == SOURCE_JOBS and item.conversation_id != self._active_approval_conversation_id()
        ):
            return
        try:
            request_type, fields = decision_request(
                item,
                approve=approve,
                typed_token=typed_token,
                active_conversation_id=self._active_approval_conversation_id(),
            )
        except ApprovalError as exc:
            self._approval_tracker.mark_error(key, str(exc))
            self._sync_approval_cards()
            return
        self._approval_tracker.mark_sending(key)
        self._approval_finished.discard(key)
        self._approval_decisions[key] = approve
        if item.source == SOURCE_JOBS:
            self._start_turn_ui()  # type: ignore[attr-defined]
            self._bridge_turn_id = ""
            self._bridge_final_text = ""
            self._bridge_chat_pending = True
        self._sync_approval_cards()
        try:
            request_id = self._send_approval_decision_request(request_type, fields)
        except Exception as exc:  # noqa: BLE001 - request no aceptado: se conserva para reintentar
            self._approval_decisions.pop(key, None)
            text = f"{type(exc).__name__}: {exc}"
            self._approval_tracker.mark_error(key, text)
            if item.source == SOURCE_JOBS:
                self._show_response(f"[error] {text}")  # type: ignore[attr-defined]
            else:
                self._append_assistant(f"nexo > [error] {text}")  # type: ignore[attr-defined]
            self._sync_approval_cards()
            return
        self._approval_tracker.register_request(request_id, key, "approve" if approve else "reject")

    def _send_approval_decision_request(self, request_type: str, fields: dict[str, Any]) -> str:
        if request_type == "approve":
            return self._bridge.send("approve", **fields)
        if request_type == "reject":
            return self._bridge.send("reject", **fields)
        if request_type == "approval.action":
            return self._bridge.send("approval.action", **fields)
        raise ValueError(f"Tipo de decision de aprobacion desconocido: {request_type}")

    def on_inline_approval_card_open(self, message: InlineApprovalCard.Open) -> None:
        if self._busy:
            self._notify_busy()  # type: ignore[attr-defined]
            return
        self._send_approval_open(message.approval_key)

    def _send_approval_open(self, key: str) -> None:
        item = self._approval_tracker.get(key)
        if (
            item is None
            or item.status != STATUS_PENDING
            or not supports_approval(item)
            or not item.needs_open
            or self._approval_open_key
        ):
            return
        try:
            _, fields = open_request(item, active_conversation_id=self._active_approval_conversation_id())
        except ApprovalError as exc:
            self._approval_tracker.mark_error(key, str(exc))
            self._sync_approval_cards()
            return
        self._approval_tracker.mark_sending(key)
        self._approval_open_key = key
        self._sync_approval_cards()
        try:
            request_id = self._bridge.send("approval.action", **fields)
        except Exception as exc:  # noqa: BLE001
            self._approval_open_key = ""
            self._approval_tracker.mark_error(key, f"{type(exc).__name__}: {exc}")
            self._sync_approval_cards()
            return
        self._approval_tracker.register_request(request_id, key, "open")

    def _maybe_auto_open_approval(self) -> None:
        if not self._approval_controls_available or self._approval_open_key or self._busy:
            return
        active = self._active_approval_conversation_id()
        for item in self._approval_tracker.pending():
            if item.status != STATUS_PENDING or not item.needs_open or not supports_approval(item):
                continue
            if item.source == SOURCE_JOBS and (item.turn_id or item.conversation_id != active):
                continue
            self._send_approval_open(item.key)
            return

    def _sync_approval_cards(self) -> None:
        screens = self.screen_stack  # type: ignore[attr-defined]
        if not screens:
            return
        try:
            dock = screens[0].query_one("#approval-dock")
        except NoMatches:
            # Una respuesta del bridge puede llegar durante el desmontaje.
            return
        pending = self._approval_tracker.pending()
        wanted = {item.key for item in pending}
        if self._approval_dock_key not in wanted:
            self._approval_dock_key = pending[0].key if pending else ""
        dock.display = bool(pending)
        for key, card in tuple(self._approval_cards.items()):
            if key not in wanted:
                self._approval_cards.pop(key, None)
                card.remove()
        total = len(pending)
        for position, item in enumerate(pending, 1):
            card = self._approval_cards.get(item.key)
            if card is not None and card.parent is dock:
                card.update_item(item, position, total)
            else:
                card = InlineApprovalCard(item, position, total)
                self._approval_cards[item.key] = card
                dock.mount(card)
            card.disabled = self._approval_inventory_invalid
            card.display = item.key == self._approval_dock_key
            size = self.size  # type: ignore[attr-defined]
            card.set_class(size.width <= 80 or size.height <= 24, "compact")

    def on_inline_approval_card_next(self, message: InlineApprovalCard.Next) -> None:
        pending = self._approval_tracker.pending()
        if not pending:
            return
        keys = [item.key for item in pending]
        index = keys.index(self._approval_dock_key) if self._approval_dock_key in keys else -1
        self._approval_dock_key = keys[(index + 1) % len(keys)]
        self._sync_approval_cards()
        self._approval_cards[self._approval_dock_key].focus()

    def on_inline_approval_card_view_diff(self, message: InlineApprovalCard.ViewDiff) -> None:
        item = self._approval_tracker.get(message.approval_key)
        if item is not None and item.diff:
            self.push_screen(ApprovalDiffModal(item))  # type: ignore[attr-defined]
