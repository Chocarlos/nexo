"""Dialogos de permisos, carpeta y herramientas del bridge de la TUI."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Button, Input, Select, Static

import nexo.bridge.protocol as protocol
from nexo.permission_policy import AUTOMATIC_MODE_WARNING
from nexo.terminal.palette import registrar_comando
from nexo.terminal.theme.styles import _FACE_THEME as theme
from nexo.terminal_theme import terminal_literal

_PERMISSION_LABELS = {"ask": "Preguntar", "accept_edits": "Aceptar ediciones", "automatic": "Automatico"}
_CONSEQUENCES = {
    "ask": "El runtime pide confirmacion antes de ejecutar o modificar archivos.",
    "accept_edits": "Permite ediciones ordinarias dentro de las carpetas activas. Borrados y sobrescrituras requieren confirmacion.",
    "automatic": AUTOMATIC_MODE_WARNING,
}
_TOOL_LABELS = {
    "list_roots": "Listar carpetas activas",
    "read_file": "Leer un archivo",
    "run_tests": "Ejecutar pruebas de un archivo",
}
_FOLDER_ACTIONS = {
    protocol.REQ_WORKING_DIRECTORY_ADD: ("Anadir carpeta", "add_working_directory"),
    protocol.REQ_PROJECT_OPEN: ("Abrir como proyecto", "open_as_project"),
}


def _active_scope(app: Any) -> str:
    try:
        return str(app._bridge.active_conversation_id)
    except (AttributeError, RuntimeError):
        return ""


class _BridgeDialog(ModalScreen[None]):
    BINDINGS = [("escape", "close", "Cerrar")]
    DEFAULT_CSS = f"""
    _BridgeDialog {{ align: center middle; background: {theme.scrim}; }}
    _BridgeDialog .s9-dialog {{
        width: 66; max-width: 96%; height: auto; max-height: 96%;
        padding: 0 1; border: round {theme.line2}; background: {theme.panel}; color: {theme.text};
    }}
    _BridgeDialog .s9-dialog-title {{ height: 1; text-style: bold; color: {theme.text}; }}
    _BridgeDialog .s9-body {{ height: auto; max-height: 16; }}
    _BridgeDialog .s9-body Static {{ height: auto; }}
    _BridgeDialog .s9-actions {{ height: 3; }}
    _BridgeDialog .s9-actions Button {{ width: 1fr; min-width: 0; padding: 0 1; }}
    """

    def __init__(self, scope: str) -> None:
        super().__init__()
        self.scope = scope
        self.waiting = False

    @property
    def host(self) -> Any:
        return self.app

    def action_close(self) -> None:
        if not self.waiting:
            self.dismiss(None)

    @on(Button.Pressed, "#s9-close")
    def _close_button(self) -> None:
        self.action_close()

    def _status(self, value: str) -> None:
        self.query_one("#s9-status", Static).update(terminal_literal(value))

    def _same_scope(self) -> bool:
        return bool(self.scope) and _active_scope(self.host) == self.scope


class PermissionDialog(_BridgeDialog):
    """Un clic separado confirma el modo y sus consecuencias."""

    def __init__(self, scope: str, current: str) -> None:
        super().__init__(scope)
        self.current = current
        self._mode = ""
        self._acked = False
        self._requires_choice = False
        self._timer: Timer | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="s9-dialog"):
            yield Static("Permisos de la conversacion", classes="s9-dialog-title", markup=False)
            yield Select(
                ((label, mode) for mode, label in _PERMISSION_LABELS.items()),
                value=self.current if self.current in _PERMISSION_LABELS else Select.BLANK,
                id="s9-mode",
            )
            with VerticalScroll(classes="s9-body"):
                yield Static("Selecciona el modo y revisa sus efectos.", id="s9-consequences", markup=False)
                yield Static("", id="s9-status", markup=False)
            with Horizontal(classes="s9-actions"):
                yield Button("Cerrar", id="s9-close")
                yield Button("Confirmar cambio", id="s9-apply", variant="primary", disabled=True)
                yield Button("Interrumpir", id="s9-interrupt")
                yield Button("Proximo turno", id="s9-next")

    def on_mount(self) -> None:
        self._paint()
        self.call_after_refresh(self.query_one("#s9-close").focus)

    @on(Select.Changed, "#s9-mode")
    def _pick(self, event: Select.Changed) -> None:
        mode = event.value
        self._mode = str(mode) if isinstance(mode, str) and mode in _PERMISSION_LABELS else ""
        self._requires_choice = False
        self.query_one("#s9-consequences", Static).update(_CONSEQUENCES.get(self._mode, "Selecciona un modo."))
        self._paint()

    def _paint(self) -> None:
        self.query_one("#s9-mode", Select).disabled = self.waiting or self._requires_choice
        self.query_one("#s9-close", Button).disabled = self.waiting
        self.query_one("#s9-apply", Button).disabled = (
            not self._mode or self._mode == self.current or self.waiting or self._requires_choice
        )
        for selector in ("#s9-interrupt", "#s9-next"):
            button = self.query_one(selector, Button)
            button.display = self._requires_choice
            button.disabled = self.waiting

    @on(Button.Pressed, "#s9-apply")
    def _apply(self) -> None:
        self._send("")

    @on(Button.Pressed, "#s9-interrupt")
    def _interrupt(self) -> None:
        self._send("interrupt_now")

    @on(Button.Pressed, "#s9-next")
    def _next(self) -> None:
        self._send("next_turn")

    def _send(self, apply: str) -> None:
        if self.waiting or not self._mode or self._mode == self.current or bool(apply) != self._requires_choice:
            return
        if not self._same_scope():
            self._status("La conversacion cambio. Cierra el dialogo y vuelve a abrirlo.")
            return
        mode = self._mode
        fields: dict[str, Any] = {"mode": mode, "warning_accepted": mode == "automatic"}
        if apply:
            fields["apply"] = apply
        self.waiting, self._acked = True, False
        self._status("Esperando confirmacion del bridge...")
        self._paint()
        try:
            self.host.shell.requests.submit(
                lambda: self.host._bridge.send(protocol.REQ_PERMISSION_SET, conversation_id=self.scope, **fields),
                self._accepted,
                responses=(protocol.EVT_ACK, protocol.EVT_BUSY),
            )
            self._timer = self.set_timer(16, self._timeout)
        except (OSError, RuntimeError, ValueError) as exc:
            self._done(str(exc))

    def _accepted(self, event: dict[str, Any]) -> None:
        if event["type"] == protocol.EVT_ACK:
            self._acked = True
        else:
            self._done(str(event.get("message") or "Conversacion ocupada."))

    def receive_permission_event(self, event: dict[str, Any]) -> None:
        # El protocolo confirma el resultado con un evento sin id, despues del ACK.
        if not self.waiting or not self._acked or event.get("conversation_id") != self.scope:
            return
        kind = event["type"]
        if kind == protocol.EVT_ERROR and not event.get("id"):
            self._done(str(event.get("message") or "El bridge rechazo el cambio."))
        if event.get("mode") != self._mode:
            return
        if kind == protocol.EVT_PERMISSION_WARNING:
            self._done(str(event.get("warning") or "El bridge requiere confirmar la advertencia."))
        elif kind == protocol.EVT_PERMISSION_CHANGE:
            status = event.get("status")
            if status == "applied":
                self.current = self._mode
                self._done(f"Permiso aplicado: {_PERMISSION_LABELS[self.current]}.")
            elif status == "requires_decision":
                choices = event.get("choices", ())
                if isinstance(choices, (list, tuple)) and set(choices) == {"interrupt_now", "next_turn"}:
                    self._done("Hay trabajo activo. Elige cuando reducir los permisos.", requires_choice=True)
                else:
                    self._done("El bridge devolvio opciones de cambio desconocidas.")
            elif status == "pending_next_turn":
                self._done("Cambio programado para el proximo turno.")
            else:
                self._done("El bridge devolvio un estado de permisos desconocido.")

    def _timeout(self) -> None:
        self._done("El bridge no confirmo el cambio. Revisa el permiso actual antes de reintentar.")

    def _done(self, message: str, *, requires_choice: bool = False) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self.waiting = False
        self._requires_choice = requires_choice
        self._status(message)
        self._paint()


@dataclass(frozen=True)
class _Grant:
    approval_id: str
    operation: str
    strict: bool
    token: str


class ToolDialog(_BridgeDialog):
    """Conserva operacion y argumentos exactos durante toda la confirmacion."""

    def __init__(self, scope: str, operation: str) -> None:
        super().__init__(scope)
        self.operation = operation
        self._grant: _Grant | None = None
        self._awaiting_release = False
        self._fields: dict[str, Any] | None = None
        self._name = ""
        self._complete = False
        self._timer: Timer | None = None

    def compose(self) -> ComposeResult:
        folder = _FOLDER_ACTIONS.get(self.operation)
        with Vertical(classes="s9-dialog"):
            yield Static(folder[0] if folder else "Ejecutar herramienta", classes="s9-dialog-title", markup=False)
            if folder is None:
                yield Select(((label, name) for name, label in _TOOL_LABELS.items()), id="s9-tool")
            yield Input(placeholder="Ruta absoluta de la carpeta" if folder else "Ruta del archivo", id="s9-path")
            with VerticalScroll(classes="s9-body"):
                yield Static(
                    "La carpeta cambiara el alcance de la conversacion. Revisa la ruta antes de confirmar."
                    if folder
                    else "Selecciona una herramienta y revisa los argumentos antes de enviarla.",
                    id="s9-status",
                    markup=False,
                )
                yield Static("", id="s9-token-label", markup=False)
            yield Input(placeholder="Teclea el token exacto", id="s9-token")
            with Horizontal(classes="s9-actions"):
                yield Button("Cerrar", id="s9-close")
                yield Button("Revisar" if folder else "Ejecutar", id="s9-tool-send", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#s9-token", Input).display = False
        self._paint()
        self.call_after_refresh(self.query_one("#s9-close").focus)

    @on(Select.Changed, "#s9-tool")
    @on(Input.Changed, "#s9-path")
    @on(Input.Changed, "#s9-token")
    def _edited(self) -> None:
        self._paint()

    def _paint(self) -> None:
        grant = self._grant
        locked = self.waiting or grant is not None or self._complete
        path = self.query_one("#s9-path", Input)
        path.disabled = locked
        token = self.query_one("#s9-token", Input)
        token.display = bool(grant and grant.strict and not self._complete)
        token.disabled = self.waiting
        self.query_one("#s9-close", Button).disabled = self.waiting
        tool = self.query("#s9-tool").first(Select) if self.query("#s9-tool") else None
        name = tool.value if tool else ""
        if tool:
            tool.disabled = locked
            path.display = name != "list_roots"
            path.placeholder = "Ruta relativa del test en el proyecto" if name == "run_tests" else "Ruta del archivo"
        send = self.query_one("#s9-tool-send", Button)
        valid = (tool is None and bool(path.value.strip())) or (
            isinstance(name, str) and name in _TOOL_LABELS and (name == "list_roots" or bool(path.value.strip()))
        )
        if grant is not None:
            send.label = "Confirmar"
            valid = not grant.strict or token.value == grant.token
        send.disabled = self.waiting or self._complete or not valid

    @on(Button.Pressed, "#s9-tool-send")
    def _send(self) -> None:
        if self.query_one("#s9-tool-send", Button).disabled:
            return
        if not self._same_scope():
            self._finish("La conversacion cambio. Cierra el dialogo y vuelve a abrirlo.")
            return
        path = self.query_one("#s9-path", Input).value.strip()
        if self._fields is None:
            if self.operation in _FOLDER_ACTIONS:
                self._name = _FOLDER_ACTIONS[self.operation][1]
                self._fields = {"path": path}
            else:
                self._name = str(self.query_one("#s9-tool", Select).value)
                args: dict[str, object] = {"paths": [path]} if self._name == "run_tests" else {"path": path}
                self._fields = {"name": self._name, "args": {} if self._name == "list_roots" else args}
        fields = dict(self._fields)
        grant = self._grant
        if grant is not None:
            fields.update(approval_id=grant.approval_id, turn_id=grant.operation)
            if grant.strict:
                typed = self.query_one("#s9-token", Input).value
                if typed != grant.token:
                    return
                fields["confirmation_token"] = typed
        self.waiting = True
        self._status("Esperando resultado del bridge...")
        self._paint()
        try:
            self.host.shell.requests.submit(
                lambda: self._enqueue(fields),
                self._received,
                responses=(protocol.EVT_TOOL_RESULT, protocol.EVT_BUSY),
                timeout=30,
            )
            self._timer = self.set_timer(31, lambda: self._finish("El bridge no confirmo el resultado."))
        except (OSError, RuntimeError, ValueError) as exc:
            self._finish(str(exc))

    def _enqueue(self, fields: dict[str, Any]) -> str:
        bridge = self.host._bridge
        if self.operation == protocol.REQ_WORKING_DIRECTORY_ADD:
            return str(bridge.send(protocol.REQ_WORKING_DIRECTORY_ADD, conversation_id=self.scope, **fields))
        if self.operation == protocol.REQ_PROJECT_OPEN:
            return str(bridge.send(protocol.REQ_PROJECT_OPEN, conversation_id=self.scope, **fields))
        if self.operation == protocol.REQ_TOOL_RUN:
            return str(bridge.send(protocol.REQ_TOOL_RUN, conversation_id=self.scope, **fields))
        raise ValueError("Operacion de herramienta desconocida")

    def _received(self, event: dict[str, Any]) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if not self.is_mounted or self._complete:
            return
        result = event.get("result")
        if event["type"] == protocol.EVT_BUSY:
            if self._grant is None:
                self._fields = None
            self.waiting = False
            self._status("Conversacion ocupada. La solicitud no se ejecuto.")
            self._paint()
            return
        if event.get("name") != self._name or not isinstance(result, Mapping):
            self._finish(str(event.get("message") or "Resultado de herramienta invalido."))
            return
        if result.get("requires_approval") is True:
            approval_id, operation = result.get("approval_id"), event.get("turn_id")
            strict, token = result.get("confirm_strict"), result.get("confirmation_token")
            if (
                not isinstance(approval_id, str)
                or not approval_id
                or not isinstance(operation, str)
                or not operation
                or type(strict) is not bool
                or strict
                and (not isinstance(token, str) or not token)
            ):
                self._finish("El bridge no entrego un grant valido. No se puede confirmar.")
                return
            self._grant = _Grant(approval_id, operation, strict, token if strict and isinstance(token, str) else "")
            # tool.result se emite antes de que BridgeSession libere el worker.
            self._awaiting_release = True
            self._timer = self.set_timer(16, lambda: self._finish("El bridge no habilito la confirmacion."))
            self.query_one("#s9-token", Input).value = ""
            self.query_one("#s9-token-label", Static).update(
                terminal_literal(f"Token: {self._grant.token}") if strict else ""
            )
            subject = f"\nCarpeta: {self._fields.get('path')}" if self._fields and "path" in self._fields else ""
            self._status(str(result.get("output") or "La herramienta requiere aprobacion.") + subject)
            self._paint()
            return
        if result.get("status") == "ok":
            self._grant = None
            self._finish(str(result.get("output") or "Operacion confirmada por el bridge."))
        else:
            self._finish(str(result.get("output") or result.get("blocked_reason") or "Operacion no confirmada."))

    def receive_tool_event(self, event: dict[str, Any]) -> None:
        grant = self._grant
        if (
            not self._awaiting_release
            or not self.waiting
            or self._complete
            or grant is None
            or event.get("type") != protocol.EVT_RUNTIME_STATUS
            or event.get("conversation_id") != self.scope
            or event.get("operation_id") != grant.operation
            or event.get("status") != protocol.RUNTIME_AWAITING_APPROVAL
        ):
            return
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._awaiting_release = False
        self.waiting = False
        self._paint()

    def _finish(self, message: str) -> None:
        self._awaiting_release = False
        self._complete, self.waiting = True, False
        self._status(message[:6000])
        self._paint()

    def action_close(self) -> None:
        if self.waiting:
            return
        if self._grant is not None and self._same_scope():
            try:
                self.host._bridge.send(protocol.REQ_CANCEL, conversation_id=self.scope, turn_id=self._grant.operation)
            except (OSError, RuntimeError, ValueError) as exc:
                self._status(str(exc))
                return
        super().action_close()


def request_patch_list(app: Any, receive: Callable[[dict[str, Any]], None]) -> str:
    """Cliente de solo lectura, compartido con la pantalla Revision (S10)."""
    scope = _active_scope(app)
    if not scope:
        raise RuntimeError("El bridge aun no esta listo.")
    request_id = app.shell.requests.submit(
        lambda: app._bridge.send("patch.list", conversation_id=scope),
        receive,
        responses=("mission.extras.snapshot", protocol.EVT_BUSY),
    )
    return str(request_id)


class PatchListDialog(_BridgeDialog):
    def compose(self) -> ComposeResult:
        with Vertical(classes="s9-dialog"):
            yield Static("Parches de la conversacion", classes="s9-dialog-title", markup=False)
            with VerticalScroll(classes="s9-body"):
                yield Static("Consultando al bridge...", id="s9-status", markup=False)
            yield Button("Cerrar", id="s9-close")

    def on_mount(self) -> None:
        try:
            request_patch_list(self.host, self._received)
        except (OSError, RuntimeError, ValueError) as exc:
            self._status(str(exc))

    def _received(self, event: dict[str, Any]) -> None:
        if not self.is_mounted or not self._same_scope():
            return
        extra = event.get("extras")
        if not isinstance(extra, Mapping) or extra.get("kind") != "patches":
            self._status(str(event.get("message") or "El bridge no devolvio un listado de parches."))
            return
        rows = extra.get("rows", ())
        lines = (
            [
                f"{row.get('patch_id')} · {row.get('file_count')} archivo(s) · {row.get('rollback_status')}"
                for row in rows
                if isinstance(row, Mapping)
            ]
            if isinstance(rows, (list, tuple))
            else []
        )
        reason = extra.get("reason")
        if reason:
            lines.append(str(reason))
        if extra.get("truncated") is True:
            lines.append("Listado parcial.")
        self._status("\n".join(lines) or "Sin parches registrados para esta conversacion.")


def open_permissions(app: Any, current: str = "") -> None:
    scope = _active_scope(app)
    if scope:
        if not current:
            engine_scope = getattr(app._engine, "conversation_scope", None)
            if getattr(engine_scope, "conversation_id", None) == scope:
                current = getattr(getattr(engine_scope, "permission_mode", None), "value", "")
        app.push_screen(PermissionDialog(scope, current))
    else:
        app.notify("El bridge aun no esta listo.", severity="warning")


def _open_tool(app: Any, operation: str) -> None:
    scope = _active_scope(app)
    if scope:
        app.push_screen(ToolDialog(scope, operation))
    else:
        app.notify("El bridge aun no esta listo.", severity="warning")


registrar_comando("permisos-dialogo", "Permisos", "Cambiar el modo de permisos", open_permissions)
registrar_comando(
    "anadir-carpeta",
    "Anadir carpeta",
    "Ampliar las carpetas de la conversacion",
    lambda app: _open_tool(app, protocol.REQ_WORKING_DIRECTORY_ADD),
)
registrar_comando(
    "abrir-proyecto",
    "Abrir como proyecto",
    "Cambiar el proyecto de la conversacion",
    lambda app: _open_tool(app, protocol.REQ_PROJECT_OPEN),
)
registrar_comando(
    "ejecutar-herramienta",
    "Ejecutar herramienta",
    "Abrir una herramienta del bridge",
    lambda app: _open_tool(app, protocol.REQ_TOOL_RUN),
)
registrar_comando(
    "listar-parches",
    "Parches de la conversacion",
    "Consultar parches observados por esta conversacion",
    lambda app: app.push_screen(PatchListDialog(_active_scope(app))),
)
