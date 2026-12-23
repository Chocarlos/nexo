"""Conversation state and bridge requests owned by the Textual UI thread."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from textual.timer import Timer

import nexo.bridge.protocol as protocol
from nexo.redaction import redact_sensitive_text
from nexo.terminal.limits import _EFFORT_CYCLE
from nexo.terminal_theme import terminal_literal
from nexo.turn_modes import TURN_MODES

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp

_CATALOG_OPERATIONS = frozenset({"list", "create", "activate", "rename", "archive", "restore", "delete"})
_CATALOG_REPLIES = frozenset({"list", "rename", "archive", "restore", "delete"})


@dataclass(frozen=True)
class ConversationRow:
    id: str
    title: str
    updated: str
    archived: bool
    model: str
    effort: str
    status: str

    @classmethod
    def parse(cls, raw: Any) -> ConversationRow:
        if not isinstance(raw, dict):
            raise ValueError("Fila de conversacion invalida")
        conversation_id = protocol.validate_conversation_id(raw.get("conversation_id"))
        title, updated, archived, status = (
            raw.get(key) for key in ("title", "updated_at", "archived_at", "runtime_status")
        )
        if not isinstance(title, str) or not isinstance(updated, str) or not updated:
            raise ValueError("Titulo o fecha de conversacion invalidos")
        if "archived_at" not in raw or (archived is not None and not isinstance(archived, str)):
            raise ValueError("Estado de archivo desconocido")
        if not isinstance(status, str) or status not in protocol.RUNTIME_STATUSES:
            raise ValueError("Estado de conversacion desconocido")
        return cls(
            conversation_id,
            title,
            updated,
            archived is not None,
            str(raw.get("model_target_id") or ""),
            str(raw.get("reasoning_effort") or ""),
            status,
        )


@dataclass
class _Request:
    id: str
    operation: str
    target: str
    timer: Timer
    acknowledged: bool = False


class ConversationState:
    """Serialize catalog commands and bind the editor to an acknowledged lease."""

    def __init__(self, app: TerminalFaceApp, *, startup: bool, conversation: str | None, new: bool) -> None:
        self.app = app
        self.rows: dict[str, ConversationRow] = {}
        self.locked: dict[str, str] = {}
        self.catalog_ready = False
        self.error = ""
        self.active = ""
        self.ready = False
        self.history_enabled = False
        self.modes_enabled = False
        self.mode = ""
        self.effort = ""
        self.before: str | None = None
        self._generation = ""
        self._scope_event: dict[str, Any] | None = None
        self._pending: _Request | None = None
        self._startup = startup
        self._managed = startup
        self._initial = conversation
        self._new = new
        self._navigate = False
        self._first_message = ""
        self._drafts: dict[str, str] = {}

    @property
    def pending(self) -> bool:
        return self._pending is not None

    @property
    def may_send(self) -> bool:
        if self._startup or self.pending:
            return False
        return not self.manages_chat or (self.ready and self.active == self.app._bridge.active_conversation_id)

    @property
    def manages_chat(self) -> bool:
        return self.history_enabled and self._managed

    def accepts_recovery(self, scope: str) -> bool:
        if self.active:
            return self.active == scope
        return not self._new and self._initial in (None, scope)

    def start(self) -> None:
        if self._startup and self.history_enabled and self.app._engine is not None and self.catalog_ready:
            self._startup = False
            if self._new:
                self.create()
            else:
                self.open(self._initial or self.app._bridge.active_conversation_id, navigate=self._initial is not None)

    def _changed(self) -> None:
        from nexo.terminal.screens.conversations import ConversationsModal
        from nexo.terminal.screens.home import HomeSection

        if self.app.screen_stack and isinstance(self.app.screen, ConversationsModal):
            self.app.screen.refresh_rows()
        home = self.app.shell.sections.get("home")
        if isinstance(home, HomeSection) and home.is_mounted:
            home.refresh_rows()
        chat = self.app.shell.chat
        if chat.is_mounted:
            chat.show_history_cursor(self.before, disabled=self.pending or self.app._busy)
        chat.controls.refresh_chips()

    def _request(self, operation: str, send: Callable[[], str], target: str = "") -> None:
        try:
            request_id = send()
        except (AttributeError, RuntimeError) as exc:
            self._fail(str(exc), catalog=operation in _CATALOG_OPERATIONS)
            return
        timer = self.app.set_timer(30, lambda: self._timeout(request_id))
        self._pending = _Request(request_id, operation, target, timer)
        self.error = ""
        self._changed()

    def _timeout(self, request_id: str) -> None:
        request = self._pending
        if request is not None and request.id == request_id:
            self._fail("Tiempo de espera agotado", catalog=request.operation in _CATALOG_OPERATIONS)

    def _finish(self) -> None:
        if self._pending is not None:
            self._pending.timer.stop()
            self._pending = None

    def _fail(self, reason: str, *, catalog: bool = False) -> None:
        self._finish()
        if self._first_message:
            editor = self.app.shell.chat.controls.editor
            if editor.text.strip() != self._first_message:
                editor.text = "\n".join(part for part in (self._first_message, editor.text) if part)
            self._first_message = ""
        if catalog:
            self.catalog_ready = False
            self.rows.clear()
        self.error = terminal_literal(redact_sensitive_text(reason))
        self._changed()
        self.app.notify(self.error, severity="warning", markup=False)

    def close(self) -> None:
        self._finish()

    def _idle(self) -> bool:
        if self.app._busy or self.app._queued_turn is not None:
            self.app.notify("Espera a que termine el turno y su cola", severity="warning")
            return False
        return not self.pending

    def refresh(self) -> None:
        if not self.pending and self.app._engine is not None and self.app._bridge is not None:
            self.catalog_ready = False
            self._request("list", lambda: self.app._bridge.send(protocol.REQ_CONVERSATION_LIST))

    def create(self, first_message: str = "") -> bool:
        if self.catalog_ready and self._idle():
            self._managed = True
            self._navigate = True
            self._first_message = first_message
            self._request("create", lambda: self.app._bridge.send(protocol.REQ_CONVERSATION_CREATE))
            return self.pending
        return False

    def open(self, target: str, *, navigate: bool = True) -> None:
        if not self.catalog_ready or not self._idle():
            return
        row = self.rows.get(target)
        if row is None or row.archived:
            self._fail("La conversacion no existe o esta archivada")
            return
        self._navigate = navigate
        self._get(target)

    def _get(self, target: str) -> None:
        self._scope_event = None
        self._request(
            "get", lambda: self.app._bridge.send(protocol.REQ_CONVERSATION_GET, conversation_id=target), target
        )

    def rename(self, row: ConversationRow, title: str) -> None:
        if title.strip() and self._may_edit(row):
            self._request(
                "rename",
                lambda: self.app._bridge.send(
                    protocol.REQ_CONVERSATION_RENAME,
                    conversation_id=row.id,
                    title=title.strip(),
                ),
                row.id,
            )

    def _may_edit(self, row: ConversationRow) -> bool:
        if not self.catalog_ready or not self._idle() or row.id in self.locked:
            return False
        if self.rows.get(row.id) != row:
            self._fail("La conversacion cambio; actualiza la lista y vuelve a intentarlo")
            return False
        return True

    def archive(self, row: ConversationRow) -> None:
        if self._may_edit(row) and not row.archived:
            self._request(
                "archive",
                lambda: self.app._bridge.send(protocol.REQ_CONVERSATION_ARCHIVE, conversation_id=row.id),
                row.id,
            )

    def restore(self, row: ConversationRow) -> None:
        if self._may_edit(row) and row.archived:
            self._request(
                "restore",
                lambda: self.app._bridge.send(protocol.REQ_CONVERSATION_RESTORE, conversation_id=row.id),
                row.id,
            )

    def delete(self, row: ConversationRow, confirmation: str) -> None:
        if confirmation == f"borrar {row.id}" and self._may_edit(row):
            self._request(
                "delete",
                lambda: self.app._bridge.send(
                    protocol.REQ_CONVERSATION_DELETE,
                    conversation_id=row.id,
                    confirmation=confirmation,
                    expected_updated_at=row.updated,
                ),
                row.id,
            )

    def _activate(self, target: str) -> None:
        self._request(
            "activate",
            lambda: self.app._bridge.send(protocol.REQ_CONVERSATION_ACTIVATE, conversation_id=target),
            target,
        )

    def _switch(self, target: str) -> None:
        if target != self.active or not self.ready:
            self._managed = True
            editor = self.app.shell.chat.controls.editor
            if self.active and self.active in self.rows:
                self._drafts[self.active] = editor.text
            self.app.shell.chat.controls.close_completion()
            editor.text = self._drafts.pop(target, "")
            self.active = target
            self.ready = False
            self.mode = ""
            self.effort = self.rows[target].effort if target in self.rows else ""
            self.before = None
            self._generation = ""
            self.app.bind_active_conversation(target)
        if self._scope_event is not None:
            self.app.shell.handle_event(self._scope_event)
        if not self.ready:
            self._history(reset=True)
        else:
            self._show_chat()
            self._changed()

    def _show_chat(self) -> None:
        if self._navigate:
            self._navigate = False
            self.app.show_open_conversation()

    def load_older(self) -> None:
        if self.ready and self.before and self._idle():
            self._history(reset=False)

    def _history(self, *, reset: bool) -> None:
        target = self.active
        self._request(
            "history" if reset else "older",
            lambda: self.app._bridge.send(
                "conversation.history.get",
                conversation_id=target,
                before=None if reset else self.before,
                limit=30,
            ),
            target,
        )

    def _read_mode(self) -> None:
        if self.modes_enabled:
            target = self.active
            self._request("mode.get", lambda: self.app._bridge.send("mode.get", conversation_id=target), target)

    def _send_first_message(self) -> None:
        if self._first_message and self.may_send:
            text, self._first_message = self._first_message, ""
            if not self.app.submit_chat_text(text):
                self.app.shell.chat.controls.editor.text = text

    def set_mode(self, mode: str) -> None:
        if self.modes_enabled and self.ready and self._idle() and (mode == "auto" or mode in TURN_MODES):
            target = self.active
            fields = {"control": "auto"} if mode == "auto" else {"control": "pinned", "mode": mode}
            self._request(
                "mode.set",
                lambda: self.app._bridge.send("mode.set", conversation_id=target, **fields),
                target,
            )

    def set_effort(self, effort: str) -> None:
        if self.ready and effort in _EFFORT_CYCLE and self._idle():
            target = self.active
            self._request(
                "effort.set",
                lambda: self.app._bridge.send(protocol.REQ_EFFORT_SET, conversation_id=target, effort=effort),
                target,
            )

    def cycle_effort(self) -> None:
        if self.effort in _EFFORT_CYCLE:
            self.set_effort(_EFFORT_CYCLE[(_EFFORT_CYCLE.index(self.effort) + 1) % len(_EFFORT_CYCLE)])

    def _catalog(self, event: dict[str, Any]) -> None:
        raw = event.get("conversations")
        try:
            if not isinstance(raw, list):
                raise ValueError("El catalogo no contiene una lista de conversaciones")
            rows = [ConversationRow.parse(item) for item in raw]
            catalog = {row.id: row for row in rows}
            active = protocol.validate_conversation_id(event.get("active_conversation_id"))
            if len(catalog) != len(rows) or (catalog and (active not in catalog or catalog[active].archived)):
                raise ValueError("El catalogo contiene una identidad activa invalida")
        except ValueError as exc:
            self._fail(str(exc), catalog=True)
            return
        self.rows = catalog
        self.catalog_ready = True
        self.locked = {key: value for key, value in self.locked.items() if key in catalog}
        self._drafts = {key: value for key, value in self._drafts.items() if key in catalog}
        request = self._pending
        if request is not None and request.acknowledged and request.operation in _CATALOG_REPLIES:
            self._finish()
            if request.operation in {"archive", "delete"} and request.target == self.active:
                self.ready = False
                self.open(active, navigate=False)
        self._changed()
        self.start()

    def _apply_history(self, event: dict[str, Any], *, reset: bool) -> None:
        messages, generation, before = (event.get(key) for key in ("messages", "generation", "next_before"))
        if (
            not isinstance(messages, list)
            or not isinstance(generation, str)
            or (before is not None and not isinstance(before, str))
            or event.get("reset") is not reset
            or (not reset and generation != self._generation)
            or any(
                not isinstance(item, dict)
                or item.get("role") not in ("user", "assistant")
                or not isinstance(item.get("content"), str)
                for item in messages
            )
        ):
            self._fail("El historial no coincide con la conversacion abierta")
            return
        self._generation = generation
        self.before = before
        self.app.shell.chat.render_history(messages, reset=reset)
        self.ready = True
        if reset:
            self._show_chat()
            self._read_mode()
            self._send_first_message()

    def receive(self, event: dict[str, Any]) -> bool:
        """Consume replies ahead of the active-conversation turn filter."""
        kind = event.get("type")
        if kind == "ready":
            features = event.get("capabilities", {}).get("features", {})
            self.history_enabled = features.get("history_view") == 1
            self.modes_enabled = features.get("response_modes") == 1
        elif kind == "conversation.catalog":
            self._catalog(event)
        elif kind == "conversation.changed" and self.catalog_ready:
            try:
                row = ConversationRow.parse(event.get("conversation"))
            except ValueError as exc:
                self._fail(str(exc), catalog=True)
            else:
                if self.rows.get(row.id) != row:
                    self.rows[row.id] = row
                    self._changed()
        request = self._pending
        if request is None:
            return False
        scope = event.get("conversation_id")
        matches = event.get("id") == request.id and (not request.target or scope in (None, request.target))
        same_target = scope == request.target and bool(scope)
        if kind == "ack" and matches:
            request.acknowledged = True
            if request.operation == "activate":
                self._finish()
                self._switch(request.target)
            return True
        if kind in {"error", "busy"}:
            message = str(event.get("message") or "La conversacion esta ocupada")
            legacy = (
                not event.get("id")
                and not event.get("turn_id")
                and (
                    (
                        same_target
                        and (
                            message.startswith(f"conversation.{request.operation}:")
                            or message.startswith(f"{request.operation}:")
                            or message == "Conversacion desconocida"
                            or (request.operation == "get" and message.startswith("No se pudo abrir la conversacion"))
                        )
                    )
                    or (scope is None and request.operation in {"list", "create"})
                )
            )
            if matches or legacy:
                locked = same_target and ("ConversationLeaseBusy" in message or "abierta en otra instancia" in message)
                if locked:
                    self.locked[request.target] = terminal_literal(redact_sensitive_text(message))
                self._fail(message, catalog=request.operation in _CATALOG_OPERATIONS and not locked and kind != "busy")
                return True
        if kind == "conversation.scope" and request.operation == "get" and same_target and request.acknowledged:
            self._scope_event = event
            self.locked.pop(request.target, None)
            self._finish()
            if request.target == self.app._bridge.active_conversation_id:
                self._switch(request.target)
            else:
                self._activate(request.target)
            return True
        if (
            kind == "conversation.changed"
            and request.operation == "create"
            and request.acknowledged
            and event.get("change") == "created"
        ):
            self._finish()
            self._get(protocol.validate_conversation_id(scope))
            return True
        if kind == "conversation.history.page" and matches and request.operation in {"history", "older"}:
            self._finish()
            self._apply_history(event, reset=request.operation == "history")
            self._changed()
            return True
        if kind == "mode.changed" and matches:
            self._finish()
            mode = event.get("mode")
            if isinstance(mode, dict):
                self.mode = "auto" if mode.get("control") == "auto" else str(mode.get("pinned_mode") or "")
            self._changed()
            self._send_first_message()
            return True
        if kind == "effort.changed" and request.operation == "effort.set" and request.acknowledged and same_target:
            self._finish()
            self.effort = str(event.get("effort") or "")
            if (row := self.rows.get(request.target)) is not None:
                self.rows[row.id] = replace(row, effort=self.effort)
            self._changed()
        return False
