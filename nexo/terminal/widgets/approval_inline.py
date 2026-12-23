"""Tarjeta inline de una aprobacion recibida por el bridge."""

# pyright: reportMissingImports=false

from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Static

from nexo.bridge.protocol import APPROVAL_KINDS
from nexo.terminal.approvals import SOURCE_MCP, STATUS_SENDING, PendingApproval
from nexo.terminal.widgets.diff_view import DiffView


def supports_approval(item: PendingApproval) -> bool:
    """Solo clases conocidas; las filas MCP usan su clase propia del catálogo."""
    return item.kind in APPROVAL_KINDS or (item.source == SOURCE_MCP and item.kind == "tool")


class InlineApprovalCard(Vertical):
    """Un solo pendiente; su clave es inmutable durante toda la vida del widget."""

    can_focus = True
    BINDINGS = [
        Binding("a", "decide(True)", "Aprobar", show=False),
        Binding("r", "decide(False)", "Rechazar", show=False),
        Binding("d", "diff", "Ver diff", show=False),
        Binding("n", "next", "Siguiente pendiente", show=False),
    ]

    class ViewDiff(Message):
        def __init__(self, approval_key: str) -> None:
            super().__init__()
            self.approval_key = approval_key

    class Next(Message):
        pass

    class Decide(Message):
        def __init__(self, approval_key: str, *, approve: bool) -> None:
            super().__init__()
            self.approval_key = approval_key
            self.approve = approve

    class Open(Message):
        def __init__(self, approval_key: str) -> None:
            super().__init__()
            self.approval_key = approval_key

    def __init__(self, item: PendingApproval, position: int, total: int) -> None:
        super().__init__(classes="inline-approval-card")
        self.approval_key = item.key
        self._item = item
        self._position = position
        self._total = total

    def compose(self) -> ComposeResult:
        with Horizontal(classes="inline-approval-heading"):
            yield Static("", classes="inline-approval-title", markup=False)
            yield Button(">", classes="inline-approval-next", tooltip="Siguiente pendiente (n)")
        yield Static("", classes="inline-approval-summary", markup=False)
        with VerticalScroll(classes="inline-approval-details"):
            yield DiffView(classes="inline-approval-diff")
            yield Static("", classes="inline-approval-risk", markup=False)
            yield Static("", classes="inline-approval-files", markup=False)
            yield Static("", classes="inline-approval-egress", markup=False)
        yield Static("", classes="inline-approval-note", markup=False)
        yield Static("", classes="inline-approval-error", markup=False)
        with Horizontal(classes="inline-approval-actions"):
            yield Button("a Aprobar", classes="inline-approval-approve", variant="success")
            yield Button("r Rechazar", classes="inline-approval-reject", variant="error")
            yield Button("d Diff", classes="inline-approval-view")
            yield Button("Abrir", classes="inline-approval-open", variant="primary")

    def on_mount(self) -> None:
        self._refresh()

    def update_item(self, item: PendingApproval, position: int, total: int) -> None:
        if item.key != self.approval_key:
            raise ValueError("La identidad de una tarjeta de aprobacion no puede cambiar")
        self._item = item
        self._position = position
        self._total = total
        if self.is_mounted and self.query(".inline-approval-title"):
            self._refresh()

    def _set_text(self, selector: str, text: str) -> None:
        widget = self.query_one(selector, Static)
        widget.update(text)
        widget.display = bool(text)

    def _refresh(self) -> None:
        item = self._item
        risk = item.risk_level or item.risk_class or "sin clasificar"
        kind = item.kind or "desconocido"
        self._set_text(
            ".inline-approval-title",
            f"{kind.upper()} · riesgo {risk} · pendiente {self._position} de {self._total}",
        )
        self._set_text(".inline-approval-summary", item.summary)
        self._set_text(".inline-approval-risk", f"Motivo de riesgo: {item.risk_reason}" if item.risk_reason else "")
        files = "Archivos:\n" + "\n".join(item.files) if item.files else ""
        self._set_text(".inline-approval-files", files)
        diff = self.query_one(".inline-approval-diff", DiffView)
        diff.set_diff(item.diff)
        diff.display = bool(item.diff)
        self._set_text(".inline-approval-egress", f"Egreso: {item.egress}" if item.egress else "")
        self._set_text(".inline-approval-note", item.note)
        self._set_text(".inline-approval-error", f"Error: {item.error}" if item.error else "")

        sending = item.status == STATUS_SENDING
        supported = supports_approval(item)
        if not supported:
            self._set_text(".inline-approval-note", "Tipo desconocido: no se puede decidir desde la terminal.")
        self.query_one(".inline-approval-next").display = self._total > 1
        for selector, visible in (
            (".inline-approval-approve", supported and item.decidable),
            (".inline-approval-reject", supported and item.decidable),
            (".inline-approval-open", supported and item.needs_open),
            (".inline-approval-view", supported and bool(item.diff) and (item.decidable or item.needs_open)),
        ):
            button = self.query_one(selector, Button)
            button.display = visible
            button.disabled = sending
        self.query_one(".inline-approval-actions", Horizontal).display = supported and (
            item.decidable or item.needs_open
        )

    @on(Button.Pressed, ".inline-approval-approve")
    def _approve(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_decide(True)

    @on(Button.Pressed, ".inline-approval-reject")
    def _reject(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_decide(False)

    @on(Button.Pressed, ".inline-approval-open")
    def _open(self, event: Button.Pressed) -> None:
        event.stop()
        self.app.post_message(self.Open(self.approval_key))

    def action_decide(self, approve: bool) -> None:
        if supports_approval(self._item) and self._item.decidable and self._item.status != STATUS_SENDING:
            self.app.post_message(self.Decide(self.approval_key, approve=approve))

    @on(Button.Pressed, ".inline-approval-view")
    def _view(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_diff()

    def action_diff(self) -> None:
        if self._item.diff and self._item.status != STATUS_SENDING:
            self.app.post_message(self.ViewDiff(self.approval_key))

    @on(Button.Pressed, ".inline-approval-next")
    def _next(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_next()

    def action_next(self) -> None:
        if self._total > 1:
            self.app.post_message(self.Next())
