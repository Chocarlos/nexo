"""Pantalla Modelos (S13, F6): catalogo por conversacion, credenciales y gestion.

Cliente in-process de ``model.list``, ``model.set``, ``model.action``,
``credentials.list``, ``credentials.set`` y ``credentials.delete``.
Se abre desde Ajustes, el boton/chip de modelo, F2 o la paleta Ctrl+K.

Respeta estrictamente las tensiones del contrato (§8 de tui-preview-spec.md):
- Seleccion por conversacion (no existe predeterminado global).
- Solo muestra ``ready`` y ``blocker`` reales de ``ModelTarget`` (sin tamano ni ``cargado``).
- Credenciales solo metadatos; secretos en dialogo aislado sin tocar chat/logs/eventos.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, ContentSwitcher, Input, ListItem, ListView, Select, Static

from nexo.terminal.credentials_ui import (
    CredentialRow,
    CredentialSecretModal,
    TypedConfirmationModal,
    credential_status_text,
    parse_credentials_catalog,
)
from nexo.terminal.limits import _EFFORT_CYCLE
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from textual.timer import Timer

    from nexo.terminal.app import TerminalFaceApp

REQUEST_TIMEOUT = 20.0
ACTION_TIMEOUT = 120.0
DOWNLOAD_TIMEOUT = 300.0

KNOWN_PROVIDERS: tuple[str, ...] = ("ollama", "llamacpp", "openai_compatible", "anthropic")

_SCREEN_CSS = """
ModelsScreen {
    align: center middle;
    background: $scrim;
}
#mdl-frame {
    width: 100%;
    height: 100%;
    background: $main;
    color: $text;
    border: round $line2;
}
#mdl-header {
    height: auto;
    background: $panel;
    border-bottom: solid $line;
    padding: 0 2;
}
#mdl-title {
    color: $text;
    text-style: bold;
    height: auto;
}
#mdl-scope-note {
    color: $muted;
    height: auto;
}
#mdl-status {
    height: auto;
    padding: 0 2;
    color: $muted;
    background: $panel;
}
#mdl-status.mdl-ok { color: $green; }
#mdl-status.mdl-warn { color: $orange; }
#mdl-status.mdl-error { color: $red; }
#mdl-columns {
    height: 1fr;
}
#mdl-rail {
    width: 26;
    background: $panel;
    border-right: solid $line;
    padding: 1 1;
}
.mdl-rail-btn {
    width: 100%;
    height: auto;
    min-height: 1;
    border: none;
    background: $panel;
    color: $muted;
    content-align: left middle;
    padding: 0 1;
    margin: 0 0 1 0;
}
.mdl-rail-btn.selected {
    background: $accw;
    color: $accent;
    text-style: bold;
}
.mdl-rail-btn:focus {
    background: $accent;
    color: $bg;
    text-style: bold;
}
#mdl-work {
    width: 1fr;
    height: 1fr;
    padding: 0 1;
}
.mdl-pane {
    height: 1fr;
}
.mdl-heading {
    color: $text;
    text-style: bold;
    padding: 1 0 0 0;
    height: auto;
}
.mdl-meta {
    color: $muted;
    height: auto;
}
#mdl-providers {
    height: auto;
    color: $text;
    background: $panel2;
    border: round $line;
    padding: 0 1;
    margin: 0 0 1 0;
}
#mdl-list, #mdl-cred-list {
    height: 1fr;
    min-height: 5;
    background: $main;
    border: round $line;
}
#mdl-list ListItem, #mdl-cred-list ListItem {
    background: transparent;
    height: auto;
}
.mdl-row {
    width: 1fr;
    height: auto;
    padding: 0 1;
    color: $text;
    background: $main;
}
#mdl-list ListItem.-highlight .mdl-row,
#mdl-cred-list ListItem.-highlight .mdl-row {
    background: $panel3;
    color: $text;
}
#mdl-list:focus ListItem.-highlight .mdl-row,
#mdl-cred-list:focus ListItem.-highlight .mdl-row {
    background: $accw;
    color: $accent;
    text-style: bold;
}
#mdl-detail, #mdl-cred-detail, #mdl-mgmt-result {
    height: auto;
    color: $muted;
    padding: 0 1;
    background: $panel2;
    border: round $line;
    margin: 1 0 0 0;
}
.mdl-actions {
    height: auto;
    padding: 1 0;
}
.mdl-actions Button {
    width: auto;
    min-width: 0;
    margin: 0 1 0 0;
}
#mdl-footer {
    height: 1;
    background: $panel;
    color: $muted;
    padding: 0 2;
    border-top: solid $line;
}
.mdl-compact #mdl-columns {
    layout: vertical;
}
.mdl-compact #mdl-rail {
    width: 100%;
    height: auto;
    max-height: 5;
    layout: horizontal;
    overflow-x: auto;
    border-right: none;
    border-bottom: solid $line;
    padding: 0 1;
}
.mdl-compact .mdl-rail-btn {
    width: auto;
    margin: 0 1 0 0;
}
.mdl-short #mdl-scope-note {
    display: none;
}
.mdl-short #mdl-rail {
    max-height: 2;
    padding: 0 1;
}
.mdl-short .mdl-heading {
    padding: 0;
}
.mdl-short #mdl-providers {
    max-height: 3;
    overflow-y: auto;
    margin: 0;
    padding: 0 1;
}
.mdl-short #mdl-list, .mdl-short #mdl-cred-list {
    min-height: 4;
}
.mdl-short #mdl-detail, .mdl-short #mdl-cred-detail, .mdl-short #mdl-mgmt-result {
    max-height: 3;
    overflow-y: auto;
    margin: 0;
}
.mdl-short .mdl-actions {
    padding: 0;
}
"""


@dataclass(frozen=True)
class ModelRow:
    """Proyeccion tipada de ``ModelTarget`` sin datos inventados."""

    target_id: str
    provider: str
    model: str
    display_name: str
    origin: str
    scope: str
    ready: bool
    blocker: str
    capabilities: tuple[str, ...]
    discovery_verified: bool


@dataclass(frozen=True)
class ProviderSummary:
    """Resumen por proveedor derivado exclusivamente de los ``ModelTarget`` recibidos."""

    provider: str
    status: str
    ready_count: int
    total_count: int
    scope: str
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class ManagementProfile:
    """Perfil configurado informado por ``model.action(operation="status")``."""

    alias: str
    provider: str
    model: str
    scope: str
    enabled: bool


def parse_model_catalog(event: Mapping[str, Any]) -> tuple[ModelRow, ...]:
    """Convierte el payload ``model.catalog`` en tupla segura."""
    raw = event.get("models")
    if not isinstance(raw, list):
        return ()
    rows: list[ModelRow] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        target_id = str(item.get("target_id", "") or "").strip()
        if not target_id:
            continue
        raw_caps = item.get("capabilities") or ()
        caps = tuple(str(c) for c in raw_caps if isinstance(c, str)) if isinstance(raw_caps, (list, tuple)) else ()
        rows.append(
            ModelRow(
                target_id=target_id,
                provider=str(item.get("provider", "") or "desconocido"),
                model=str(item.get("model", "") or target_id),
                display_name=str(item.get("display_name", "") or item.get("model", "") or target_id),
                origin=str(item.get("origin", "") or ""),
                scope=str(item.get("scope", "") or "local"),
                ready=bool(item.get("ready")),
                blocker=str(item.get("blocker", "") or "").strip(),
                capabilities=caps,
                discovery_verified=bool(item.get("discovery_verified")),
            )
        )
    return tuple(rows)


def summarize_providers(models: tuple[ModelRow, ...]) -> tuple[ProviderSummary, ...]:
    """Agrupa modelos reales por proveedor siguiendo ``modelsView.ts``."""
    grouped: dict[str, list[ModelRow]] = {provider: [] for provider in KNOWN_PROVIDERS}
    for row in models:
        if row.target_id == "auto":
            continue
        grouped.setdefault(row.provider, []).append(row)
    summaries: list[ProviderSummary] = []
    for provider, items in grouped.items():
        if provider not in KNOWN_PROVIDERS and not items:
            continue
        ready_count = sum(1 for item in items if item.ready)
        if not items:
            status = "sin configurar"
            scope = "-"
        elif ready_count == len(items):
            status = "listo"
            scope = _group_scope(items)
        elif ready_count == 0:
            status = "bloqueado"
            scope = _group_scope(items)
        else:
            status = "parcial"
            scope = _group_scope(items)
        blockers = tuple(dict.fromkeys(item.blocker for item in items if not item.ready and item.blocker))
        summaries.append(
            ProviderSummary(
                provider=provider,
                status=status,
                ready_count=ready_count,
                total_count=len(items),
                scope=scope,
                blockers=blockers,
            )
        )
    return tuple(summaries)


def _group_scope(items: list[ModelRow]) -> str:
    has_cloud = any(item.scope == "cloud" for item in items)
    has_local = any(item.scope == "local" for item in items)
    if has_cloud and has_local:
        return "mixto"
    return "nube" if has_cloud else "local"


def parse_management_status(details: Mapping[str, Any]) -> tuple[tuple[ManagementProfile, ...], tuple[str, ...]]:
    """Extrae perfiles y orden de respaldo desde ``model.action(status)``."""
    raw_profiles = details.get("profiles")
    profiles: list[ManagementProfile] = []
    if isinstance(raw_profiles, list):
        for item in raw_profiles:
            if not isinstance(item, Mapping):
                continue
            alias = str(item.get("alias", "") or "").strip()
            if not alias:
                continue
            profiles.append(
                ManagementProfile(
                    alias=alias,
                    provider=str(item.get("provider", "") or ""),
                    model=str(item.get("model", "") or ""),
                    scope="cloud" if item.get("scope") == "cloud" else "local",
                    enabled=bool(item.get("enabled")),
                )
            )
    raw_order = details.get("fallback_order")
    order = (
        tuple(str(x).strip() for x in raw_order if isinstance(x, str) and x.strip())
        if isinstance(raw_order, list)
        else ()
    )
    return tuple(profiles), order


@dataclass
class _PendingOp:
    request_id: str
    kind: str
    timer: Timer


class ModelsScreen(ModalScreen[None]):
    """Vista dedicada de Modelos (catalogo, credenciales, esfuerzo y gestion)."""

    DEFAULT_CSS = _SCREEN_CSS
    BINDINGS = [
        Binding("escape", "close_screen", "Volver"),
        Binding("r", "refresh_active", "Refrescar"),
    ]

    def __init__(self, app_ref: TerminalFaceApp, *, initial_pane: str = "catalog") -> None:
        super().__init__()
        self._app = app_ref
        self._initial_pane = (
            initial_pane if initial_pane in {"catalog", "credentials", "effort", "management"} else "catalog"
        )
        self._pane = self._initial_pane
        self._scope = self._current_scope()
        self._models_closing = False
        self._pending_ops: dict[str, _PendingOp] = {}
        self._models: tuple[ModelRow, ...] = ()
        known_targets = getattr(app_ref, "_model_targets_by_conv", None)
        self._active_model_id: str = str(
            known_targets.get(self._scope, "") if isinstance(known_targets, Mapping) else ""
        )
        self._credentials: tuple[CredentialRow, ...] = ()
        self._profiles: tuple[ManagementProfile, ...] = ()
        self._fallback_order: tuple[str, ...] = ()
        self._pending_grant: dict[str, Any] | None = None

    def _current_scope(self) -> str:
        bridge = getattr(self._app, "_bridge", None)
        if bridge is None:
            return ""
        try:
            return str(bridge.active_conversation_id)
        except Exception:  # noqa: BLE001
            return ""

    def compose(self) -> ComposeResult:
        with Vertical(id="mdl-frame"):
            with Vertical(id="mdl-header"):
                yield Static("Modelos y proveedores", id="mdl-title", markup=False)
                yield Static(
                    "Seleccion por conversacion activa (no global).",
                    id="mdl-scope-note",
                    markup=False,
                )
            yield Static("Cargando catalogo de modelos...", id="mdl-status", markup=False)
            with Horizontal(id="mdl-columns"):
                with Vertical(id="mdl-rail"):
                    yield Button("Catalogo", id="mdl-nav-catalog", classes="mdl-rail-btn selected")
                    yield Button("Credenciales", id="mdl-nav-credentials", classes="mdl-rail-btn")
                    yield Button("Esfuerzo", id="mdl-nav-effort", classes="mdl-rail-btn")
                    yield Button("Gestion", id="mdl-nav-management", classes="mdl-rail-btn")
                    yield Button("Volver a Ajustes", id="mdl-nav-back", classes="mdl-rail-btn")
                with ContentSwitcher(initial=f"mdl-pane-{self._initial_pane}", id="mdl-work"):
                    with VerticalScroll(id="mdl-pane-catalog", classes="mdl-pane"):
                        yield Static("Estado por proveedor", classes="mdl-heading", markup=False)
                        yield Static("Cargando proveedores...", id="mdl-providers", markup=False)
                        yield Static(
                            "Modelos disponibles (Enter usar en esta conversacion)", classes="mdl-heading", markup=False
                        )
                        yield ListView(id="mdl-list")
                        yield Static("Selecciona un modelo para ver detalles.", id="mdl-detail", markup=False)
                        with Horizontal(classes="mdl-actions"):
                            yield Button("Usar en esta conversacion", id="mdl-use-btn", variant="primary")
                            yield Button("Usar automatico (auto)", id="mdl-auto-btn")
                            yield Button("Refrescar", id="mdl-refresh-btn")
                    with VerticalScroll(id="mdl-pane-credentials", classes="mdl-pane"):
                        yield Static(
                            "Credenciales (solo nombres y estado; los secretos nunca salen de la entrada oculta)",
                            classes="mdl-heading",
                            markup=False,
                        )
                        yield ListView(id="mdl-cred-list")
                        yield Static("Sin credencial seleccionada.", id="mdl-cred-detail", markup=False)
                        with Horizontal(classes="mdl-actions"):
                            yield Button("Configurar / Actualizar...", id="mdl-cred-set-btn", variant="primary")
                            yield Button("Eliminar...", id="mdl-cred-del-btn", variant="error", disabled=True)
                            yield Button("Refrescar", id="mdl-cred-refresh-btn")
                    with VerticalScroll(id="mdl-pane-effort", classes="mdl-pane"):
                        yield Static("Esfuerzo de razonamiento", classes="mdl-heading", markup=False)
                        yield Static("", id="mdl-effort-current", classes="mdl-meta", markup=False)
                        yield Static(
                            "Medio razona antes de editar; alto anade repaso final y tarda mas.",
                            classes="mdl-meta",
                            markup=False,
                        )
                        with Horizontal(classes="mdl-actions"):
                            for level in _EFFORT_CYCLE:
                                yield Button(level, id=f"mdl-effort-{level}")
                    with VerticalScroll(id="mdl-pane-management", classes="mdl-pane"):
                        yield Static("Gestion de perfiles (model.action)", classes="mdl-heading", markup=False)
                        yield Select[str]([], id="mdl-mgmt-alias", prompt="Selecciona alias...")
                        with Horizontal(classes="mdl-actions"):
                            yield Button("Probar conexion", id="mdl-mgmt-conn-btn", disabled=True)
                            yield Button("Benchmark local", id="mdl-mgmt-bench-btn")
                        yield Static("Descargar modelo Ollama local:", classes="mdl-meta", markup=False)
                        yield Input(value="", placeholder="Nombre de modelo (ej. qwen2.5:7b)", id="mdl-download-name")
                        with Horizontal(classes="mdl-actions"):
                            yield Button("Descargar modelo", id="mdl-mgmt-dl-btn", disabled=True)
                        yield Static(
                            "Orden de respaldo (aliases separados por coma):", classes="mdl-meta", markup=False
                        )
                        yield Input(value="", placeholder="local_default, local_fallback", id="mdl-fallback-input")
                        with Horizontal(classes="mdl-actions"):
                            yield Button("Guardar orden de respaldo", id="mdl-mgmt-fb-btn")
                        yield Static("Sin resultados recientes.", id="mdl-mgmt-result", markup=False)
            yield Static(
                "Esc Volver · ↑↓ Seleccionar · Enter Aplicar · r Refrescar",
                id="mdl-footer",
                markup=False,
            )

    def on_mount(self) -> None:
        if not self.query("#mdl-footer"):
            return
        try:
            self._apply_responsive()
            self._select_pane(self._initial_pane)
            self._refresh_header_identity()
            self._update_effort_view()
        except NoMatches:
            return
        if not self._scope:
            self._set_status("Bridge no conectado; no se pueden consultar modelos ni credenciales.", error=True)
            return
        self._load_all()

    def on_unmount(self) -> None:
        self._models_closing = True
        self._cancel_all_pending()

    def on_resize(self, event: events.Resize) -> None:
        self._apply_responsive()

    def _apply_responsive(self) -> None:
        try:
            frame = self.query_one("#mdl-frame", Vertical)
        except NoMatches:
            return
        frame.set_class(self.app.size.width < 100, "mdl-compact")
        frame.set_class(self.app.size.height < 24, "mdl-short")

    def _refresh_header_identity(self) -> None:
        identity = getattr(getattr(self._app, "shell", None), "identity", {}) or {}
        conv_title = self._active_conversation_title()
        active_model = str(self._active_model_id or identity.get("model") or "sin seleccionar")
        try:
            self.query_one("#mdl-title", Static).update(terminal_literal(f"Modelos · conversacion: {conv_title}"))
            self.query_one("#mdl-scope-note", Static).update(
                terminal_literal(f"Activo en conversacion: {active_model} · Seleccion por conversacion (no global).")
            )
        except NoMatches:
            return

    def _active_conversation_title(self) -> str:
        try:
            title_widget = self._app.screen_stack[0].query_one("#conversation-title", Static)
            text = str(title_widget.renderable).strip()
            if text:
                return text
        except Exception:  # noqa: BLE001
            pass
        return self._scope or "sin conversacion"

    def _scope_current(self) -> bool:
        if self._models_closing:
            return False
        current = self._current_scope()
        if not current or current != self._scope:
            self._cancel_all_pending()
            self._pending_grant = None
            self._set_status("La conversacion activa cambio; cierra y vuelve a abrir Modelos.", error=True)
            return False
        return True

    def _cancel_all_pending(self) -> None:
        for op in self._pending_ops.values():
            try:
                op.timer.stop()
            except Exception:  # noqa: BLE001
                pass
        self._pending_ops.clear()

    def _clear_op(self, kind: str) -> None:
        op = self._pending_ops.pop(kind, None)
        if op is not None:
            try:
                op.timer.stop()
            except Exception:  # noqa: BLE001
                pass

    def _start_op(self, kind: str, request_id: str, timeout: float = REQUEST_TIMEOUT) -> None:
        self._clear_op(kind)
        timer = self.set_timer(timeout, lambda k=kind, rid=request_id: self._on_timeout(k, rid))
        self._pending_ops[kind] = _PendingOp(request_id=request_id, kind=kind, timer=timer)

    def _on_timeout(self, kind: str, request_id: str) -> None:
        op = self._pending_ops.get(kind)
        if op is None or op.request_id != request_id:
            return
        self._pending_ops.pop(kind, None)
        self._set_status(f"Tiempo de espera agotado para {kind}.", error=True)

    def _load_all(self) -> None:
        self._load_models()
        self._load_credentials()
        self._load_management_status()

    def _load_models(self) -> None:
        if not self._scope_current():
            return
        self._set_status("Cargando modelos...")
        try:
            req_id = self._app._bridge.send("model.list", conversation_id=self._scope)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"No se pudo solicitar model.list: {exc}", error=True)
            return
        self._start_op("model.list", req_id)

    def _load_credentials(self) -> None:
        if not self._scope_current():
            return
        try:
            req_id = self._app._bridge.send("credentials.list", conversation_id=self._scope)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"No se pudo solicitar credentials.list: {exc}", error=True)
            return
        self._start_op("credentials.list", req_id)

    def _load_management_status(self) -> None:
        if not self._scope_current():
            return
        try:
            req_id = self._app._bridge.send("model.action", conversation_id=self._scope, operation="status")
        except Exception as exc:  # noqa: BLE001
            self.query_one("#mdl-mgmt-result", Static).update(terminal_literal(f"Gestion no disponible: {exc}"))
            return
        self._start_op("model.action.status", req_id, timeout=ACTION_TIMEOUT)

    def _select_pane(self, pane: str) -> None:
        self._pane = pane
        self.query_one("#mdl-work", ContentSwitcher).current = f"mdl-pane-{pane}"
        for name in ("catalog", "credentials", "effort", "management"):
            self.query_one(f"#mdl-nav-{name}", Button).set_class(name == pane, "selected")

    # -- bridge events -----------------------------------------------------

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        """Recibe eventos del bridge filtrados para la conversacion activa."""
        if self._models_closing or not self.is_mounted:
            return
        if not self._scope_current():
            return
        etype = str(event.get("type", "") or "")
        req_id = str(event.get("id", "") or "")

        if etype == "model.catalog":
            self._clear_op("model.list")
            self._models = parse_model_catalog(event)
            if not self._active_model_id:
                candidate = str(event.get("active_model") or event.get("selected_model") or "").strip()
                if candidate and any(row.target_id == candidate for row in self._models):
                    self._active_model_id = candidate
                    self._refresh_header_identity()
            self._render_models()
            self._set_status("Catalogo de modelos actualizado.", ok=True)
            return

        if etype == "model.changed":
            self._clear_op("model.set")
            model = event.get("model") or {}
            if isinstance(model, Mapping):
                self._active_model_id = str(
                    model.get("target_id") or model.get("display_name") or model.get("model") or ""
                )
            if self._active_model_id and self._scope:
                targets = getattr(self._app, "_model_targets_by_conv", None)
                if isinstance(targets, dict):
                    targets[self._scope] = self._active_model_id
            self._refresh_header_identity()
            self._render_models()
            self._set_status(
                f"Modelo actualizado para esta conversacion: {self._active_model_id or 'aplicado'}.", ok=True
            )
            return

        if etype == "credentials.catalog":
            self._clear_op("credentials.list")
            self._clear_op("credentials.set")
            self._clear_op("credentials.delete")
            self._credentials = parse_credentials_catalog(event)
            self._render_credentials()
            return

        if etype == "credential.changed":
            name = str(event.get("credential_name", "") or "")
            action = str(event.get("action", "") or "")
            verb = "guardada" if action == "saved" else "eliminada" if action == "deleted" else action
            self._set_status(f"Credencial {name} {verb}.", ok=True)
            return

        if etype == "model.action.result":
            self._handle_model_action_result(req_id, event)
            return

        if etype == "effort.changed":
            self._update_effort_view()
            return

        if etype == "busy" and req_id:
            matched = self._pop_by_request_id(req_id)
            if matched:
                self._set_status("La conversacion esta ocupada; intentalo al terminar el turno.", warn=True)
            return

        if etype == "error":
            self._handle_error_event(req_id, event)

    def _pop_by_request_id(self, req_id: str) -> str | None:
        for kind, op in list(self._pending_ops.items()):
            if op.request_id == req_id:
                self._clear_op(kind)
                return kind
        return None

    def _handle_error_event(self, req_id: str, event: Mapping[str, Any]) -> None:
        message = str(event.get("message", "") or "Error del bridge")
        code = str(event.get("code", "") or "")
        if req_id:
            matched = self._pop_by_request_id(req_id)
            if matched is None:
                return
            if code == "binding_sync_pending":
                self._set_status(message, warn=True)
                return
            self._set_status(message, error=True)
            if matched.startswith("model.action"):
                self.query_one("#mdl-mgmt-result", Static).update(terminal_literal(message))
            return

        # _handle_model del multiplexer emite error sin id; correlacionar por prefijo si hay pendiente.
        if message.startswith("model.list:") and "model.list" in self._pending_ops:
            self._clear_op("model.list")
            self._set_status(message, error=True)
        elif message.startswith("model.set:") and "model.set" in self._pending_ops:
            self._clear_op("model.set")
            self._set_status(message, error=True)
        elif message.startswith("credentials."):
            for kind in ("credentials.list", "credentials.set", "credentials.delete"):
                self._clear_op(kind)
            self._set_status(message, error=True)
        elif message.startswith("model.action"):
            for kind in [k for k in self._pending_ops if k.startswith("model.action")]:
                self._clear_op(kind)
            self._set_status(message, error=True)
            try:
                self.query_one("#mdl-mgmt-result", Static).update(terminal_literal(message))
            except NoMatches:
                pass

    def _handle_model_action_result(self, req_id: str, event: Mapping[str, Any]) -> None:
        matched = self._pop_by_request_id(req_id)
        if matched is None:
            return
        result = event.get("result")
        if not isinstance(result, Mapping):
            self._set_status("Respuesta invalida de model.action.", error=True)
            return
        operation = str(result.get("operation", "") or "")
        status = str(result.get("status", "") or "")
        summary = str(result.get("summary", "") or "")
        raw_details = result.get("details")
        details: Mapping[str, Any] = raw_details if isinstance(raw_details, Mapping) else {}

        if status == "approval_required":
            token = str(result.get("confirmation_token", "") or "")
            approval_id = str(result.get("approval_id", "") or "")
            if not token or not approval_id:
                self._set_status("El bridge solicito confirmacion sin identificador valido.", error=True)
                return
            pending = self._pending_grant or {}
            args = dict(pending.get("args") or {})
            self._pending_grant = {"operation": operation, "args": args, "approval_id": approval_id, "token": token}
            detail_line = ", ".join(f"{k}={v}" for k, v in args.items()) or operation
            self._app.push_screen(
                TypedConfirmationModal(
                    f"Confirmar accion de modelos: {operation}",
                    f"{summary}\nAlcance: {detail_line}",
                    token,
                ),
                self._on_model_action_confirmed,
            )
            return

        if operation == "status" and status == "ok":
            profiles, order = parse_management_status(details)
            self._profiles = profiles
            self._fallback_order = order
            self._render_management()
            return

        if operation == "fallback" and status == "ok":
            profiles, order = parse_management_status(details)
            self._profiles = profiles
            self._fallback_order = order
            self._render_management()

        text_lines = [f"{operation}: {status} · {summary}".strip(" ·")]
        if isinstance(details.get("latency_ms"), (int, float)):
            text_lines.append(f"Latencia: {details['latency_ms']} ms")
        if operation == "benchmark" and isinstance(details.get("aliases"), Mapping):
            for alias, row in details["aliases"].items():
                if isinstance(row, Mapping):
                    text_lines.append(
                        f"- {alias}: {row.get('status', '?')} · {row.get('latency_ms', '-')} ms · {row.get('tokens_per_second', '-')} tok/s"
                    )
        self.query_one("#mdl-mgmt-result", Static).update(terminal_literal("\n".join(text_lines)))
        self._set_status(summary or f"{operation}: {status}", ok=status == "ok", warn=status == "unavailable")

    def _on_model_action_confirmed(self, typed: str | None) -> None:
        grant = self._pending_grant
        self._pending_grant = None
        if not grant or typed is None or not self._scope_current():
            self._set_status("Accion de modelos cancelada.", warn=True)
            return
        op = str(grant["operation"])
        args = dict(grant["args"])
        try:
            req_id = self._app._bridge.send(
                "model.action",
                conversation_id=self._scope,
                operation=op,
                approval_id=grant["approval_id"],
                confirmation_token=typed,
                **args,
            )
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"No se pudo enviar confirmacion: {exc}", error=True)
            return
        timeout = DOWNLOAD_TIMEOUT if op == "download" else ACTION_TIMEOUT
        self._set_status(f"Ejecutando {op}...")
        self._start_op(f"model.action.{op}", req_id, timeout=timeout)

    # -- render ------------------------------------------------------------

    def _render_models(self) -> None:
        summaries = summarize_providers(self._models)
        prov_lines = []
        for item in summaries:
            line = f"● {item.provider} ({item.scope}): {item.status} · {item.ready_count}/{item.total_count}"
            if item.blockers:
                line += f" · bloqueo: {'; '.join(item.blockers)}"
            prov_lines.append(line)
        self.query_one("#mdl-providers", Static).update(
            terminal_literal("\n".join(prov_lines) or "Sin proveedores informados por el catalogo.")
        )

        list_view = self.query_one("#mdl-list", ListView)
        previous_index = list_view.index
        list_view.clear()
        if not self._models:
            list_view.append(
                ListItem(Static("Catalogo vacio para esta conversacion.", classes="mdl-row", markup=False))
            )
            self.query_one("#mdl-detail", Static).update("Sin modelos disponibles.")
            return
        for row in self._models:
            active_mark = "⊙" if row.target_id == self._active_model_id else "○"
            status_text = "listo" if row.ready else f"bloqueado: {row.blocker or 'no disponible'}"
            scope_text = "nube" if row.scope == "cloud" else "local"
            usage = " · en esta conversacion" if row.target_id == self._active_model_id else ""
            label = f"{active_mark} {row.display_name}  |  {row.provider} · {scope_text}  |  {status_text}{usage}"
            list_view.append(ListItem(Static(Text(terminal_literal(label)), classes="mdl-row", markup=False)))
        if previous_index is not None and 0 <= previous_index < len(self._models):
            list_view.index = previous_index
        elif self._models:
            list_view.index = 0
        self._update_model_detail()

    def _selected_model(self) -> ModelRow | None:
        list_view = self.query_one("#mdl-list", ListView)
        idx = list_view.index
        if idx is None or not 0 <= idx < len(self._models):
            return None
        return self._models[idx]

    def _update_model_detail(self) -> None:
        row = self._selected_model()
        detail = self.query_one("#mdl-detail", Static)
        use_btn = self.query_one("#mdl-use-btn", Button)
        if row is None:
            detail.update("Selecciona un modelo para ver su estado.")
            use_btn.disabled = True
            return
        caps = ", ".join(row.capabilities) if row.capabilities else "sin capacidades declaradas"
        blocker_text = f"\nMotivo de bloqueo: {row.blocker}" if not row.ready and row.blocker else ""
        detail.update(
            terminal_literal(
                f"{row.display_name} ({row.target_id}) · {row.provider} · {row.scope}\n"
                f"Estado: {'listo' if row.ready else 'no disponible'} · Capacidades: {caps}{blocker_text}"
            )
        )
        use_btn.disabled = not bool(self._scope)

    def _render_credentials(self) -> None:
        list_view = self.query_one("#mdl-cred-list", ListView)
        previous_index = list_view.index
        list_view.clear()
        if not self._credentials:
            list_view.append(ListItem(Static("Sin credenciales registradas.", classes="mdl-row", markup=False)))
            self.query_one("#mdl-cred-detail", Static).update("Sin credenciales registradas.")
            self.query_one("#mdl-cred-del-btn", Button).disabled = True
            return
        for row in self._credentials:
            line = f"{row.name}  ·  {credential_status_text(row)}"
            list_view.append(ListItem(Static(Text(terminal_literal(line)), classes="mdl-row", markup=False)))
        if previous_index is not None and 0 <= previous_index < len(self._credentials):
            list_view.index = previous_index
        else:
            list_view.index = 0
        self._update_credential_detail()

    def _selected_credential(self) -> CredentialRow | None:
        list_view = self.query_one("#mdl-cred-list", ListView)
        idx = list_view.index
        if idx is None or not 0 <= idx < len(self._credentials):
            return None
        return self._credentials[idx]

    def _update_credential_detail(self) -> None:
        row = self._selected_credential()
        detail = self.query_one("#mdl-cred-detail", Static)
        del_btn = self.query_one("#mdl-cred-del-btn", Button)
        if row is None:
            detail.update("Sin credencial seleccionada.")
            del_btn.disabled = True
            return
        profiles = ", ".join(row.profiles) if row.profiles else "ninguno asociado"
        detail.update(terminal_literal(f"{row.name} · {credential_status_text(row)}\nPerfiles: {profiles}"))
        del_btn.disabled = row.source != "store"

    def _update_effort_view(self) -> None:
        current = str(getattr(self._app, "_effort_level", "none") or "none")
        self.query_one("#mdl-effort-current", Static).update(terminal_literal(f"Nivel actual: {current}"))

    def _render_management(self) -> None:
        select = self.query_one("#mdl-mgmt-alias", Select)
        options = [(f"{p.alias} ({p.provider} · {p.scope})", p.alias) for p in self._profiles]
        with select.prevent(Select.Changed):
            select.set_options(options)
            if self._profiles:
                select.value = self._profiles[0].alias
        self.query_one("#mdl-fallback-input", Input).value = ", ".join(self._fallback_order)
        self._sync_management_controls()

    def _selected_profile(self) -> ManagementProfile | None:
        value = self.query_one("#mdl-mgmt-alias", Select).value
        alias = str(value) if value is not Select.BLANK else ""
        return next((p for p in self._profiles if p.alias == alias), None)

    def _sync_management_controls(self) -> None:
        profile = self._selected_profile()
        can_conn = profile is not None and profile.enabled
        can_dl = profile is not None and profile.enabled and profile.provider == "ollama" and profile.scope == "local"
        self.query_one("#mdl-mgmt-conn-btn", Button).disabled = not can_conn
        self.query_one("#mdl-mgmt-dl-btn", Button).disabled = not can_dl
        dl_input = self.query_one("#mdl-download-name", Input)
        if profile is not None and not dl_input.value.strip():
            dl_input.placeholder = profile.model

    def _set_status(self, text: str, *, ok: bool = False, warn: bool = False, error: bool = False) -> None:
        try:
            widget = self.query_one("#mdl-status", Static)
        except NoMatches:
            return
        widget.update(terminal_literal(text))
        widget.set_class(ok, "mdl-ok")
        widget.set_class(warn, "mdl-warn")
        widget.set_class(error, "mdl-error")

    # -- user actions ------------------------------------------------------

    def action_close_screen(self) -> None:
        self._models_closing = True
        self._cancel_all_pending()
        self.dismiss(None)

    def action_refresh_active(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._pane == "credentials":
            self._load_credentials()
        elif self._pane == "management":
            self._load_management_status()
        else:
            self._load_models()

    @on(Button.Pressed, "#mdl-nav-catalog")
    def _nav_catalog(self) -> None:
        self._select_pane("catalog")

    @on(Button.Pressed, "#mdl-nav-credentials")
    def _nav_credentials(self) -> None:
        self._select_pane("credentials")

    @on(Button.Pressed, "#mdl-nav-effort")
    def _nav_effort(self) -> None:
        self._select_pane("effort")

    @on(Button.Pressed, "#mdl-nav-management")
    def _nav_management(self) -> None:
        self._select_pane("management")

    @on(Button.Pressed, "#mdl-nav-back")
    def _nav_back(self) -> None:
        self.action_close_screen()

    @on(ListView.Highlighted, "#mdl-list")
    def _on_model_highlighted(self) -> None:
        self._update_model_detail()

    @on(ListView.Selected, "#mdl-list")
    def _on_model_selected(self) -> None:
        row = self._selected_model()
        if row is not None:
            self._apply_model_target(row.target_id)

    @on(Button.Pressed, "#mdl-use-btn")
    def _on_use_btn(self) -> None:
        row = self._selected_model()
        if row is not None:
            self._apply_model_target(row.target_id)

    @on(Button.Pressed, "#mdl-auto-btn")
    def _on_auto_btn(self) -> None:
        self._apply_model_target("auto")

    @on(Button.Pressed, "#mdl-refresh-btn")
    def _on_refresh_btn(self) -> None:
        self._load_models()

    def _apply_model_target(self, target_id: str) -> None:
        if not self._scope_current():
            return
        self._set_status(f"Aplicando modelo {target_id} en esta conversacion...")
        try:
            req_id = self._app._bridge.send("model.set", conversation_id=self._scope, model_id=target_id)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"No se pudo enviar model.set: {exc}", error=True)
            return
        self._start_op("model.set", req_id)

    @on(ListView.Highlighted, "#mdl-cred-list")
    def _on_cred_highlighted(self) -> None:
        self._update_credential_detail()

    @on(Button.Pressed, "#mdl-cred-refresh-btn")
    def _on_cred_refresh(self) -> None:
        self._load_credentials()

    @on(Button.Pressed, "#mdl-cred-set-btn")
    def _on_cred_set(self) -> None:
        if getattr(self._app, "demo_mode", False):
            self._set_status("Credenciales no disponibles en modo demo.", warn=True)
            return
        if not self._scope_current():
            return
        selected = self._selected_credential()
        suggestions = tuple(row.name for row in self._credentials)
        self._app.push_screen(
            CredentialSecretModal(
                initial_name=selected.name if selected else "",
                suggested_names=suggestions,
            ),
            self._on_credential_secret_submitted,
        )

    def _on_credential_secret_submitted(self, payload: tuple[str, str] | None) -> None:
        if payload is None or not self._scope_current():
            self._set_status("Configuracion de credencial cancelada.", warn=True)
            return
        name, secret = payload
        try:
            req_id = self._app._bridge.send(
                "credentials.set",
                conversation_id=self._scope,
                credential_name=name,
                secret=secret,
            )
        except Exception as exc:  # noqa: BLE001
            del secret
            self._set_status(f"No se pudo guardar {name}: {type(exc).__name__}", error=True)
            return
        del secret
        self._set_status(f"Guardando credencial {name} de forma segura...")
        self._start_op("credentials.set", req_id)

    @on(Button.Pressed, "#mdl-cred-del-btn")
    def _on_cred_delete(self) -> None:
        row = self._selected_credential()
        if row is None or row.source != "store" or not self._scope_current():
            return
        self._app.push_screen(
            ConfirmActionModal(
                f"Eliminar credencial {row.name}",
                f"Se eliminara el secreto almacenado para {row.name}. Los perfiles que dependen de el dejaran de estar listos.",
            ),
            lambda confirmed, name=row.name: self._confirm_delete_credential(name, confirmed),
        )

    def _confirm_delete_credential(self, name: str, confirmed: bool | None) -> None:
        if confirmed is not True or not self._scope_current():
            self._set_status("Eliminacion cancelada.", warn=True)
            return
        try:
            req_id = self._app._bridge.send(
                "credentials.delete",
                conversation_id=self._scope,
                credential_name=name,
            )
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"No se pudo eliminar {name}: {exc}", error=True)
            return
        self._set_status(f"Eliminando credencial {name}...")
        self._start_op("credentials.delete", req_id)

    @on(Button.Pressed, "#mdl-pane-effort Button")
    def _on_effort_btn(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if not btn_id.startswith("mdl-effort-"):
            return
        level = btn_id.removeprefix("mdl-effort-")
        if level in _EFFORT_CYCLE:
            self._app._run_command(f"/effort {level}", show_chat=False)
            self._set_status(f"Esfuerzo solicitado: {level}")

    @on(Select.Changed, "#mdl-mgmt-alias")
    def _on_mgmt_alias_changed(self) -> None:
        self._sync_management_controls()

    @on(Button.Pressed, "#mdl-mgmt-conn-btn")
    def _on_mgmt_conn(self) -> None:
        profile = self._selected_profile()
        if profile is None:
            return
        self._send_model_action("connection", {"alias": profile.alias})

    @on(Button.Pressed, "#mdl-mgmt-bench-btn")
    def _on_mgmt_bench(self) -> None:
        self._send_model_action("benchmark", {})

    @on(Button.Pressed, "#mdl-mgmt-dl-btn")
    def _on_mgmt_download(self) -> None:
        profile = self._selected_profile()
        if profile is None:
            return
        model_name = self.query_one("#mdl-download-name", Input).value.strip() or profile.model
        self._send_model_action("download", {"alias": profile.alias, "model": model_name})

    @on(Button.Pressed, "#mdl-mgmt-fb-btn")
    def _on_mgmt_fallback(self) -> None:
        raw = self.query_one("#mdl-fallback-input", Input).value
        order = [item.strip() for item in raw.split(",") if item.strip()]
        self._send_model_action("fallback", {"fallback_order": order})

    def _send_model_action(self, operation: str, args: dict[str, Any]) -> None:
        if not self._scope_current():
            return
        self._pending_grant = {"operation": operation, "args": dict(args)}
        try:
            req_id = self._app._bridge.send(
                "model.action",
                conversation_id=self._scope,
                operation=operation,
                **args,
            )
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"No se pudo enviar model.action ({operation}): {exc}", error=True)
            return
        timeout = DOWNLOAD_TIMEOUT if operation == "download" else ACTION_TIMEOUT
        self._set_status(f"Ejecutando {operation}...")
        self._start_op(f"model.action.{operation}", req_id, timeout=timeout)


def open_models(app: TerminalFaceApp, *, initial_pane: str = "catalog") -> ModelsScreen | None:
    """Abre la pantalla Modelos evitando duplicados si ya esta activa."""
    if isinstance(app.screen, ModelsScreen):
        return app.screen
    screen = ModelsScreen(app, initial_pane=initial_pane)
    app.push_screen(screen)
    return screen


def notify_models(app: TerminalFaceApp, event: dict[str, Any]) -> None:
    """Reenvia eventos relevantes si Modelos esta abierta y recuerda el modelo activo."""
    if str(event.get("type", "") or "") == "model.changed":
        model = event.get("model") or {}
        conv_id = str(event.get("conversation_id") or "")
        if not conv_id and getattr(app, "_bridge", None) is not None:
            try:
                conv_id = str(app._bridge.active_conversation_id)
            except Exception:  # noqa: BLE001
                conv_id = ""
        if isinstance(model, Mapping) and conv_id:
            target_id = str(model.get("target_id") or model.get("model") or "")
            if target_id and isinstance(getattr(app, "_model_targets_by_conv", None), dict):
                app._model_targets_by_conv[conv_id] = target_id
    for screen in reversed(app.screen_stack):
        if isinstance(screen, ModelsScreen):
            screen.on_bridge_event(event)
            break


def _register_palette_command() -> None:
    from nexo.terminal.palette import registrar_comando

    registrar_comando(
        "abrir-modelos",
        "Modelos y credenciales",
        "Abrir pantalla Modelos y credenciales (F2)",
        lambda app: open_models(app),
    )


_register_palette_command()
