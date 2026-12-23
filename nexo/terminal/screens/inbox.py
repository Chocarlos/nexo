"""Bandeja de aprobaciones con detalle correlacionado a la fila elegida."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, cast

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

import nexo.bridge.protocol as protocol
from nexo.terminal.approvals import SOURCE_JOBS, SOURCE_TOOLS, STATUS_PENDING, PendingApproval, from_inbox
from nexo.terminal.palette import registrar_comando
from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.modals import ApprovalDiffModal, BridgeApprovalStrictModal
from nexo.terminal.screens.permissions import PermissionDialog, ToolDialog
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal.theme.styles import _FACE_THEME as theme
from nexo.terminal.widgets.approval_inline import supports_approval
from nexo.terminal.widgets.diff_view import DiffView
from nexo.terminal_theme import terminal_literal

_SOURCE_LABELS = {"jobs": "Job", "mcp": "MCP", "tools": "Herramienta", "grant": "Grant"}
_RISK_LABELS = {"low": "bajo", "medium": "medio", "high": "alto"}


def _age(value: str) -> str:
    try:
        created = datetime.fromisoformat(value.replace("Z", "+00:00"))
        seconds = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return "fecha desconocida"
    if seconds < 60:
        return "hace <1 min"
    if seconds < 3600:
        return f"hace {seconds // 60} min"
    if seconds < 86400:
        return f"hace {seconds // 3600} h"
    return f"hace {seconds // 86400} d"


def _row_id(row: PendingApproval) -> str:
    return row.inbox_id or row.key


def _identity(item: PendingApproval) -> tuple[str, ...]:
    return item.source, item.kind, item.inbox_id, item.conversation_id, item.job_id


def _decision_snapshot(item: PendingApproval) -> tuple[object, ...]:
    return (
        item.key,
        item.source,
        item.kind,
        item.summary,
        item.conversation_id,
        item.job_id,
        item.turn_id,
        item.risk_level,
        item.risk_reason,
        item.risk_class,
        item.files,
        item.diff,
        item.egress,
        item.confirm_strict,
        item.confirmation_token,
        item.grant_id,
        item.expires_at,
        item.status,
    )


class InboxStrictModal(BridgeApprovalStrictModal):
    """La entrada de la Bandeja exige coincidencia literal."""

    @on(Input.Submitted, "#strict-input")
    def _confirm(self, event: Input.Submitted) -> None:
        if self._item.confirmation_token and event.value == self._item.confirmation_token:
            self.dismiss(event.value)
        else:
            self.query_one("#strict-error", Static).update("El token no coincide.")


@registrar_pantalla
class InboxSection(TerminalSection):
    section_id = "inbox"
    title = "Bandeja"
    navigation_number = 3
    event_types = (
        "approval",
        "approval.*",
        "conversation.*",
        "ready",
        "runtime.status",
        "turn.end",
        "error",
        "permission.*",
    )
    shortcuts = "↑↓ Moverse · a Aprobar · r Rechazar · d Diff · Enter Chat"
    BINDINGS = [
        Binding("a", "decide(True)", "Aprobar", show=False),
        Binding("r", "decide(False)", "Rechazar", show=False),
        Binding("d", "diff", "Diff", show=False),
    ]
    DEFAULT_CSS = f"""
    InboxSection {{ background: {theme.main}; color: {theme.text}; }}
    InboxSection #inbox-title {{ height: 1; padding: 0 1; color: {theme.text}; }}
    InboxSection #inbox-body {{ height: 1fr; }}
    InboxSection #inbox-list {{
        width: 2fr; height: 1fr; border: none; padding: 0 1;
        background: {theme.panel}; color: {theme.text};
    }}
    InboxSection #inbox-list > .option-list--option-highlighted {{
        background: {theme.accf}; color: {theme.onf};
    }}
    InboxSection #inbox-detail {{ width: 3fr; height: 1fr; padding: 0 1; }}
    InboxSection #inbox-detail Static {{ height: auto; }}
    InboxSection #inbox-actions {{ height: 3; }}
    InboxSection #inbox-actions Button {{ min-width: 0; width: 1fr; padding: 0 1; }}
    """

    def __init__(self) -> None:
        super().__init__()
        self._rows: dict[str, PendingApproval] = {}
        self._selected = ""
        self._detail: PendingApproval | None = None
        self._generation = 0
        self._state = ""
        self._scope = ""

    @property
    def host(self) -> Any:
        return self.app

    def compose(self) -> ComposeResult:
        yield Static("Pendientes · Cargando...", id="inbox-title", markup=False)
        with Horizontal(id="inbox-body"):
            yield OptionList(id="inbox-list")
            with VerticalScroll(id="inbox-detail"):
                yield Static("", id="inbox-summary", markup=False)
                yield Static("", id="inbox-state", markup=False)
                yield DiffView(id="inbox-diff")
        with Horizontal(id="inbox-actions"):
            yield Button("Abrir", id="inbox-open", disabled=True)
            yield Button("Aprobar", id="inbox-approve", disabled=True)
            yield Button("Rechazar", id="inbox-reject", disabled=True)
            yield Button("Diff", id="inbox-full-diff", disabled=True)

    def on_show(self) -> None:
        self._update_rows()
        self.host._refresh_approvals()
        self.call_after_refresh(self._focus_list)

    def _focus_list(self) -> None:
        if self.host.shell.active == self.section_id and len(self.app.screen_stack) == 1:
            self.query_one("#inbox-list", OptionList).focus()

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        screen = self.app.screen
        if isinstance(screen, PermissionDialog):
            screen.receive_permission_event(event)
        elif isinstance(screen, ToolDialog):
            screen.receive_tool_event(event)
        total = len(self.host._approval_tracker.inbox_rows())
        self.app.screen_stack[0].query_one("#inbox-count", Button).label = f"Bandeja {total}"
        if self.host.shell.active != self.section_id:
            return
        scope = self.host.shell.scope
        if scope != self._scope:
            self._scope = scope
            self._selected = ""
            self._detail = None
            self._generation += 1
        self._update_rows()

    def _update_rows(self) -> None:
        rows = sorted(
            self.host._approval_tracker.inbox_rows(), key=lambda row: (not row.created_at, row.created_at, _row_id(row))
        )
        updated = {_row_id(row): row for row in rows}
        widget = self.query_one("#inbox-list", OptionList)
        if updated != self._rows:
            previous = self._rows.get(self._selected)
            if previous is not None and self._selected not in updated:
                matches = [
                    rid
                    for rid, row in updated.items()
                    if row.key == previous.key and (not previous.inbox_id or row.inbox_id == previous.inbox_id)
                ]
                if len(matches) == 1:
                    self._selected = matches[0]
            self._rows = updated
            with widget.prevent(OptionList.OptionHighlighted):
                widget.clear_options().add_options(Option(self._row_text(row), _row_id(row)) for row in rows)
                keys = list(self._rows)
                if keys:
                    widget.highlighted = keys.index(self._selected) if self._selected in self._rows else 0
            if self._selected not in self._rows:
                self._load(next(iter(self._rows), ""))
            elif previous != self._rows[self._selected]:
                self._load(self._selected)
        elif self._selected not in self._rows:
            self._load(next(iter(self._rows), ""))
        self.query_one("#inbox-title", Static).update(f"Pendientes · {len(rows)} · mas antiguo primero")
        self._paint()

    def _row_text(self, row: PendingApproval) -> Text:
        risk = _RISK_LABELS.get(row.risk_level, row.risk_class or "desconocido")
        source = _SOURCE_LABELS.get(row.source, row.source or "Origen desconocido")
        live = self._live(row)
        paths = f" · {len(live.files)} archivo(s)" if live and live.files else ""
        return Text(terminal_literal(f"{source} · {risk} · {_age(row.created_at)}{paths}\n{row.summary}"))

    @on(OptionList.OptionHighlighted, "#inbox-list")
    def _highlight(self, event: OptionList.OptionHighlighted) -> None:
        option_id = event.option.id or ""
        if option_id != self._selected:
            self._load(option_id)

    @on(OptionList.OptionSelected, "#inbox-list")
    def _go_to_chat(self, event: OptionList.OptionSelected) -> None:
        row = self._rows.get(event.option.id or "")
        if row is None or not row.conversation_id:
            return
        if row.conversation_id == self.host.shell.scope:
            self.host.shell.select("chat")
            return
        conversations = getattr(self.host, "conversations", None)
        if conversations is not None:
            conversations.open(row.conversation_id)
        else:
            self.notify("Selecciona la conversacion propietaria antes de decidir.", severity="warning")

    def _load(self, option_id: str) -> None:
        self._generation += 1
        generation = self._generation
        self._selected, self._detail, self._state = option_id, None, ""
        row = self._rows.get(option_id)
        if row is None or not row.inbox_id:
            self._paint()
            return
        self._state = "Cargando detalle..."
        scope = self.host.shell.scope

        def receive(event: dict[str, Any]) -> None:
            if generation != self._generation or scope != self.host.shell.scope:
                return
            raw = event.get("item")
            detail = from_inbox(raw) if isinstance(raw, Mapping) else None
            if detail is not None and _identity(detail) == _identity(row):
                self._detail, self._state = detail, ""
            else:
                self._state = str(event.get("message") or "El pendiente ya no esta disponible.")
            self._paint()

        try:
            self.host.shell.requests.submit(
                lambda: self.host._bridge.send(
                    protocol.REQ_APPROVAL_GET, conversation_id=scope, approval_id=row.inbox_id
                ),
                receive,
                responses=(protocol.EVT_APPROVAL_GET, protocol.EVT_BUSY),
            )
        except (OSError, RuntimeError, ValueError) as exc:
            self._state = str(exc)
        self._paint()

    def _live(self, row: PendingApproval) -> PendingApproval | None:
        live = cast(PendingApproval | None, self.host._approval_tracker.get(row.key))
        return live if live is not None and _identity(live) == _identity(row) else None

    def _can_decide(self, live: PendingApproval) -> bool:
        return (
            not self.host._busy
            and not self.host._approval_inventory_invalid
            and supports_approval(live)
            and live.status == STATUS_PENDING
            and live.decidable
            and (live.source != SOURCE_JOBS or live.conversation_id == self.host.shell.scope)
            and (not live.confirm_strict or live.confirmation_token.isprintable())
        )

    def _paint(self) -> None:
        row = self._rows.get(self._selected)
        live = self._live(row) if row is not None else None
        detail = self._detail
        fresh = row is not None and (detail is not None or not row.inbox_id)
        text = self._state
        summary = "Selecciona un pendiente." if self._rows else "Sin aprobaciones pendientes."
        if row is not None:
            display = live or detail or row
            summary = "\n".join(
                filter(None, (self._row_text(row).plain, display.risk_reason, *display.files, display.egress))
            )
            if self.host._approval_inventory_invalid:
                text = "La lista de aprobaciones es invalida. Actualiza la Bandeja antes de decidir."
            elif row.source == SOURCE_TOOLS:
                text = "Esta herramienta requiere la confirmacion de la superficie que la solicito."
            elif not supports_approval(row):
                text = "Tipo de aprobacion desconocido. Acciones deshabilitadas."
            elif row.conversation_id and row.conversation_id != self.host.shell.scope:
                text = "Abre la conversacion propietaria para decidir."
            elif fresh and live is not None:
                text = live.error or (
                    "Esperando confirmacion del bridge..." if live.status != STATUS_PENDING else live.note
                )
            elif fresh:
                text = "El bridge no ha presentado una identidad de decision para esta fila."
        self.query_one("#inbox-summary", Static).update(terminal_literal(summary))
        self.query_one("#inbox-state", Static).update(terminal_literal(text))
        diff = self.query_one("#inbox-diff", DiffView)
        diff.set_diff(live.diff if fresh and live else "")
        diff.display = bool(diff.diff)
        can_decide = fresh and live is not None and self._can_decide(live)
        for selector in ("#inbox-approve", "#inbox-reject"):
            self.query_one(selector, Button).disabled = not can_decide
        self.query_one("#inbox-full-diff", Button).disabled = not diff.display
        self.query_one("#inbox-open", Button).disabled = not (
            fresh
            and live
            and supports_approval(live)
            and live.needs_open
            and live.status == STATUS_PENDING
            and not self.host._busy
            and (live.source != SOURCE_JOBS or live.conversation_id == self.host.shell.scope)
        )

    @on(Button.Pressed, "#inbox-open")
    def _open(self) -> None:
        row = self._rows.get(self._selected)
        if row is not None and not self.query_one("#inbox-open", Button).disabled:
            self.host._send_approval_open(row.key)
            self._paint()

    @on(Button.Pressed, "#inbox-approve")
    def _approve(self) -> None:
        self.action_decide(True)

    @on(Button.Pressed, "#inbox-reject")
    def _reject(self) -> None:
        self.action_decide(False)

    @on(Button.Pressed, "#inbox-full-diff")
    def action_diff(self) -> None:
        row = self._rows.get(self._selected)
        live = self._live(row) if row is not None else None
        if live and not self.query_one("#inbox-full-diff", Button).disabled:
            self.app.push_screen(ApprovalDiffModal(live))

    def action_decide(self, approve: bool) -> None:
        button = "#inbox-approve" if approve else "#inbox-reject"
        row = self._rows.get(self._selected)
        live = self._live(row) if row is not None else None
        if live is None or self.query_one(button, Button).disabled or not self._can_decide(live):
            return
        scope = self.host.shell.scope

        def decide(answer: str | bool | None) -> None:
            if answer is None or answer is False:
                return
            current = self.host._approval_tracker.get(live.key)
            current_row = self._rows.get(self._selected)
            if (
                scope != self.host.shell.scope
                or current is None
                or current_row is None
                or current_row.key != live.key
                or _decision_snapshot(live) != _decision_snapshot(current)
                or (live.inbox_id and current.inbox_id != live.inbox_id)
                or not self._can_decide(current)
            ):
                self.notify("El pendiente cambio. Revisa la solicitud de nuevo.", severity="warning")
                return
            self.host._send_approval_decision(current.key, approve, answer if isinstance(answer, str) else "")
            self._paint()

        if live.confirm_strict and (approve or live.source != SOURCE_JOBS):
            self.app.push_screen(InboxStrictModal(live), decide)
        else:
            heading = "Aprobar solicitud" if approve else "Rechazar solicitud"
            self.app.push_screen(ConfirmActionModal(heading, live.summary), decide)


registrar_comando("inbox", "Abrir Bandeja", "Ver aprobaciones pendientes", lambda app: app.action_inbox())
