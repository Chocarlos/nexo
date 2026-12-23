"""Componentes seguros de credenciales y confirmacion estricta para la TUI.

Los secretos se capturan en entrada enmascarada (``Input(password=True)``),
se limpian de memoria/widgets al enviar o cancelar y NUNCA pasan por el chat,
el historial del compositor, eventos, logs ni capturas.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from nexo.approval_tokens import matches_strict_token
from nexo.credentials import validate_credential_name, validate_credential_value
from nexo.terminal_theme import terminal_literal

DEFAULT_CREDENTIAL_NAME = "OPENAI_API_KEY"
SUGGESTED_CREDENTIAL_NAMES: tuple[str, ...] = (DEFAULT_CREDENTIAL_NAME, "ANTHROPIC_API_KEY")

_STORAGE_LABELS: Mapping[str, str] = {
    "dpapi": "DPAPI",
    "keyring": "llavero del sistema",
    "file": "archivo local",
    "environment": "variable de entorno",
}

_SAFE_SOURCES = frozenset({"store", "environment", "missing"})
_SAFE_STORAGES = frozenset({"", "dpapi", "keyring", "file", "environment"})

_MODAL_CSS = """
CredentialSecretModal, TypedConfirmationModal {
    align: center middle;
    background: $scrim;
}
#cred-modal-box, #typed-confirm-box {
    width: 74;
    max-width: 94%;
    max-height: 96%;
    height: auto;
    background: $panel;
    color: $text;
    border: round $accent;
    padding: 1 2;
}
#typed-confirm-box {
    border: round $orange;
}
#cred-modal-body, #typed-confirm-body {
    height: auto;
    max-height: 1fr;
}
#cred-modal-title, #typed-confirm-title {
    color: $text;
    text-style: bold;
    padding: 0 0 1 0;
}
#cred-modal-note, #typed-confirm-consequence, #typed-confirm-hint {
    color: $muted;
    height: auto;
}
#cred-modal-suggestions {
    height: 1;
    padding: 0;
    margin: 0 0 1 0;
}
.cred-pick-btn {
    width: auto;
    min-width: 0;
    height: 1;
    min-height: 1;
    border: none;
    background: $panel3;
    color: $text;
    padding: 0 1;
    margin: 0 1 0 0;
}
.cred-pick-btn:focus {
    background: $accent;
    color: $bg;
}
.cred-field-label {
    color: $muted;
    padding: 1 0 0 0;
    height: auto;
}
#cred-modal-error, #typed-confirm-error {
    color: $red;
    height: auto;
    padding: 1 0 0 0;
}
#typed-confirm-token {
    color: $orange;
    text-style: bold;
    padding: 1 0;
    height: auto;
}
#cred-modal-actions, #typed-confirm-actions {
    height: auto;
    padding: 1 0 0 0;
}
#cred-modal-actions Button, #typed-confirm-actions Button {
    margin: 0 1 0 0;
}
#cred-modal-box.cred-short, #typed-confirm-box.cred-short {
    height: 96%;
    max-height: 96%;
    padding: 0 1;
}
#cred-modal-box.cred-short #cred-modal-body, #typed-confirm-box.cred-short #typed-confirm-body {
    height: 1fr;
}
#cred-modal-box.cred-short #cred-modal-title, #typed-confirm-box.cred-short #typed-confirm-title {
    padding: 0;
}
#cred-modal-box.cred-short #cred-modal-note {
    display: none;
}
#cred-modal-box.cred-short .cred-field-label,
#typed-confirm-box.cred-short #typed-confirm-token,
#cred-modal-box.cred-short #cred-modal-actions,
#typed-confirm-box.cred-short #typed-confirm-actions {
    padding: 0;
}
#cred-modal-box.cred-short #cred-modal-actions, #typed-confirm-box.cred-short #typed-confirm-actions {
    height: 3;
}
#cred-modal-box.cred-short #cred-modal-suggestions {
    margin: 0;
}
"""


@dataclass(frozen=True)
class CredentialRow:
    """Metadatos publicos seguros de una credencial (jamas contiene el valor)."""

    name: str
    storage: str
    source: str
    updated_at: str
    profiles: tuple[str, ...] = ()


def storage_label(storage: str) -> str:
    """Etiqueta legible del respaldo donde se guarda una credencial."""
    return _STORAGE_LABELS.get(storage, storage or "sin respaldo")


def credential_status_text(row: CredentialRow) -> str:
    """Resumen seguro para tablas/listas sin revelar ningun dato secreto."""
    if row.source == "environment":
        return "definida por entorno (solo lectura aqui)"
    if row.source == "store":
        return f"guardada ({storage_label(row.storage)})"
    return "sin configurar"


def parse_credentials_catalog(event: Mapping[str, Any]) -> tuple[CredentialRow, ...]:
    """Proyecta ``credentials.catalog`` por allowlist estricta sin secretos ni rutas."""
    raw_items = event.get("credentials")
    if not isinstance(raw_items, list):
        return ()
    rows: list[CredentialRow] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        raw_name = str(item.get("name", "") or "").strip()
        if not raw_name or validate_credential_name(raw_name):
            continue
        source = str(item.get("source", "") or "")
        storage = str(item.get("storage", "") or "")
        if source not in _SAFE_SOURCES or storage not in _SAFE_STORAGES:
            continue
        updated_at = str(item.get("updated_at", "") or "")[:64]
        raw_profiles = item.get("profiles") or ()
        profiles = (
            tuple(str(p)[:120] for p in raw_profiles[:32] if isinstance(p, str) and p.strip())
            if isinstance(raw_profiles, (list, tuple))
            else ()
        )
        rows.append(
            CredentialRow(
                name=raw_name,
                storage=storage,
                source=source,
                updated_at=updated_at,
                profiles=profiles,
            )
        )
    return tuple(rows)


def validate_secret_input(value: str) -> str:
    """Valida el secreto sin citar jamas su contenido ni caracteres en el error."""
    if not isinstance(value, str) or not value:
        return "Escribe un valor para la credencial."
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in value):
        return "La credencial contiene caracteres de control no permitidos."
    if len(value) > 512:
        return "La credencial excede el maximo permitido de 512 caracteres."
    issue = validate_credential_value(value)
    if issue:
        return issue
    return ""


class CredentialSecretModal(ModalScreen[tuple[str, str] | None]):
    """Dialogo aislado de entrada enmascarada para guardar una credencial."""

    DEFAULT_CSS = _MODAL_CSS
    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(
        self,
        *,
        initial_name: str = "",
        suggested_names: tuple[str, ...] = (),
        lock_name: bool = False,
    ) -> None:
        super().__init__()
        clean_initial = initial_name.strip().upper()
        self._initial_name = clean_initial
        self._lock_name = lock_name and bool(clean_initial)
        merged: list[str] = []
        for candidate in (*suggested_names, *SUGGESTED_CREDENTIAL_NAMES):
            text = str(candidate or "").strip().upper()
            if text and text not in merged and not validate_credential_name(text):
                merged.append(text)
        self._suggestions = tuple(merged[:8])

    def compose(self) -> ComposeResult:
        with Vertical(id="cred-modal-box"):
            yield Static("Configurar credencial de proveedor", id="cred-modal-title", markup=False)
            with VerticalScroll(id="cred-modal-body"):
                yield Static(
                    "El secreto usa entrada oculta, no pasa por el chat ni logs y no se vuelve a mostrar.",
                    id="cred-modal-note",
                    markup=False,
                )
                if self._suggestions and not self._lock_name:
                    yield Static("Nombres disponibles:", classes="cred-field-label", markup=False)
                    with HorizontalScroll(id="cred-modal-suggestions"):
                        for index, name in enumerate(self._suggestions):
                            yield Button(
                                terminal_literal(name),
                                id=f"cred-pick-{index}",
                                classes="cred-pick-btn",
                            )
                yield Static("Nombre (formato MAYUSCULAS_Y_GUIONES):", classes="cred-field-label", markup=False)
                yield Input(
                    value=self._initial_name or DEFAULT_CREDENTIAL_NAME,
                    placeholder="OPENAI_API_KEY",
                    disabled=self._lock_name,
                    id="cred-name-input",
                )
                yield Static("Secreto (entrada enmascarada):", classes="cred-field-label", markup=False)
                yield Input(
                    value="",
                    password=True,
                    placeholder="Pega o escribe el secreto...",
                    id="cred-secret-input",
                )
                yield Static("", id="cred-modal-error", markup=False)
            with Horizontal(id="cred-modal-actions"):
                yield Button("Cancelar", id="cred-cancel-btn")
                yield Button("Guardar credencial", id="cred-save-btn", variant="primary")

    def on_mount(self) -> None:
        self._apply_responsive()
        target = "#cred-secret-input" if (self._initial_name or self._lock_name) else "#cred-name-input"
        try:
            self.query_one(target, Input).focus()
        except NoMatches:
            return

    def on_resize(self, event: events.Resize) -> None:
        del event
        self._apply_responsive()

    def _apply_responsive(self) -> None:
        short = self.app.size.height < 24
        self.set_class(short, "cred-short")
        try:
            self.query_one("#cred-modal-box").set_class(short, "cred-short")
        except NoMatches:
            pass

    def on_unmount(self) -> None:
        self._wipe_secret_input()

    def _wipe_secret_input(self) -> None:
        try:
            secret_input = self.query_one("#cred-secret-input", Input)
        except Exception:  # noqa: BLE001 - DOM desmontado
            return
        secret_input.value = ""

    @on(Button.Pressed, ".cred-pick-btn")
    def _on_pick_suggestion(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        try:
            index = int(btn_id.rsplit("-", 1)[-1])
        except ValueError:
            return
        if 0 <= index < len(self._suggestions):
            self.query_one("#cred-name-input", Input).value = self._suggestions[index]
            self.query_one("#cred-modal-error", Static).update("")
            self.query_one("#cred-secret-input", Input).focus()

    @on(Button.Pressed, "#cred-cancel-btn")
    def action_cancel(self) -> None:
        self._wipe_secret_input()
        self.dismiss(None)

    @on(Button.Pressed, "#cred-save-btn")
    def _on_save_pressed(self) -> None:
        self._submit()

    @on(Input.Submitted, "#cred-name-input")
    def _on_name_submitted(self) -> None:
        self.query_one("#cred-secret-input", Input).focus()

    @on(Input.Submitted, "#cred-secret-input")
    def _on_secret_submitted(self) -> None:
        self._submit()

    def _submit(self) -> None:
        name_input = self.query_one("#cred-name-input", Input)
        secret_input = self.query_one("#cred-secret-input", Input)
        error_widget = self.query_one("#cred-modal-error", Static)
        name = name_input.value.strip().upper()
        name_issue = validate_credential_name(name)
        if name_issue:
            error_widget.update(terminal_literal(name_issue))
            name_input.focus()
            return
        secret = secret_input.value
        secret_issue = validate_secret_input(secret)
        if secret_issue:
            # Limpiar el input cuando hay caracteres de control o pegado invalido.
            self._wipe_secret_input()
            error_widget.update(terminal_literal(secret_issue))
            secret_input.focus()
            return
        self._wipe_secret_input()
        error_widget.update("")
        self.dismiss((name, secret))


class TypedConfirmationModal(ModalScreen[str | None]):
    """Confirmacion estricta para cambios de seguridad, nube, modelos o canal.

    Muestra el token requerido y exige que el humano lo teclee manualmente;
    nunca pre-rellena el campo.
    """

    DEFAULT_CSS = _MODAL_CSS
    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(self, title: str, consequence: str, token: str) -> None:
        super().__init__()
        self._title = terminal_literal(title)
        self._consequence = terminal_literal(consequence)
        self._token = terminal_literal(token)

    def compose(self) -> ComposeResult:
        with Vertical(id="typed-confirm-box"):
            yield Static(self._title, id="typed-confirm-title", markup=False)
            with VerticalScroll(id="typed-confirm-body"):
                yield Static(self._consequence, id="typed-confirm-consequence", markup=False)
                yield Static(
                    f"Teclea exactamente para confirmar:  {self._token}", id="typed-confirm-token", markup=False
                )
                yield Input(value="", placeholder="Escribe el token exacto...", id="typed-confirm-input")
                yield Static(
                    "Nexo no rellena el token por ti. Enter o Confirmar aplica; Esc cancela.",
                    id="typed-confirm-hint",
                    markup=False,
                )
                yield Static("", id="typed-confirm-error", markup=False)
            with Horizontal(id="typed-confirm-actions"):
                yield Button("Cancelar", id="typed-cancel-btn")
                yield Button("Confirmar", id="typed-accept-btn", variant="error")

    def on_mount(self) -> None:
        self._apply_responsive()
        try:
            self.query_one("#typed-confirm-input", Input).focus()
        except NoMatches:
            return

    def on_resize(self, event: events.Resize) -> None:
        del event
        self._apply_responsive()

    def _apply_responsive(self) -> None:
        short = self.app.size.height < 24
        self.set_class(short, "cred-short")
        try:
            self.query_one("#typed-confirm-box").set_class(short, "cred-short")
        except NoMatches:
            pass

    @on(Button.Pressed, "#typed-cancel-btn")
    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#typed-accept-btn")
    def _on_accept_pressed(self) -> None:
        self._confirm()

    @on(Input.Submitted, "#typed-confirm-input")
    def _on_submitted(self) -> None:
        self._confirm()

    def _confirm(self) -> None:
        typed = self.query_one("#typed-confirm-input", Input).value
        if matches_strict_token(typed, self._token):
            self.dismiss(self._token)
            return
        self.query_one("#typed-confirm-error", Static).update("El token no coincide. Vuelve a intentarlo.")
