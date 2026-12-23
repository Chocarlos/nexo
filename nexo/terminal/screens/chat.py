"""Chat y compositor registrados en el shell Textual."""

from __future__ import annotations

import os
import re
import stat
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any, cast

from textual import events, on
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.message import Message
from textual.timer import Timer
from textual.widgets import Button

from nexo.credentials import scrub_secret_arguments
from nexo.terminal.attachments import AttachmentController, detect_pasted_path
from nexo.terminal.screens.attachments import open_attachments_panel
from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.permissions import open_permissions
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal.widgets.chat import ChatMessage
from nexo.terminal.widgets.chip_bar import Chip, ChipBar
from nexo.terminal.widgets.completion_popup import CompletionItem, CompletionPopup
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from nexo.terminal.widgets.tool_row import ToolRow
from nexo.terminal.widgets.turn_steps import StepRow, TurnSteps
from nexo.terminal_theme import terminal_literal
from nexo.turn_history import safe_turn_trace

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp

_MAX_PHASES = 24
_MAX_TOOLS = 32
_MAX_RESULTS = 8
_MAX_SEARCH_ENTRIES = 2500
_SEARCH_BUDGET = 0.25
_SKIP_DIRS = frozenset({"node_modules", "__pycache__", "build", "dist"})
_WORD = re.compile(r"\S+")
_COMMAND = re.compile(r"/[a-z][a-z0-9_-]*\Z")

_OPTIONS = {
    "/permissions": ("ask", "accept_edits", "automatic"),
    "/web": ("off", "docs", "todo"),
}
_ATTACH_QUERY = re.compile(r"/attach\s+(.+)\Z")
_OPTION_QUERY = re.compile(r"(/permissions|/web)\s+(\S*)\Z")


@dataclass(frozen=True)
class _Completion:
    kind: str
    query: str
    start: tuple[int, int]
    end: tuple[int, int]


def _completion_at_cursor(composer: Composer) -> _Completion | None:
    row, column = composer.cursor_location
    line = composer.document.lines[row]
    options = _OPTION_QUERY.fullmatch(line[:column]) if row == 0 and not line[column:].strip() else None
    if options is not None:
        return _Completion(options[1], options[2], (row, options.start(2)), (row, column))
    attach = _ATTACH_QUERY.fullmatch(line[:column]) if row == 0 and not line[column:].strip() else None
    if attach is not None:
        return _Completion("path", attach[1].strip('"'), (row, attach.start(1)), (row, column))
    for match in _WORD.finditer(line):
        start, end = match.span()
        if not start < column <= end:
            continue
        word = line[start:column]
        if word.startswith("@"):
            kind, query = "file", word[1:]
        elif word.startswith("/") and row == 0 and not line[:start].strip() and "/" not in word[1:]:
            kind, query = "command", word
        elif "/" in word or "\\" in word:
            kind, query = "path", word
        else:
            return None
        return _Completion(kind, query, (row, start), (row, end))
    return None


def _search_paths(root: Path, query: str, cancelled: Event) -> list[str]:
    """Sugerencias efimeras, solo nombres dentro del directorio primario."""
    query = query.replace("\\", "/").removeprefix("./").casefold()
    if len(query) > 256 or query.startswith("/") or ":" in query or ".." in query.split("/"):
        return []
    deadline = time.monotonic() + _SEARCH_BUDGET
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return []
    pending = deque([root])
    results: list[str] = []
    inspected = 0
    while pending and len(results) < _MAX_RESULTS:
        directory = pending.popleft()
        try:
            if not directory.resolve(strict=True).is_relative_to(root):
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    if cancelled.is_set() or time.monotonic() >= deadline or inspected >= _MAX_SEARCH_ENTRIES:
                        return [] if cancelled.is_set() else sorted(results)
                    inspected += 1
                    if (
                        entry.name.startswith(".")
                        or entry.name in _SKIP_DIRS
                        or terminal_literal(entry.name) != entry.name
                    ):
                        continue
                    if any(char in entry.name for char in "\t\n"):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if (
                        stat.S_ISLNK(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        continue
                    path = Path(entry.path)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif stat.S_ISREG(info.st_mode):
                        relative = path.relative_to(root).as_posix()
                        if query in relative.casefold():
                            results.append(relative)
                            if len(results) == _MAX_RESULTS:
                                break
        except (OSError, RuntimeError):
            continue
    return [] if cancelled.is_set() else sorted(results)


class _PathsReady(Message):
    def __init__(self, generation: int, paths: list[str]) -> None:
        super().__init__()
        self.generation = generation
        self.paths = paths


class _ChatComposer(Composer):
    BINDINGS = [Binding("tab", "complete", "Completar", show=False)]

    def __init__(self, controls: ChatControls) -> None:
        super().__init__(id="prompt")
        self.controls = controls

    def action_submit(self) -> None:
        if not self.has_focus or self.disabled:
            raise SkipAction
        value = self.text
        if value.strip() == "/inbox":
            self.clear()
            self.controls.host.action_inbox()
            return
        command = value.strip().split(maxsplit=1)
        if command and command[0] == "/attach":
            path = command[1] if len(command) == 2 else ""
            if not open_attachments_panel(self.controls.host, path, stage=bool(path)):
                return
        else:
            if self.controls.accept_completion(for_enter=True):
                return
            if not self.controls.host.submit_chat_text(value):
                return
            if value.split(maxsplit=1)[0].lower() != "/keys" and scrub_secret_arguments(value.strip()) == value.strip():
                self._push_history(value)
        self._history_index = None
        self._history_draft = ""
        self.text = ""
        self.controls.close_completion()

    async def _on_paste(self, event: events.Paste) -> None:
        event.prevent_default()
        event.stop()
        root = self.controls.attachment_directory
        if not self.read_only and root is not None and self.controls.attachments_available:
            path = detect_pasted_path(event.text, root)
            if path is not None and open_attachments_panel(self.controls.host, path):
                return
        await super()._on_paste(event)

    def action_complete(self) -> None:
        if not self.controls.accept_completion():
            raise SkipAction

    def action_cursor_up(self, select: bool = False) -> None:
        if not select and self.controls.move_completion(-1):
            return
        super().action_cursor_up(select)

    def action_cursor_down(self, select: bool = False) -> None:
        if not select and self.controls.move_completion(1):
            return
        super().action_cursor_down(select)

    def on_blur(self) -> None:
        super().on_blur()
        self.controls.close_completion()


class _ChatPopup(CompletionPopup):
    can_focus = False  # El editor conserva Esc, Ctrl+C y las teclas de completado.


class ChatControls(Vertical):
    """Ranura persistente del shell; el dock de aprobaciones es su hermano."""

    def __init__(self) -> None:
        super().__init__(id="inputbar")
        self.editor = _ChatComposer(self)
        self.editor.border_title = "Enter envia · Ctrl+J linea · @ archivos · / comandos"
        self.popup = _ChatPopup(id="chat-completion", visible_rows=4)
        self.popup.display = False
        self.chips = ChipBar(id="chat-chips")
        self._scope = ""
        self.attachments = AttachmentController()
        self._workspace: Path | None = None
        self._permission = ""
        self._network = ""
        self._context_percent = ""
        self._catalog: list[CompletionItem] | None = None
        self.command_catalog: tuple[dict[str, Any], ...] = ()
        self._catalog_timer: Timer | None = None
        self._completion: _Completion | None = None
        self._search_timer: Timer | None = None
        self._cancel = Event()
        self._generation = 0
        self._executor: ThreadPoolExecutor | None = None
        self._future: Future[list[str]] | None = None

    @property
    def host(self) -> TerminalFaceApp:
        return cast("TerminalFaceApp", self.app)

    def compose(self) -> ComposeResult:
        yield self.popup
        yield self.editor
        yield self.chips

    def on_mount(self) -> None:
        self.refresh_chips()
        self.ensure_command_catalog()

    def on_unmount(self) -> None:
        self._cancel_search()
        if self._catalog_timer is not None:
            self._catalog_timer.stop()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    @property
    def attachment_directory(self) -> Path | None:
        return self._workspace or getattr(self._engine_scope(), "primary_working_directory", None)

    @property
    def attachments_available(self) -> bool:
        return (
            bool(self._scope)
            and not self.host._busy
            and not self.host.demo_mode
            and self.attachment_directory is not None
        )

    def set_scope(self, scope: str) -> None:
        if scope != self._scope:
            self.attachments = AttachmentController()
        self._scope = scope
        self._workspace = None
        self._permission = self._network = self._context_percent = ""
        self._catalog = None
        self.command_catalog = ()
        if self._catalog_timer is not None:
            self._catalog_timer.stop()
            self._catalog_timer = None
        self.close_completion()
        self.ensure_command_catalog()

    def bridge_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "commands.catalog":
            if self._catalog_timer is not None:
                self._catalog_timer.stop()
                self._catalog_timer = None
            self._catalog = []
            catalog_rows: list[dict[str, Any]] = []
            commands = event.get("commands")
            for entry in commands[:256] if isinstance(commands, list) else ():
                if not isinstance(entry, dict) or entry.get("available") is not True:
                    continue
                name = entry.get("name")
                if isinstance(name, str) and _COMMAND.fullmatch(name):
                    self._catalog.append(CompletionItem(name, hint=str(entry.get("description") or "")[:160]))
                    catalog_rows.append(dict(entry))
            self.command_catalog = tuple(catalog_rows)
            if self._completion is not None and self._completion.kind == "command":
                self._show_commands()
        elif kind == "conversation.scope":
            self._apply_scope(event.get("scope", {}))
        elif kind == "conversation.changed":
            self._apply_scope(event.get("conversation", {}))
        elif kind == "conversation.catalog":
            for entry in event.get("conversations", ()):
                if entry.get("conversation_id") == self._scope:
                    self._apply_scope(entry)
                    break
        elif kind == "permission.change" and event.get("status") == "applied":
            self._permission = str(event.get("mode") or "")
        elif kind == "turn.details":
            if event.get("turn_id") != self.host._bridge_turn_id:
                return
            details = event.get("details", {})
            if isinstance(details, dict):
                used, limit = details.get("context_used_tokens"), details.get("context_limit_tokens")
                if type(used) is int and type(limit) is int and used >= 0 and limit > 0:
                    self._context_percent = f"{(used * 100 + limit // 2) // limit}%"
                else:
                    self._context_percent = ""
        self.refresh_chips()

    def _apply_scope(self, payload: dict[str, Any]) -> None:
        root = payload.get("primary_working_directory")
        if isinstance(root, str) and Path(root).is_absolute():
            workspace = Path(root)
            if workspace != self._workspace:
                self.close_completion()
                self._workspace = workspace
        elif "primary_working_directory" in payload:
            self.close_completion()
            self._workspace = None
        self._permission = str(payload.get("permission_mode") or self._permission)
        self._network = str(payload.get("network_access") or self._network)

    def _engine_scope(self) -> Any:
        scope = getattr(self.host._engine, "conversation_scope", None)
        return scope if getattr(scope, "conversation_id", None) == self._scope else None

    def refresh_chips(self) -> None:
        if not self.is_mounted:
            return
        host = self.host
        scope = self._engine_scope()
        identity = host.shell.identity
        model = identity.get("model") or getattr(scope, "model_target_id", "") or "—"
        effort = host._effort_level or "—"
        mode = str(getattr(host._engine, "mode", "") or "—")
        permission = self._permission or getattr(getattr(scope, "permission_mode", None), "value", "") or "—"
        network = self._network or getattr(scope, "network_access", "") or "—"
        context = self._context_percent or "—"
        attachment_count = self.attachments.count()
        actionable = "disabled" if host._busy or host._engine is None else "normal"
        conversation_controls = host.conversations.manages_chat
        if conversation_controls:
            effort = host.conversations.effort or "—"
            mode = host.conversations.mode or "—"
            if not host.conversations.ready or host.conversations.pending:
                actionable = "disabled"
        values = [
            Chip("model", f"modelo {model}", str(model), actionable),
            Chip("effort", f"esfuerzo {effort}", effort, actionable),
            Chip("mode", f"modo {mode}", mode, actionable),
            Chip("permission", f"permisos {permission}", permission, actionable),
            Chip("network", f"red {network}", network, actionable),
            Chip(
                "attachments",
                f"adjuntos {attachment_count}",
                f"adj {attachment_count}",
                "normal" if self.attachments_available else "disabled",
            ),
            Chip("context", f"contexto {context}", f"ctx {context}", "disabled"),
        ]
        if tuple(values) != self.chips.chips:
            self.chips.set_chips(values)

    @on(ChipBar.ChipActivated)
    def _activate_chip(self, event: ChipBar.ChipActivated) -> None:
        host = self.host
        if host._busy or host._engine is None:
            return
        if event.kind == "model":
            host.action_model()
        elif event.kind == "effort":
            host.action_effort()
        elif event.kind == "mode":
            host.action_response_mode()
        elif event.kind == "attachments":
            open_attachments_panel(host)
        elif event.kind == "permission":
            open_permissions(host, self._permission)
        elif event.kind == "network":
            command = "/web"
            # Abre el selector de comandos sin enviar ni aplicar una opcion.
            if not self.editor.text:
                self.editor.text = command + " "
                self.editor.move_cursor((0, len(command) + 1))
                self.editor.focus()
                self._update_completion()
            else:
                self.notify("Conserva tu borrador; usa el comando en el siguiente turno")

    @on(Composer.Changed, "#prompt")
    @on(Composer.SelectionChanged, "#prompt")
    def _editor_changed(self) -> None:
        self._update_completion()

    def _update_completion(self) -> None:
        if self.editor.disabled:
            return
        candidate = _completion_at_cursor(self.editor)
        if candidate == self._completion:
            return
        self.close_completion()
        if candidate is None or candidate.query == "/" and not self._scope:
            return
        self._completion = candidate
        self.popup.kind = candidate.kind
        self.popup.display = True
        if candidate.kind in _OPTIONS:
            self.popup.set_query(candidate.query)
            self.popup.set_candidates([CompletionItem(value) for value in _OPTIONS[candidate.kind]])
            return
        if candidate.kind == "command":
            self._show_commands()
            if self._catalog is None and self._catalog_timer is None:
                self._request_commands()
            return
        root = self._workspace or getattr(self._engine_scope(), "primary_working_directory", None)
        if root is None or self.host.demo_mode:
            self.popup.set_loading(False)
            return
        self.popup.set_loading(True)
        self._search_timer = self.set_timer(0.16, lambda: self._start_search(Path(root), candidate.query))

    def _show_commands(self) -> None:
        if self._completion is None:
            return
        self.popup.set_query(self._completion.query)
        catalog = self._catalog or []
        if self.attachments_available:
            catalog = [CompletionItem("/attach", hint="Adjuntar archivo"), *catalog]
        self.popup.set_candidates(catalog)
        self.popup.set_loading(self._catalog is None and not self.attachments_available)

    def ensure_command_catalog(self) -> None:
        if self.is_mounted and self._scope and self._catalog is None and self._catalog_timer is None:
            self._request_commands()

    def _request_commands(self) -> None:
        if not self._scope:
            self.popup.set_loading(False)
            return
        try:
            # El ACK trae id; commands.catalog es un snapshot sin id.
            self.host._bridge.send("commands.list", conversation_id=self._scope)
        except (AttributeError, RuntimeError):
            self._commands_unavailable()
            return
        self._catalog_timer = self.set_timer(5, self._commands_unavailable)

    def consume_catalog_error(self, event: dict[str, Any]) -> bool:
        """El catalogo legacy falla sin id; no es un error del turno de chat."""
        if event.get("type") != "error" or event.get("id") is not None or event.get("turn_id"):
            return False
        message = event.get("message")
        if not isinstance(message, str) or not (
            message == "Servicio de comandos no disponible" or message.startswith("commands.list:")
        ):
            return False
        if self._catalog_timer is not None:
            self._catalog_timer.stop()
        self._commands_unavailable()
        return True

    def _commands_unavailable(self) -> None:
        self._catalog_timer = None
        if self._completion is not None and self._completion.kind == "command":
            self.popup.set_loading(False)
            self.notify("Catalogo de comandos no disponible", severity="warning")

    def _start_search(self, root: Path, query: str) -> None:
        self._search_timer = None
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nexo-tui-completion")
        generation = self._generation
        future = self._executor.submit(_search_paths, root, query, self._cancel)
        self._future = future

        def deliver(done: Future[list[str]]) -> None:
            if not done.cancelled():
                error = done.exception()
                self.post_message(_PathsReady(generation, [] if error else done.result()))

        future.add_done_callback(deliver)

    @on(_PathsReady)
    def _show_paths(self, message: _PathsReady) -> None:
        if message.generation != self._generation or self._completion is None:
            return
        marker = "@" if self._completion.kind == "file" else ""
        self.popup.set_query("")
        self.popup.set_candidates([CompletionItem(marker + path, path) for path in message.paths])
        self.popup.set_loading(False)

    def _cancel_search(self) -> None:
        self._generation += 1
        self._cancel.set()
        self._cancel = Event()
        if self._search_timer is not None:
            self._search_timer.stop()
            self._search_timer = None
        if self._future is not None:
            self._future.cancel()
            self._future = None

    def close_completion(self) -> None:
        self._cancel_search()
        self._completion = None
        self.popup.display = False
        self.popup.set_candidates([])
        self.popup.set_loading(False)

    def move_completion(self, delta: int) -> bool:
        if self._completion is None or self.popup.selected is None:
            return False
        self.popup.move_cursor(delta)
        return True

    def accept_completion(self, *, for_enter: bool = False) -> bool:
        item, candidate = self.popup.selected, self._completion
        if item is None or candidate is None:
            return False
        if (
            for_enter
            and candidate.kind == "command"
            and any(entry.value == candidate.query for entry in self._catalog or ())
        ):
            return False
        return self._insert_completion(item)

    def _insert_completion(self, item: CompletionItem) -> bool:
        candidate = self._completion
        if candidate is None or candidate != _completion_at_cursor(self.editor):
            return False
        value = item.value
        if " " in value and candidate.kind != "command":
            marker = "@" if value.startswith("@") else ""
            value = marker + '"' + value[len(marker) :].replace('"', '\\"') + '"'
        self.close_completion()
        self.editor.replace(value + " ", candidate.start, candidate.end)
        self.editor.focus()
        return True

    @on(CompletionPopup.Accepted)
    def _completion_accepted(self, event: CompletionPopup.Accepted) -> None:
        self._insert_completion(event.item)

    @on(CompletionPopup.Dismissed)
    def _completion_dismissed(self) -> None:
        self.close_completion()
        self.editor.focus()


@registrar_pantalla
class ChatSection(TerminalSection):
    section_id = "chat"
    title = "Chat"
    navigation_number = 2
    shortcuts = "Esc Detener · Ctrl+K Comandos · F3 Bandeja · Ctrl+B Panel · F1 Ayuda"
    event_types = ("commands.catalog", "conversation.*", "permission.change", "turn.details")

    def __init__(self) -> None:
        super().__init__()
        self.controls = ChatControls()
        self._turn_id = ""
        self._phases: list[StepRow] = []
        self._started_at = 0.0
        self._steps: TurnSteps | None = None
        self._tool_count = 0
        self._outcome = ""

    def compose(self) -> ComposeResult:
        previous = Button("Cargar anteriores", id="history-older", compact=True)
        previous.display = False
        yield previous
        yield VerticalScroll(id="chat")

    def show_history_cursor(self, cursor: str | None, *, disabled: bool) -> None:
        # El contenedor puede estar montado antes que su hijo (o al desmontarlo).
        if not self.query("#history-older"):
            return
        button = self.query_one("#history-older", Button)
        button.display = cursor is not None
        button.disabled = disabled

    @on(Button.Pressed, "#history-older")
    def load_history(self) -> None:
        cast("TerminalFaceApp", self.app).conversations.load_older()

    def render_history(self, messages: list[dict[str, Any]], *, reset: bool) -> None:
        chat = self.query_one("#chat", VerticalScroll)
        widgets: list[ChatMessage | MarkdownMessage | TurnSteps | ToolRow] = []
        for item in messages:
            if item["role"] == "user":
                widgets.append(ChatMessage(f"tu > {item['content']}", classes="user"))
                continue
            widgets.append(MarkdownMessage(item["content"], classes="assistant"))
            trace = safe_turn_trace(item.get("turn_trace"))
            if trace is None:
                continue
            phases = trace["phases"]
            if phases:
                final = self._trace_tone(trace["status"], trace.get("outcome", ""))
                timestamps = [phase["at"] for phase in phases] + [trace["ended_at"]]
                steps = TurnSteps(
                    [
                        StepRow(
                            final if index == len(phases) - 1 else "ok",
                            terminal_literal(phase["stage"]),
                            terminal_literal(phase["message"]),
                            seconds=max(0, timestamps[index + 1] - timestamps[index]) / 1000,
                        )
                        for index, phase in enumerate(phases)
                    ]
                )
                steps.set_expanded(False)
                widgets.append(steps)
            widgets.extend(
                self._tool_row(tool["name"], {**tool, "args": {"path": tool["target"]}}) for tool in trace["tools"]
            )
        if reset:
            chat.remove_children()
            self._turn_id = ""
            if widgets:
                chat.mount(*widgets)
            self.call_after_refresh(chat.scroll_end, animate=False)
        elif widgets:
            first = next(iter(chat.children), None)
            chat.mount(*widgets, before=first)

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        self.controls.bridge_event(event)

    def begin_trace(self, turn_id: str) -> None:
        if turn_id == self._turn_id:
            return
        self._turn_id = turn_id
        self._phases = []
        self._steps = None
        self._tool_count = 0
        self._outcome = ""

    def _mount_trace(self, widget: TurnSteps | ToolRow) -> None:
        try:
            chat = self.query_one("#chat", VerticalScroll)
        except NoMatches:
            return
        draft = next(iter(chat.query(".draft")), None)
        if draft is not None and draft.parent is chat:
            chat.mount(widget, before=draft)
        else:
            chat.mount(widget)
        self.call_after_refresh(chat.scroll_end, animate=False)

    def record_phase(self, event: dict[str, Any]) -> None:
        stage = terminal_literal(str(event.get("stage") or "")[:64])
        if not stage:
            return
        detail = terminal_literal(str(event.get("message") or "")[:240]).replace("\n", " ").replace("\t", " ")
        now = time.monotonic()
        if self._phases:
            last = self._phases[-1]
            self._phases[-1] = replace(last, status="ok", seconds=now - self._started_at)
        self._phases = self._phases[-(_MAX_PHASES - 1) :] + [StepRow("running", stage, detail)]
        self._started_at = now
        if self._steps is None:
            self._steps = TurnSteps(self._phases)
            self._steps.set_expanded(False)
            self._mount_trace(self._steps)
        else:
            self._steps.set_steps(self._phases)

    def record_tool(self, event: dict[str, Any]) -> None:
        result = event.get("result")
        name = event.get("name")
        if not isinstance(result, dict) or not isinstance(name, str) or self._tool_count >= _MAX_TOOLS:
            return
        self._tool_count += 1
        self._mount_trace(self._tool_row(name, result))

    @staticmethod
    def _tool_row(name: str, result: dict[str, Any]) -> ToolRow:
        status = str(result.get("status") or "desconocido")
        tone = "ok" if status in {"ok", "success"} else "bad" if status in {"failed", "error", "blocked"} else "pending"
        args = result.get("args")
        target = args.get("path", "") if isinstance(args, dict) else ""
        duration = result.get("duration_ms")
        seconds = duration / 1000 if type(duration) is int and 0 <= duration <= 10**9 else None
        lines = [
            line
            for key in ("output", "error", "blocked_reason")
            if isinstance(output := result.get(key), str)
            for line in output[:1600].splitlines()[:8]
        ]
        return ToolRow(tone, name[:128], str(target)[:180], status, seconds, detail=lines)

    def record_outcome(self, event: dict[str, Any]) -> None:
        self._outcome = str(event.get("outcome") or "")

    @staticmethod
    def _trace_tone(status: str, outcome: str) -> str:
        if status == "error" or outcome in {"unsafe", "validation_blocked", "provider_unavailable"}:
            return "bad"
        if status == "ok" and outcome in {"", "ok"}:
            return "ok"
        return "pending"

    def end_trace(self, status: str) -> None:
        if self._steps is not None and self._phases:
            tone = self._trace_tone(status, self._outcome)
            self._phases[-1] = replace(self._phases[-1], status=tone, seconds=time.monotonic() - self._started_at)
            self._steps.set_steps(self._phases)
        self._turn_id = ""
        self._steps = None
        self._phases = []
