"""Procesos de la conversacion: un stream de salida, acotado y siempre inerte."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, OptionList, Static

from nexo.terminal.theme import _FACE_THEME as T
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp

MAX_LOG_LINES = 500
MAX_LINE_CHARS = 1000
PROCESS_END = frozenset({"exited", "cancelled", "failed"})


class ProcessesPane(Vertical):
    """El stream del bridge incluye todos los procesos; solo se pinta el elegido.

    Guardamos el scope y el id antes de encolar. Cerrar antes del ACK tambien
    envia unsubscribe: la reserva ordenada del bridge impide resucitar el stream.
    """

    DEFAULT_CSS = f"""
    ProcessesPane {{ width: 1fr; height: 1fr; background: {T.main}; color: {T.text}; }}
    ProcessesPane .proc-heading {{ height: 1; text-style: bold; }}
    ProcessesPane Horizontal {{ height: 1; }}
    ProcessesPane Button {{ height: 1; min-height: 1; border: none; min-width: 0;
        width: auto; padding: 0 1; color: {T.text}; background: {T.panel2}; }}
    ProcessesPane Button:focus {{ color: {T.bg}; background: {T.accent}; }}
    ProcessesPane OptionList {{ height: 3; padding: 0; border: none;
        color: {T.text}; background: {T.main}; }}
    ProcessesPane OptionList:focus {{ border: none; padding: 0; background-tint: transparent; }}
    ProcessesPane OptionList > .option-list--option-highlighted,
    ProcessesPane OptionList:focus > .option-list--option-highlighted {{ color: {T.text}; background: {T.accw}; }}
    ProcessesPane VerticalScroll {{ height: 1fr; }}
    ProcessesPane #process-logs {{ height: auto; color: {T.text}; background: {T.main}; }}
    ProcessesPane #process-status {{ height: auto; max-height: 2; color: {T.muted}; }}
    ProcessesPane.compact .proc-heading {{ display: none; }}
    ProcessesPane.compact OptionList {{ height: 1; }}
    ProcessesPane.compact #process-status {{ height: 1; max-height: 1; }}
    """

    def __init__(self) -> None:
        super().__init__(id="mission-processes")
        self.scope = ""
        self.stream_scope = ""
        self.stream_id = ""
        self.selected = ""
        self.rows: list[dict[str, Any]] = []
        self.lines: deque[str] = deque(maxlen=MAX_LOG_LINES)
        self.sequence = -1
        self.dropped = 0
        self.follow = True
        self.list_pending = False

    @property
    def host(self) -> TerminalFaceApp:
        return cast("TerminalFaceApp", self.app)

    def compose(self) -> ComposeResult:
        yield Static("PROCESOS", classes="proc-heading", markup=False)
        yield OptionList(id="process-list", markup=False)
        with Horizontal():
            yield Button("Actualizar", id="process-refresh")
            yield Button("Cerrar log", id="process-close")
            yield Button("Fijar", id="process-follow")
        yield Static("Sin procesos", id="process-status", markup=False)
        with VerticalScroll(id="process-scroll"):
            yield Static("", id="process-logs", markup=False)

    def refresh_list(self) -> None:
        if self.list_pending or not self.scope:
            return
        self.list_pending = True

        def done(event: dict[str, Any]) -> None:
            self.list_pending = False
            if event.get("conversation_id", self.scope) != self.scope:
                return
            if event.get("type") == "error":
                self.status("Error al consultar procesos: " + str(event.get("message", "")))
                self.close_log()
            else:
                self.accept_snapshot(event)

        try:
            self.host.shell.requests.submit(
                lambda: self.host._bridge.send("proc.list", conversation_id=self.scope),
                done,
                responses=("mission.extras.snapshot",),
            )
        except RuntimeError:
            self.list_pending = False
            self.status("Bridge no disponible")

    def on_resize(self) -> None:
        compact = self.host.size.width < 84
        self.set_class(compact, "compact")
        if self.query("#process-refresh"):
            self.query_one("#process-refresh", Button).label = "Lista" if compact else "Actualizar"
            self.query_one("#process-close", Button).label = "Cerrar" if compact else "Cerrar log"

    def accept_snapshot(self, event: dict[str, Any]) -> None:
        extra = event.get("extras")
        if not isinstance(extra, dict) or extra.get("kind") != "processes":
            return
        raw = extra.get("rows")
        if not extra.get("available") or not isinstance(raw, list):
            self.close_log()
            self.rows = []
            self.query_one("#process-list", OptionList).clear_options()
            self.status("Procesos no disponibles: " + str(extra.get("reason") or "respuesta invalida"))
            return
        self.rows = [r for r in raw[:24] if isinstance(r, dict) and isinstance(r.get("id"), str)]
        listing = self.query_one("#process-list", OptionList)
        listing.clear_options().add_options(
            Text(terminal_literal(f"{r.get('state', 'unknown')} · {r.get('command', '')}")) for r in self.rows
        )
        self.host.shell.show_processes(event)
        if not self.rows:
            self.status("Sin procesos")
        current = next((r for r in self.rows if r["id"] == self.selected), None)
        if self.selected and (current is None or current.get("state") in PROCESS_END):
            self.close_log()

    def set_scope(self, scope: str) -> None:
        if scope == self.scope:
            return
        self.close_log()
        self.scope = scope
        self.list_pending = False
        self.rows = []
        self.lines.clear()
        self.selected = ""
        self.query_one("#process-list", OptionList).clear_options()
        self.paint_log()

    @on(OptionList.OptionSelected, "#process-list")
    def select_process(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option_index < len(self.rows):
            self.open_process(self.rows[event.option_index])

    def open_process(self, row: dict[str, Any]) -> None:
        self.close_log()
        self.selected = str(row["id"])
        self.lines.clear()
        self.sequence = -1
        self.dropped = 0
        self.append_lines([str(row.get("log_tail", ""))])
        if row.get("state") != "running":
            self.status(
                "Proceso terminado; cola disponible" if row.get("state") in PROCESS_END else "Estado desconocido"
            )
            return
        self.stream_scope, self.stream_id = self.scope, "tui-" + uuid4().hex
        expected = self.stream_id
        self.status("Conectando salida...")

        def subscribed(event: dict[str, Any]) -> None:
            if self.stream_id != expected:
                return
            if event.get("type") == "error" or event.get("active") is not True:
                self.close_log()
                self.status("No se pudo seguir el proceso")
            else:
                self.status("Salida en vivo · maximo 500 lineas")

        try:
            self.host.shell.requests.submit(
                lambda: self.host._bridge.send("proc.subscribe", conversation_id=self.stream_scope, stream_id=expected),
                subscribed,
                responses=("proc.stream.status",),
            )
        except RuntimeError:
            self.close_log()
            self.status("Bridge no disponible")

    def receive_output(self, event: dict[str, Any]) -> None:
        if (
            not self.stream_id
            or event.get("stream_id") != self.stream_id
            or event.get("conversation_id") != self.stream_scope
            or event.get("proc_id") != self.selected
        ):
            return
        sequence = event.get("sequence")
        if type(sequence) is not int or sequence <= self.sequence:
            return
        self.sequence = sequence
        lines = event.get("lines")
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            self.close_log()
            self.status("Salida invalida; seguimiento cerrado")
            return
        dropped = event.get("dropped")
        self.dropped += dropped if type(dropped) is int and dropped > 0 else 0
        self.append_lines(lines)
        if event.get("state") in PROCESS_END:
            self.close_log()
            self.status(f"{event['state']} · salida {event.get('exit_code')} · omitidas {self.dropped}")
        elif event.get("state") != "running":
            self.close_log()
            self.status("Estado desconocido; seguimiento cerrado")
        elif self.dropped:
            self.status(f"Salida en vivo · omitidas por bridge {self.dropped}")

    def append_lines(self, lines: list[str]) -> None:
        for line in lines[-MAX_LOG_LINES:]:
            # Limitar tambien bytes por evento y por linea antes de renderizar.
            for part in terminal_literal(line[:MAX_LINE_CHARS]).splitlines()[:MAX_LOG_LINES]:
                self.lines.append(part[:MAX_LINE_CHARS])
        self.paint_log()

    def paint_log(self) -> None:
        self.query_one("#process-logs", Static).update("\n".join(self.lines))
        if self.follow:
            self.query_one("#process-scroll", VerticalScroll).scroll_end(animate=False)

    def status(self, text: str) -> None:
        self.query_one("#process-status", Static).update(terminal_literal(text))

    def close_log(self) -> None:
        scope, stream = self.stream_scope, self.stream_id
        self.stream_id = self.stream_scope = ""
        if stream:
            try:
                self.host._bridge.send("proc.unsubscribe", conversation_id=scope, stream_id=stream)
            except RuntimeError:
                # El cierre efectivo de BridgeSession retira tambien su listener.
                pass

    def on_unmount(self) -> None:
        self.close_log()

    @on(Button.Pressed)
    def buttons(self, event: Button.Pressed) -> None:
        if event.button.id == "process-refresh":
            self.refresh_list()
        elif event.button.id == "process-close":
            self.close_log()
            self.status("Seguimiento cerrado")
        elif event.button.id == "process-follow":
            self.follow = not self.follow
            event.button.label = "Fijar" if self.follow else "Seguir"
            self.paint_log()
        else:
            return
        event.stop()
