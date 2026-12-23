"""Panel del compositor para preparar, cancelar, quitar y corregir adjuntos."""

from __future__ import annotations

import itertools
import os
from pathlib import Path
from string import Template
from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, TextArea

import nexo.bridge.protocol as protocol
from nexo.terminal.attachments import (
    AttachmentController,
    AttachmentItem,
)
from nexo.terminal.palette import registrar_comando
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.extensions import BridgeRequests
from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal.widgets.completion_popup import CompletionItem, CompletionPopup
from nexo.terminal_theme import terminal_literal

#: Entradas de directorio inspeccionadas para el autocompletado de rutas.
_PATH_SCAN_LIMIT = 100
#: Opciones de ruta ofrecidas como maximo.
_PATH_CANDIDATE_LIMIT = 50

_PATH_POPUP_KIND = "path"

_ATTACH_CSS = """
    AttachmentsModal, AttachmentExtractionModal {
        align: center middle;
        background: $scrim;
    }
    #attach-box, #extract-box {
        width: 74;
        max-width: 100%;
        height: auto;
        max-height: 92%;
        background: $panel;
        border: round $line2;
        padding: 1 2;
    }
    #attach-title, #extract-title { color: $text; text-style: bold; }
    #attach-hint, #extract-meta { color: $muted; }
    #attach-progress, #attach-status { color: $muted; }
    #attach-error, #extract-error { color: $red; }
    #attach-list {
        height: auto;
        max-height: 14;
        border: round $line;
        padding: 0 1;
        margin: 1 0 0 0;
    }
    .attach-row { height: auto; padding: 0 0 0 0; }
    .attach-info { color: $text; padding: 0 1 0 0; }
    .attach-actions { height: auto; }
    .attach-state { color: $muted; }
    .attach-empty { color: $dim; }
    #attach-buttons { height: auto; margin: 1 0 0 0; }
    #attach-buttons Button { margin: 0 1 0 0; }
    #attach-popup {
        margin: 0 0 0 0;
        max-height: 10;
    }
    #extract-area { height: 35vh; max-height: 12; margin: 1 0 0 0; }
    #extract-readonly { color: $muted; }
    #extract-buttons { height: auto; margin: 1 0 0 0; }
    #extract-buttons Button { margin: 0 1 0 0; }
"""


def _modal_css() -> str:
    """CSS del modal con los valores del tema activo.

    La hoja de una Screen no hereda las variables ``$panel``... de la app
    (cada hoja se parsea aparte en Textual), asi que se interpolan desde
    ``_FACE_THEME``, igual que ``_css_vars`` hace para el APP_CSS. La sonda
    AA por subproceso (NEXO_THEME por tema) mide estos valores resueltos.
    """

    theme = _FACE_THEME
    return Template(_ATTACH_CSS).substitute(
        scrim=theme.scrim,
        panel=theme.panel,
        line2=theme.line2,
        line=theme.line,
        text=theme.text,
        muted=theme.muted,
        dim=theme.dim,
        red=theme.bad,
    )


class _AttachmentRow(Vertical):
    """Fila de un adjunto del lote: datos inertes y acciones del contrato.

    Los datos y los controles ocupan lineas separadas.
    """

    def __init__(self, item: AttachmentItem) -> None:
        super().__init__(classes="attach-row", id=f"attach-row-{item.attachment_id}")
        self.item = item

    def compose(self) -> ComposeResult:
        yield Static(_row_info(self.item), classes="attach-info", markup=False)
        with Horizontal(classes="attach-actions"):
            yield Button("Texto", id=f"att-text-{self.item.attachment_id}")
            yield Button("Quitar", id=f"att-rm-{self.item.attachment_id}")

    def update_info(self, item: AttachmentItem) -> None:
        """Refresca el texto inerte de la fila (p. ej. estado de extraccion)."""

        self.item = item
        self.query_one(".attach-info", Static).update(_row_info(item))


def _row_info(item: AttachmentItem) -> str:
    state = item.extraction_status or "sin estado"
    return _inert_line(item.display_name, item.mime_type or "sin tipo", _human_bytes(item.size_bytes), state)


def _human_bytes(size: int) -> str:
    """Tamano legible sin tildes (lo que ve el usuario va en espanol simple)."""

    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}".replace(".", ",")
        value /= 1024
    return f"{size} B"


def _inert_line(*parts: str) -> str:
    """Una linea de datos inertes: controles representados literalmente."""

    return terminal_literal(" · ".join(part for part in parts if part))


def _path_candidates(raw: str, cwd: Path) -> list[CompletionItem]:
    """Opciones de ruta para el autocompletado (solo propone; el backend valida).

    Inspecciona como maximo ``_PATH_SCAN_LIMIT`` entradas del directorio base
    y no sigue enlaces para decidir: un enlace se ofrece como archivo y es el
    bridge quien resuelve su identidad dentro del scope.
    """

    text = raw.strip()
    try:
        base = cwd / text
        if not base.is_relative_to(cwd) or ".." in base.relative_to(cwd).parts:
            return []
        is_directory = base.is_dir()
        directory = base if is_directory else base.parent
        if not directory.resolve().is_relative_to(cwd):
            return []
        prefix = "" if is_directory else base.name
        with os.scandir(directory) as scan:
            entries = sorted(
                itertools.islice(scan, _PATH_SCAN_LIMIT),
                key=lambda entry: (not entry.is_dir(follow_symlinks=False), entry.name.lower()),
            )
    except (OSError, RuntimeError, ValueError):
        return []
    items: list[CompletionItem] = []
    for entry in entries:
        name = entry.name
        if prefix and not name.lower().startswith(prefix.lower()):
            continue
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            is_dir = False
        value = str(directory / name) + (os.sep if is_dir else "")
        items.append(
            CompletionItem(value=value, label=name + (os.sep if is_dir else ""), hint="dir" if is_dir else "arch")
        )
        if len(items) >= _PATH_CANDIDATE_LIMIT:
            break
    return items


class AttachmentExtractionModal(ModalScreen[None]):
    """Texto extraido de un adjunto: inerte en pantalla, correccion gobernada.

    El backend entrega el preview ya sanitizado; ``TextArea`` no interpreta
    marcado, asi que el contenido se muestra inerte por construccion. La
    correccion exige la ``revision`` del artefacto: sin ella no se ofrece la
    accion (falla cerrada) y el area queda en solo lectura.
    """

    BINDINGS = [Binding("escape", "cancel", "Cerrar")]
    AUTO_FOCUS = "#extract-area"

    CSS = _modal_css()

    def __init__(
        self,
        bridge: Any,
        requests: BridgeRequests | None,
        controller: AttachmentController,
        item: AttachmentItem,
        extraction: dict[str, Any],
    ) -> None:
        super().__init__()
        self._bridge = bridge
        self._requests = requests
        self._controller = controller
        self._item = item
        self._extraction = extraction
        artifact = extraction.get("artifact")
        self._revision = artifact.get("revision") if isinstance(artifact, dict) else None
        self._editable = type(self._revision) is int and self._revision > 0

    def compose(self) -> ComposeResult:
        with Vertical(id="extract-box"):
            yield Static(terminal_literal(self._item.display_name), id="extract-title", markup=False)
            meta = [
                str(self._extraction.get("mime_type") or self._item.mime_type or "sin tipo"),
                _human_bytes(self._item.size_bytes),
                f"extractor {self._extraction.get('extractor') or 'desconocido'}",
                str(self._extraction.get("status") or self._item.extraction_status or "sin estado"),
            ]
            if self._extraction.get("degraded"):
                meta.append(f"degradado: {self._extraction.get('degraded_reason') or 'motivo no informado'}")
            yield Static(_inert_line(*meta), id="extract-meta", markup=False)
            for warning in self._extraction.get("warnings") or []:
                if isinstance(warning, str) and warning:
                    yield Static(terminal_literal(warning), classes="extract-warning", markup=False)
            text = self._extraction.get("text")
            yield TextArea(
                text if isinstance(text, str) else "",
                id="extract-area",
                soft_wrap=True,
                show_line_numbers=False,
                read_only=not self._editable,
            )
            if not self._editable:
                yield Static(
                    "Este runtime no expone la revision del artefacto: solo lectura.",
                    id="extract-readonly",
                    markup=False,
                )
            yield Static("", id="extract-error", markup=False)
            with Horizontal(id="extract-buttons"):
                yield Button("Guardar correccion", id="extract-save", disabled=not self._editable)
                yield Button("Cerrar (Esc)", id="extract-close")

    @on(Button.Pressed, "#extract-close")
    def _close(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#extract-save")
    def _save(self) -> None:
        if not self._editable or self._requests is None:
            self._set_error("La correccion no esta disponible en este momento.")
            return
        preview = self.query_one("#extract-area", TextArea).text
        revision = self._revision
        assert isinstance(revision, int)
        try:
            self._requests.submit(
                # El protocolo no expone REQ_ATTACHMENT_EXTRACTION_UPDATE (solo
                # el frozenset ATTACHMENT_EXTRACTION_EDIT_REQUEST_TYPES); el
                # literal es el tipo estable del contrato y el detector AST de
                # paridad lo cuenta como llamador.
                lambda: self._bridge.send(
                    "attachment.extraction.update",
                    conversation_id=self._bridge.active_conversation_id,
                    attachment_id=self._item.attachment_id,
                    preview=preview,
                    expected_revision=revision,
                ),
                self._on_saved,
                responses=("attachment.extraction.result",),
                timeout=30,
            )
        except (RuntimeError, AttributeError) as exc:
            self._set_error(str(exc))

    def _on_saved(self, event: dict[str, Any]) -> None:
        if not self.is_active:
            return
        if event.get("type") == "error":
            code = str(event.get("code") or "")
            message = str(event.get("message") or "No se pudo guardar la correccion")
            if code.endswith("conflict"):
                self._set_error("La extraccion cambio; vuelve a abrirla antes de guardar.")
            elif code.endswith("unavailable"):
                self._set_error("Este runtime no permite corregir extracciones.")
            else:
                self._set_error(message)
            return
        self.dismiss(None)

    def _set_error(self, message: str) -> None:
        self.query_one("#extract-error", Static).update(terminal_literal(message))


class AttachmentsModal(ModalScreen[None]):
    """Panel del lote de adjuntos (§3: chip adjuntos; §6.7: Adjuntar archivo).

    El listado, los estados y los errores son texto inerte. Las acciones
    destructivas (quitar, cancelar la copia) piden confirmacion explicita.
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cerrar"),
        Binding("up", "popup_up", "Anterior", show=False),
        Binding("down", "popup_down", "Siguiente", show=False),
    ]

    CSS = _modal_css()

    def __init__(
        self,
        bridge: Any,
        requests: BridgeRequests | None,
        controller: AttachmentController,
        app: Any,
        cwd: Path | None = None,
        initial_path: str = "",
        stage_on_mount: bool = False,
    ) -> None:
        super().__init__()
        self._bridge = bridge
        self._requests = requests
        self._controller = controller
        self._app = app
        self._cwd = cwd if cwd is not None else Path.cwd()
        self._initial_path = initial_path
        self._stage_on_mount = stage_on_mount
        self._cancelling = False
        self._rows: dict[str, _AttachmentRow] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="attach-box"):
            yield Static("Adjuntar archivo", id="attach-title", markup=False)
            yield Input(value=self._initial_path, placeholder="Ruta del archivo...", id="attach-path")
            yield Static("Enter adjunta · Esc cierra · las rutas las valida el bridge", id="attach-hint", markup=False)
            yield CompletionPopup(_PATH_POPUP_KIND, id="attach-popup")
            yield Static("", id="attach-progress", markup=False)
            yield Static("", id="attach-error", markup=False)
            with VerticalScroll(id="attach-list"):
                yield Static("Sin adjuntos en el lote", classes="attach-empty", markup=False)
            yield Static("", id="attach-status", markup=False)
            with Horizontal(id="attach-buttons"):
                yield Button("Adjuntar", id="attach-add")
                yield Button("Cancelar lote", id="attach-cancel", disabled=True)
                yield Button("Cerrar (Esc)", id="attach-close")

    def on_mount(self) -> None:
        popup = self.query_one("#attach-popup", CompletionPopup)
        popup.display = False
        self.query_one("#attach-path", Input).focus()
        self._sync_list()
        if self._stage_on_mount:
            self.call_after_refresh(self._stage, self._initial_path)

    # -- entrada de ruta y autocompletado -------------------------------------

    @on(Input.Changed, "#attach-path")
    def _path_changed(self, event: Input.Changed) -> None:
        popup = self.query_one("#attach-popup", CompletionPopup)
        candidates = _path_candidates(event.value, self._cwd) if event.value.strip() else []
        popup.set_candidates(candidates)
        popup.set_query("")
        popup.display = bool(candidates)
        if candidates:
            popup.move_cursor(0)

    @on(Input.Submitted, "#attach-path")
    def _path_submitted(self, event: Input.Submitted) -> None:
        popup = self.query_one("#attach-popup", CompletionPopup)
        selected = popup.selected if popup.display else None
        typed = Path(self._cwd / event.value.strip())
        if selected is not None and (Path(selected.value) != typed or selected.value.endswith(os.sep)):
            self._apply_candidate(selected.value)
            return
        # La seleccion ya es lo escrito (ruta completa): cerrar el popup y enviar.
        popup.display = False
        self._stage(event.value)

    @on(CompletionPopup.Accepted, "#attach-popup")
    def _candidate_accepted(self, event: CompletionPopup.Accepted) -> None:
        self._apply_candidate(event.item.value)

    @on(CompletionPopup.Dismissed, "#attach-popup")
    def _candidate_dismissed(self, event: CompletionPopup.Dismissed) -> None:
        if event.popup is not None:
            event.popup.display = False

    def _apply_candidate(self, value: str) -> None:
        path_input = self.query_one("#attach-path", Input)
        path_input.value = value
        if value.endswith((os.sep, "/")):
            # Directorio: seguir navegando; si no, el archivo queda listo para Enter.
            self._path_candidates_refresh(value)
        else:
            self.query_one("#attach-popup", CompletionPopup).display = False
        path_input.focus()

    def _path_candidates_refresh(self, value: str) -> None:
        popup = self.query_one("#attach-popup", CompletionPopup)
        candidates = _path_candidates(value, self._cwd)
        popup.set_candidates(candidates)
        popup.set_query("")
        popup.display = bool(candidates)

    def action_popup_up(self) -> None:
        popup = self.query_one("#attach-popup", CompletionPopup)
        if popup.display:
            popup.move_cursor(-1)

    def action_popup_down(self) -> None:
        popup = self.query_one("#attach-popup", CompletionPopup)
        if popup.display:
            popup.move_cursor(1)

    # -- staging ---------------------------------------------------------------

    def _stage(self, raw_path: str) -> None:
        issue = self._controller.can_stage()
        if issue is not None:
            self._set_error(issue)
            return
        raw = raw_path.strip()
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = raw[1:-1]
        if raw and "://" not in raw:
            raw = str(self._cwd / raw)
        issue = self._controller.validate_stage_path(raw)
        if issue is not None:
            self._set_error(issue)
            return
        path = os.path.abspath(os.path.expanduser(raw))
        if self._requests is None:
            self._set_error("El panel de adjuntos no tiene correlacionador de respuestas.")
            return
        self._clear_error()
        self._set_status("Adjuntando archivo...")
        self._controller.mark_stage_started()
        self._update_batch_buttons()
        try:
            self._requests.submit(
                lambda: self._bridge.send(
                    protocol.REQ_ATTACHMENT_STAGE,
                    conversation_id=self._bridge.active_conversation_id,
                    items=[{"source_path": path, "source": "clipboard"}],
                ),
                self._on_staged,
                responses=(protocol.EVT_ATTACHMENT_STAGED, protocol.EVT_BUSY),
                timeout=120,
                updates=(protocol.EVT_ACK, protocol.EVT_ATTACHMENT_PROGRESS),
            )
        except (RuntimeError, AttributeError) as exc:
            self._controller.apply_error(str(exc))
            self._set_error(str(exc))
            self._set_status("")
            self._update_batch_buttons()

    def _on_staged(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        visible = self in self.app.screen_stack
        if kind in {protocol.EVT_ACK, protocol.EVT_ATTACHMENT_PROGRESS}:
            self._controller.apply_progress(event)
            if visible:
                self._update_batch_buttons()
            return
        self._cancelling = False
        if kind != protocol.EVT_ATTACHMENT_STAGED:
            message = str(event.get("message") or "La conversacion esta ocupada")
            self._controller.apply_error(message)
            if visible:
                self._set_error(message)
                self._set_status("")
        else:
            added = self._controller.apply_staged(event)
            if visible:
                self._clear_error()
                self._set_status("Adjunto anadido al lote.")
                self.query_one("#attach-path", Input).value = ""
                self.query_one("#attach-popup", CompletionPopup).display = False
                for item in added:
                    self._mount_row(item)
        if visible:
            self._update_batch_buttons()

    @on(Button.Pressed, "#attach-add")
    def _add_clicked(self) -> None:
        self._stage(self.query_one("#attach-path", Input).value)

    @on(Button.Pressed, "#attach-cancel")
    def _cancel_clicked(self) -> None:
        operation_id = self._controller.operation_id
        if not self._controller.staging or not operation_id or self._cancelling:
            self._set_error("Aun no hay una copia en curso que cancelar.")
            return
        self._app.push_screen(
            ConfirmActionModal(
                "Cancelar lote de adjuntos",
                "Se descarta la copia en curso y esos adjuntos no se anaden al lote.",
            ),
            lambda confirmed: self._cancel_confirmed(operation_id) if confirmed is True else None,
        )

    def _cancel_confirmed(self, operation_id: str) -> None:
        if self._requests is None:
            self._set_error("El panel de adjuntos no tiene correlacionador de respuestas.")
            return
        if not self.is_active or operation_id != self._controller.operation_id or not self._controller.staging:
            return
        self._cancelling = True
        self._set_status("Cancelando lote...")
        self._update_batch_buttons()
        try:
            self._requests.submit(
                lambda: self._bridge.send(
                    protocol.REQ_ATTACHMENT_CANCEL,
                    conversation_id=self._bridge.active_conversation_id,
                    operation_id=operation_id,
                ),
                lambda event: self._on_cancelled(event, operation_id),
                responses=("ack",),
                timeout=15,
            )
        except (RuntimeError, AttributeError) as exc:
            self._on_cancelled({"type": "error", "message": str(exc)}, operation_id)

    def _on_cancelled(self, event: dict[str, Any], operation_id: str) -> None:
        if self not in self.app.screen_stack or operation_id != self._controller.operation_id:
            return
        if event.get("type") == "error":
            self._cancelling = False
            self._set_error(str(event.get("message") or "No se pudo cancelar el lote"))
            self._set_status("")
        else:
            self._set_status("Cancelacion solicitada...")
        self._update_batch_buttons()

    # -- listado del lote (incremental: anade y quita filas, sin reconstruir) ------

    def _mount_row(self, item: AttachmentItem) -> None:
        if item.attachment_id in self._rows:
            self._rows[item.attachment_id].update_info(item)
            return
        listing = self.query_one("#attach-list", VerticalScroll)
        empty = next((child for child in listing.children if child.has_class("attach-empty")), None)
        if empty is not None:
            empty.remove()
        row = _AttachmentRow(item)
        self._rows[item.attachment_id] = row
        listing.mount(row)

    def _remove_row(self, attachment_id: str) -> None:
        row = self._rows.pop(attachment_id, None)
        if row is not None:
            row.remove()
        listing = self.query_one("#attach-list", VerticalScroll)
        if not self._rows and not any(child.has_class("attach-empty") for child in listing.children):
            listing.mount(Static("Sin adjuntos en el lote", classes="attach-empty", markup=False))

    def _sync_list(self) -> None:
        """Sincroniza filas con el lote (apertura y estados extraordinarios)."""

        listing = self.query_one("#attach-list", VerticalScroll)
        for child in list(listing.children):
            child.remove()
        self._rows.clear()
        items = self._controller.items()
        if not items:
            listing.mount(Static("Sin adjuntos en el lote", classes="attach-empty", markup=False))
        for item in items:
            row = _AttachmentRow(item)
            self._rows[item.attachment_id] = row
            listing.mount(row)
        self._update_batch_buttons()

    def _update_batch_buttons(self) -> None:
        self.query_one("#attach-cancel", Button).disabled = not self._controller.operation_id or self._cancelling
        self.query_one("#attach-add", Button).disabled = self._controller.staging

    def _item_for(self, button_id: str) -> AttachmentItem | None:
        for prefix in ("att-rm-", "att-text-"):
            if button_id.startswith(prefix):
                row = self._rows.get(button_id[len(prefix) :])
                return row.item if row is not None else None
        return None

    @on(Button.Pressed, ".attach-row Button")
    def _row_action(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        item = self._item_for(button_id)
        if item is None:
            return
        if button_id.startswith("att-rm-"):
            self._app.push_screen(
                ConfirmActionModal(
                    "Quitar adjunto",
                    f"Se quita {terminal_literal(item.display_name)} del lote de esta conversacion.",
                ),
                lambda confirmed: self._remove_confirmed(item) if confirmed is True else None,
            )
        elif button_id.startswith("att-text-"):
            self._show_extraction(item)

    def _remove_confirmed(self, item: AttachmentItem) -> None:
        if self._requests is None:
            self._set_error("El panel de adjuntos no tiene correlacionador de respuestas.")
            return
        try:
            self._requests.submit(
                lambda: self._bridge.send(
                    protocol.REQ_ATTACHMENT_REMOVE,
                    conversation_id=self._bridge.active_conversation_id,
                    attachment_id=item.attachment_id,
                ),
                lambda event: self._on_removed(event, item),
                responses=("attachment.removed",),
                timeout=30,
            )
        except (RuntimeError, AttributeError) as exc:
            self._set_error(str(exc))

    def _on_removed(self, event: dict[str, Any], item: AttachmentItem) -> None:
        if event.get("type") == "error":
            if self in self.app.screen_stack:
                self._set_error(str(event.get("message") or f"No se pudo quitar {item.display_name}"))
            return
        removed_id = self._controller.apply_removed(event)
        if self in self.app.screen_stack:
            self._remove_row(removed_id or item.attachment_id)
            self._set_status("Adjunto quitado del lote.")

    def _show_extraction(self, item: AttachmentItem) -> None:
        if self._requests is None:
            self._set_error("El panel de adjuntos no tiene correlacionador de respuestas.")
            return
        self._clear_error()
        self._set_status(f"Cargando texto de {terminal_literal(item.display_name)}...")
        try:
            self._requests.submit(
                lambda: self._bridge.send(
                    protocol.REQ_ATTACHMENT_EXTRACTION,
                    conversation_id=self._bridge.active_conversation_id,
                    attachment_id=item.attachment_id,
                ),
                lambda event: self._on_extraction(event, item),
                responses=("attachment.extraction.result",),
                timeout=60,
            )
        except (RuntimeError, AttributeError) as exc:
            self._set_error(str(exc))

    def _on_extraction(self, event: dict[str, Any], item: AttachmentItem) -> None:
        if not self.is_active:
            return
        if event.get("type") == "error":
            self._set_error(str(event.get("message") or "No se pudo leer el texto extraido"))
            self._set_status("")
            return
        extraction = event.get("extraction")
        if not isinstance(extraction, dict):
            self._set_error("La extraccion devuelta no tiene datos.")
            self._set_status("")
            return
        self._set_status("")
        self.app.push_screen(
            AttachmentExtractionModal(self._bridge, self._requests, self._controller, item, extraction)
        )

    # -- cierre y estado ----------------------------------------------------------

    @on(Button.Pressed, "#attach-close")
    def _close_clicked(self) -> None:
        self.action_cancel()

    def action_cancel(self) -> None:
        if self._controller.staging:
            self._set_status("Espera a que termine la copia o cancela el lote.")
            return
        self.dismiss(None)

    def _set_error(self, message: str) -> None:
        self.query_one("#attach-error", Static).update(terminal_literal(message))

    def _clear_error(self) -> None:
        self._set_error("")

    def _set_status(self, message: str) -> None:
        self.query_one("#attach-status", Static).update(terminal_literal(message))


def open_attachments_panel(app: Any, path: str = "", *, stage: bool = False) -> bool:
    """Abre el lote del compositor activo."""
    controls = app.shell.chat.controls
    if not controls.attachments_available:
        app.notify("Adjuntos no disponibles en este momento", severity="warning")
        return False
    app.push_screen(
        AttachmentsModal(
            app._bridge,
            app.shell.requests,
            controls.attachments,
            app,
            cwd=controls.attachment_directory,
            initial_path=path,
            stage_on_mount=stage,
        )
    )
    return True


registrar_comando(
    "attach",
    "Adjuntar archivo",
    "Abre el panel de adjuntos del compositor (/attach)",
    lambda app: open_attachments_panel(app),
)
