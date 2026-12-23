"""Pantalla Ajustes (seccion 9): modelos, credenciales, nube, aislamiento, ejecucion, apariencia, canal y licencia.

Sustituye a la pantalla temporal ``Ajustes (legado)`` de S4.
Cliente in-process de ``cloud.policy.get/set``, ``isolation.get/set``,
``parallelism.set``, ``release.channel``, ``credentials.*``, ``model.*`` y
lectura de licencia via ``diagnostics.get`` (decision D9(a)).
"""

from __future__ import annotations

import platform
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import Button, ContentSwitcher, Input, ListItem, ListView, Select, Static

from nexo import __version__ as NEXO_VERSION
from nexo.execution_isolation import SANDBOX_MODES, SESSION_MODES
from nexo.isolation_settings import PROVIDERS as SANDBOX_PROVIDERS
from nexo.terminal.credentials_ui import (
    CredentialRow,
    CredentialSecretModal,
    TypedConfirmationModal,
    credential_status_text,
    parse_credentials_catalog,
)
from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.models import ModelRow, open_models, parse_model_catalog
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from textual.timer import Timer

REQUEST_TIMEOUT = 20.0
RELEASE_CHECK_TIMEOUT = 150.0
RELEASE_DOWNLOAD_TIMEOUT = 300.0
ISOLATION_POLL_SECONDS = 2.5
ISOLATION_POLL_MAX = 12

_REPO_PATTERN = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}$")
_MODE_RANK = {"untrusted_only": 0, "auto": 1, "strict": 2}
_ENV_LOCK_BY_FIELD = {
    "mode": "NEXO_SANDBOX_MODE",
    "provider": "NEXO_SANDBOX_PROVIDER",
    "image": "NEXO_SANDBOX_IMAGE",
    "memory": "NEXO_SANDBOX_MEMORY",
    "cpus": "NEXO_SANDBOX_CPUS",
    "pids_limit": "NEXO_SANDBOX_PIDS_LIMIT",
    "session": "NEXO_SANDBOX_SESSION",
    "host_on_approval": "NEXO_SANDBOX_HOST_ON_APPROVAL",
}
_RELEASE_TARGETS = (
    "windows-x64",
    "windows-arm64",
    "macos-x64",
    "macos-arm64",
    "linux-x64",
    "linux-arm64",
)

_SECTION_CSS = """
#st-columns { height: 1fr; }
#st-rail { width: 26; background: $panel; border-right: solid $line; padding: 0 1; }
.st-rail-heading { color: $muted; text-style: bold; padding: 1 0 0 0; height: auto; }
.st-rail-btn {
    width: 100%; height: auto; min-height: 1; border: none;
    background: $panel; color: $muted; content-align: left middle; padding: 0 1; margin: 0;
}
.st-rail-btn.selected { background: $accw; color: $accent; text-style: bold; }
.st-rail-btn:focus { background: $accent; color: $bg; text-style: bold; }
#st-main { width: 1fr; height: 1fr; padding: 0 1; background: $main; }
#st-status { height: auto; padding: 0 1; color: $muted; background: $panel; border-bottom: solid $line; }
#st-status.st-ok { color: $green; }
#st-status.st-warn { color: $orange; }
#st-status.st-error { color: $red; }
#st-work, .st-pane { height: 1fr; }
.st-heading { color: $text; text-style: bold; padding: 1 0 0 0; height: auto; }
.st-card { background: $panel2; color: $text; border: round $line; padding: 0 1; margin: 0 0 1 0; height: auto; }
.st-meta { color: $muted; height: auto; }
.st-warn-box { background: $warnw; color: $orange; border: round $orange; padding: 0 1; margin: 0 0 1 0; height: auto; }
.st-actions { height: auto; overflow-x: auto; padding: 0 0 1 0; }
.st-actions Button { width: auto; min-width: 0; margin: 0 1 0 0; }
.st-par-btn { width: auto; min-width: 4; margin: 0 1 0 0; background: $panel3; color: $text; }
.st-par-btn.selected { background: $accf; color: $onf; text-style: bold; }
#st-cred-list { height: auto; min-height: 4; max-height: 10; background: $main; border: round $line; }
#st-cred-list ListItem { background: transparent; height: auto; }
.st-cred-row { width: 1fr; height: auto; padding: 0 1; color: $text; background: $main; }
#st-cred-list ListItem.-highlight .st-cred-row { background: $panel3; color: $text; }
#st-cred-list:focus ListItem.-highlight .st-cred-row { background: $accw; color: $accent; text-style: bold; }
.st-compact #st-columns { layout: vertical; }
.st-compact #st-rail {
    width: 100%; height: auto; max-height: 5; layout: horizontal;
    overflow-x: auto; border-right: none; border-bottom: solid $line;
}
.st-compact .st-rail-heading { display: none; }
.st-compact .st-rail-btn { width: auto; margin: 0 1 0 0; }
.st-short .st-compact #st-rail, .st-short#section-settings.st-compact #st-rail { max-height: 2; padding: 0; }
.st-short #st-status { padding: 0 1; }
.st-short .st-heading, .st-short .st-actions { padding: 0; }
.st-short .st-card, .st-short .st-warn-box { margin: 0; padding: 0 1; }
.st-short #st-cred-list { min-height: 2; max-height: 3; }
"""

_PANES = (
    ("models", "Modelos"),
    ("credentials", "Credenciales"),
    ("cloud", "Nube y red"),
    ("isolation", "Aislamiento"),
    ("execution", "Ejecucion"),
    ("appearance", "Apariencia"),
    ("release", "Canal de version"),
    ("license", "Cuenta y licencia"),
)


def _default_release_target() -> str:
    sys_name = {"darwin": "macos", "windows": "windows"}.get(platform.system().lower(), platform.system().lower())
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    candidate = f"{sys_name}-{arch}"
    return candidate if candidate in _RELEASE_TARGETS else "windows-x64"


def _is_isolation_downgrade(current: Mapping[str, Any], changes: Mapping[str, Any]) -> tuple[bool, bool, str]:
    """Detecta cambios que reducen seguridad de aislamiento.

    Devuelve ``(es_reduccion, exige_token_tecleado, motivo)``.
    """
    reasons: list[str] = []
    strict_token = False
    if changes.get("host_on_approval") is True and not bool(current.get("host_on_approval")):
        strict_token = True
        reasons.append("Permitira ejecutar comandos en el host anfitrion tras aprobacion.")
    if "provider" in changes and changes["provider"] == "none" and current.get("provider") != "none":
        strict_token = True
        reasons.append("Desactivara el proveedor de sandbox (provider=none).")
    if "mode" in changes:
        old_rank = _MODE_RANK.get(str(current.get("mode", "")), 0)
        new_rank = _MODE_RANK.get(str(changes["mode"]), 0)
        if new_rank < old_rank:
            reasons.append(f"Reducira el modo de aislamiento de {current.get('mode')} a {changes['mode']}.")
    if changes.get("session") == "persistent" and current.get("session") == "oneshot":
        reasons.append("Cambiara la sesion de sandbox de efimera (oneshot) a persistente.")
    return bool(reasons), strict_token, " ".join(reasons)


def format_cloud_status(policy: Mapping[str, Any]) -> str:
    """Resumen honesto de la politica cloud del proyecto activo."""
    if not policy.get("available"):
        return str(policy.get("reason") or "Abre una carpeta como proyecto para configurar politicas de nube.")
    if policy.get("requires_reconsent"):
        return "Consentimiento obsoleto: vuelve a confirmar para permitir modelos cloud."
    if policy.get("inherits_global"):
        return "Hereda configuracion global (sin politica guardada en el proyecto)."
    return "Permitida para este proyecto." if policy.get("enabled") else "Desactivada: todo permanece local."


@dataclass
class _PendingSettingOp:
    request_id: str
    kind: str
    timer: Timer
    review: tuple[str, str, dict[str, Any]] | None = None


@registrar_pantalla
class SettingsSection(TerminalSection):
    """Seccion 9: Ajustes unificados del runtime y preferencias locales."""

    section_id = "settings"
    title = "Ajustes"
    navigation_number = 9
    placeholder = False
    shortcuts = "↑↓/Tab Navegar · F2 Modelos · F5 Diagnostico · r Refrescar · Ctrl+K Comandos"
    event_types = (
        "ready",
        "conversation.changed",
        "conversation.catalog",
        "model.*",
        "credentials.*",
        "credential.*",
        "cloud.policy.changed",
        "isolation.changed",
        "parallelism.changed",
        "release.channel.result",
        "diagnostics.snapshot",
        "effort.changed",
        "mission.snapshot",
        "runtime.status",
        "ack",
        "busy",
        "error",
    )
    BINDINGS = [Binding("r", "reload_pane", "Refrescar")]
    DEFAULT_CSS = _SECTION_CSS

    def __init__(self) -> None:
        super().__init__()
        self._pane = "models"
        self._scope = ""
        self._loaded_scope = ""
        self._pending_ops: dict[str, _PendingSettingOp] = {}
        self._models: tuple[ModelRow, ...] = ()
        self._credentials: tuple[CredentialRow, ...] = ()
        self._cloud_policy: dict[str, Any] | None = None
        self._isolation: dict[str, Any] | None = None
        self._isolation_poll_tries = 0
        self._isolation_poll_timer: Timer | None = None
        self._isolation_polling = False
        self._explicit_refresh_ops: set[str] = set()
        self._parallelism: int | None = None
        self._release_candidate: dict[str, Any] | None = None
        self._release_plan: dict[str, Any] | None = None
        self._release_checked_repo = ""
        self._license_snapshot: dict[str, Any] | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="st-columns"):
            with VerticalScroll(id="st-rail"):
                for pane_id, label in _PANES:
                    classes = "st-rail-btn selected" if pane_id == "models" else "st-rail-btn"
                    yield Button(label, id=f"st-nav-{pane_id}", classes=classes)
                yield Static("OTRAS PANTALLAS", classes="st-rail-heading", markup=False)
                yield Button("Modelos (F2)", id="st-open-models-btn", classes="st-rail-btn")
                yield Button("Diagnostico (F5)", id="st-open-diag-btn", classes="st-rail-btn")
            with Vertical(id="st-main"):
                yield Static("Ajustes", id="st-status", markup=False)
                with ContentSwitcher(initial="st-pane-models", id="st-work"):
                    # 1. Modelos
                    with VerticalScroll(id="st-pane-models", classes="st-pane"):
                        yield Static("Modelos de esta conversacion", classes="st-heading", markup=False)
                        yield Static(
                            "El selector de modelos opera por conversacion (sin cambio global).",
                            id="st-models-summary",
                            classes="st-card",
                            markup=False,
                        )
                        with Horizontal(classes="st-actions"):
                            yield Button("Abrir Modelos (F2)...", id="st-models-open-btn", variant="primary")
                            yield Button("Refrescar modelos", id="st-models-refresh-btn")

                    # 2. Credenciales
                    with VerticalScroll(id="st-pane-credentials", classes="st-pane"):
                        yield Static("Credenciales de proveedores", classes="st-heading", markup=False)
                        yield Static(
                            "Solo nombres y estado. Los secretos nunca pasan por chat, logs ni capturas.",
                            classes="st-meta",
                            markup=False,
                        )
                        yield ListView(id="st-cred-list")
                        yield Static(
                            "Sin credencial seleccionada.", id="st-cred-detail", classes="st-card", markup=False
                        )
                        with Horizontal(classes="st-actions"):
                            yield Button("Configurar credencial...", id="st-cred-set-btn", variant="primary")
                            yield Button("Eliminar...", id="st-cred-del-btn", variant="error", disabled=True)
                            yield Button("Refrescar", id="st-cred-refresh-btn")

                    # 3. Nube y red
                    with VerticalScroll(id="st-pane-cloud", classes="st-pane"):
                        yield Static("Politica de modelos en la nube", classes="st-heading", markup=False)
                        yield Static(
                            "Al habilitar nube, prompts, contexto adjunto y metadatos del turno pueden salir hacia el proveedor cloud configurado.",
                            classes="st-warn-box",
                            markup=False,
                        )
                        yield Static("Cargando politica cloud...", id="st-cloud-info", classes="st-card", markup=False)
                        with Horizontal(classes="st-actions"):
                            yield Button(
                                "Permitir / Renovar nube...",
                                id="st-cloud-enable-btn",
                                variant="primary",
                                disabled=True,
                            )
                            yield Button("Revocar nube...", id="st-cloud-revoke-btn", variant="error", disabled=True)
                            yield Button("Recargar", id="st-cloud-refresh-btn")

                    # 4. Aislamiento
                    with VerticalScroll(id="st-pane-isolation", classes="st-pane"):
                        yield Static("Aislamiento de ejecucion", classes="st-heading", markup=False)
                        yield Static(
                            "Cargando estado de aislamiento...", id="st-iso-status", classes="st-card", markup=False
                        )
                        yield Static("", id="st-iso-warnings", classes="st-meta", markup=False)
                        yield Static("Modo de sandbox:", classes="st-meta", markup=False)
                        yield Select[str](
                            [(m, m) for m in SANDBOX_MODES],
                            value=SANDBOX_MODES[0],
                            id="st-iso-mode",
                        )
                        yield Static("Sesion de sandbox:", classes="st-meta", markup=False)
                        yield Select[str](
                            [(s, s) for s in SESSION_MODES],
                            value=SESSION_MODES[0],
                            id="st-iso-session",
                        )
                        yield Static("Proveedor de aislamiento:", classes="st-meta", markup=False)
                        yield Select[str](
                            [(p, p) for p in SANDBOX_PROVIDERS],
                            value=SANDBOX_PROVIDERS[0],
                            id="st-iso-provider",
                        )
                        yield Static("Permitir ejecucion en host tras aprobacion:", classes="st-meta", markup=False)
                        yield Select[str](
                            [("No (desactivado)", "no"), ("Si (reduce aislamiento)", "yes")],
                            value="no",
                            id="st-iso-host",
                        )
                        yield Static("Imagen / Memoria / CPUs / Limite PIDs:", classes="st-meta", markup=False)
                        yield Input(value="", placeholder="Imagen contenedor", id="st-iso-image")
                        yield Input(value="", placeholder="Memoria (ej. 2g)", id="st-iso-memory")
                        yield Input(value="", placeholder="CPUs (ej. 2)", id="st-iso-cpus")
                        yield Input(value="", placeholder="PIDs (16..32768)", id="st-iso-pids")
                        with Horizontal(classes="st-actions"):
                            yield Button("Aplicar aislamiento", id="st-iso-apply-btn", variant="primary")
                            yield Button("Recargar", id="st-iso-refresh-btn")

                    # 5. Ejecucion
                    with VerticalScroll(id="st-pane-execution", classes="st-pane"):
                        yield Static("Ejecucion y paralelismo", classes="st-heading", markup=False)
                        yield Static(
                            "Limite maximo de conversaciones simultaneas (1..8):",
                            id="st-par-current",
                            classes="st-card",
                            markup=False,
                        )
                        with Horizontal(classes="st-actions"):
                            for limit in range(1, 9):
                                yield Button(str(limit), id=f"st-par-{limit}", classes="st-par-btn")
                        yield Static("Esfuerzo y permisos", classes="st-heading", markup=False)
                        yield Static("", id="st-exec-effort", classes="st-card", markup=False)
                        with Horizontal(classes="st-actions"):
                            yield Button("Ciclar esfuerzo (Ctrl+E)", id="st-exec-effort-btn")

                    # 6. Apariencia
                    with VerticalScroll(id="st-pane-appearance", classes="st-pane"):
                        yield Static("Apariencia local de la terminal", classes="st-heading", markup=False)
                        yield Static(
                            "Preferencia local de esta interfaz (no es una operacion del bridge).",
                            classes="st-meta",
                            markup=False,
                        )
                        yield Static("", id="st-theme-state", classes="st-card", markup=False)
                        with Horizontal(classes="st-actions"):
                            yield Button("Oscuro", id="st-theme-dark")
                            yield Button("Claro", id="st-theme-light")
                            yield Button("Sistema (oscuro)", id="st-theme-system")

                    # 7. Canal de version
                    with VerticalScroll(id="st-pane-release", classes="st-pane"):
                        yield Static("Canal de version (GitHub Releases)", classes="st-heading", markup=False)
                        yield Static(
                            f"Version instalada: {NEXO_VERSION} · Nexo verifica SHA-256 y nunca lanza instaladores automaticamente.",
                            id="st-rel-current",
                            classes="st-card",
                            markup=False,
                        )
                        yield Static("Repositorio GitHub (owner/repo):", classes="st-meta", markup=False)
                        yield Input(value="", placeholder="owner/nexo", id="st-rel-repo")
                        yield Static("Plataforma destino:", classes="st-meta", markup=False)
                        yield Select[str](
                            [(t, t) for t in _RELEASE_TARGETS],
                            value=_default_release_target(),
                            id="st-rel-target",
                        )
                        yield Static("Formato paquete Linux (opcional):", classes="st-meta", markup=False)
                        yield Select[str](
                            [("Predeterminado", ""), ("deb (solo Linux)", "deb")],
                            value="",
                            id="st-rel-format",
                        )
                        with Horizontal(classes="st-actions"):
                            yield Button("Comprobar canal...", id="st-rel-check-btn", variant="primary")
                        yield Static(
                            "Sin comprobacion reciente.", id="st-rel-candidate", classes="st-card", markup=False
                        )
                        yield Static("Carpeta absoluta de descarga:", classes="st-meta", markup=False)
                        yield Input(value="", placeholder="C:\\ruta\\descargas", id="st-rel-outdir")
                        with Horizontal(classes="st-actions"):
                            yield Button("Preparar descarga...", id="st-rel-prepare-btn", disabled=True)

                    # 8. Cuenta y licencia (D9a)
                    with VerticalScroll(id="st-pane-license", classes="st-pane"):
                        yield Static("Cuenta y licencia", classes="st-heading", markup=False)
                        yield Static(
                            "Cargando estado de licencia...", id="st-lic-info", classes="st-card", markup=False
                        )
                        yield Static(
                            "Lectura via diagnostics.get. Para importar o limpiar licencia usa Diagnostico (F5) o el comando CLI: nexo license",
                            id="st-lic-note",
                            classes="st-meta",
                            markup=False,
                        )
                        with Horizontal(classes="st-actions"):
                            yield Button("Abrir Diagnostico (F5)", id="st-lic-diag-btn", variant="primary")
                            yield Button("Refrescar estado", id="st-lic-refresh-btn")

    def on_mount(self) -> None:
        self._apply_responsive()
        self._render_appearance()
        self._render_execution()

    def on_unmount(self) -> None:
        self._cancel_all_pending()
        self._stop_isolation_poll()

    def on_resize(self, event: events.Resize) -> None:
        self._apply_responsive()

    def on_show(self) -> None:
        self._apply_responsive()
        self._ensure_loaded()
        self._maybe_poll_isolation()

    def on_hide(self) -> None:
        self._isolation_polling = False
        self._stop_isolation_poll()

    def _apply_responsive(self) -> None:
        try:
            cols = self.query_one("#st-columns", Horizontal)
        except NoMatches:
            return
        self.set_class(self.app.size.width < 100, "st-compact")
        self.set_class(self.app.size.height < 24, "st-short")
        cols.refresh(layout=True)

    def _active_scope(self) -> str:
        bridge = getattr(self.app, "_bridge", None)
        if bridge is None:
            return ""
        try:
            return str(bridge.active_conversation_id)
        except Exception:  # noqa: BLE001
            return ""

    def _ensure_loaded(self, *, force: bool = False) -> None:
        scope = self._active_scope()
        if not scope:
            self._set_status("Bridge no conectado.", error=True)
            return
        if scope != self._scope:
            self._reset_for_scope(scope)
        if force or self._loaded_scope != scope:
            self._loaded_scope = scope
            self._load_all_for_scope(scope)

    def _reset_for_scope(self, new_scope: str) -> None:
        self._scope = new_scope
        self._loaded_scope = ""
        self._cancel_all_pending()
        self._stop_isolation_poll()
        self._cloud_policy = None
        self._isolation = None
        self._isolation_poll_tries = 0
        self._isolation_polling = False
        self._explicit_refresh_ops.clear()
        self._release_candidate = None
        self._release_plan = None
        self._license_snapshot = None
        self._render_cloud_policy()
        self._render_isolation()
        self._render_release_candidate()
        self._render_license()

    def _load_all_for_scope(self, scope: str) -> None:
        self._send_scoped("model.list", "model.list", scope)
        self._send_scoped("credentials.list", "credentials.list", scope)
        self._send_scoped("cloud.policy.get", "cloud.policy.get", scope)
        self._send_scoped("isolation.get", "isolation.get", scope)
        self._send_scoped("diagnostics.get", "diagnostics.get", scope)

    def _send_scoped(
        self,
        op_key: str,
        request_type: str,
        scope: str,
        *,
        timeout: float = REQUEST_TIMEOUT,
        review: tuple[str, str, dict[str, Any]] | None = None,
        **fields: Any,
    ) -> None:
        bridge = getattr(self.app, "_bridge", None)
        if bridge is None:
            self._set_status("Bridge no conectado.", error=True)
            return
        try:
            if request_type == "model.list":
                req_id = bridge.send("model.list", conversation_id=scope)
            elif request_type == "credentials.list":
                req_id = bridge.send("credentials.list", conversation_id=scope)
            elif request_type == "credentials.set":
                req_id = bridge.send("credentials.set", conversation_id=scope, **fields)
            elif request_type == "credentials.delete":
                req_id = bridge.send("credentials.delete", conversation_id=scope, **fields)
            elif request_type == "cloud.policy.get":
                req_id = bridge.send("cloud.policy.get", conversation_id=scope, **fields)
            elif request_type == "cloud.policy.set":
                req_id = bridge.send("cloud.policy.set", conversation_id=scope, **fields)
            elif request_type == "isolation.get":
                req_id = bridge.send("isolation.get", conversation_id=scope)
            elif request_type == "isolation.set":
                req_id = bridge.send("isolation.set", conversation_id=scope, **fields)
            elif request_type == "parallelism.set":
                req_id = bridge.send("parallelism.set", **fields)
            elif request_type == "release.channel":
                req_id = bridge.send("release.channel", conversation_id=scope, **fields)
            elif request_type == "diagnostics.get":
                req_id = bridge.send("diagnostics.get", conversation_id=scope)
            else:
                raise ValueError(f"Tipo de request no soportado: {request_type}")
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"Error al enviar {request_type}: {type(exc).__name__}", error=True)
            return
        self._clear_op(op_key)
        timer = self.set_timer(timeout, lambda k=op_key, rid=req_id: self._on_timeout(k, rid))
        self._pending_ops[op_key] = _PendingSettingOp(request_id=req_id, kind=op_key, timer=timer, review=review)

    def _clear_op(self, op_key: str) -> None:
        op = self._pending_ops.pop(op_key, None)
        if op is not None:
            try:
                op.timer.stop()
            except Exception:  # noqa: BLE001
                pass

    def _pop_by_id(self, req_id: str) -> str | None:
        for key, op in list(self._pending_ops.items()):
            if op.request_id == req_id:
                self._clear_op(key)
                return key
        return None

    def _cancel_all_pending(self) -> None:
        for op in self._pending_ops.values():
            try:
                op.timer.stop()
            except Exception:  # noqa: BLE001
                pass
        self._pending_ops.clear()

    def _stop_isolation_poll(self) -> None:
        if self._isolation_poll_timer is not None:
            try:
                self._isolation_poll_timer.stop()
            except Exception:  # noqa: BLE001
                pass
            self._isolation_poll_timer = None

    def _on_timeout(self, op_key: str, req_id: str) -> None:
        op = self._pending_ops.get(op_key)
        if op is None or op.request_id != req_id:
            return
        self._pending_ops.pop(op_key, None)
        self._set_status(f"Tiempo de espera agotado ({op_key}).", error=True)

    # -- bridge events -----------------------------------------------------

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        if not self.is_mounted:
            return
        etype = str(event.get("type", "") or "")
        req_id = str(event.get("id", "") or "")
        active_scope = self._active_scope()
        if active_scope and active_scope != self._scope:
            self._reset_for_scope(active_scope)
            if getattr(getattr(self.app, "shell", None), "active", "") == "settings":
                self._ensure_loaded()

        if etype == "parallelism.changed":
            self._clear_op("parallelism.set")
            raw_limit = event.get("parallelism")
            if isinstance(raw_limit, int) and not isinstance(raw_limit, bool):
                self._parallelism = raw_limit
                self._render_execution()
                if self._loaded_scope:
                    self._set_status(f"Paralelismo confirmado: {raw_limit}.", ok=True)
            return

        if etype == "effort.changed":
            self._render_execution()
            return

        if (
            etype in {"ready", "mission.snapshot"}
            and getattr(getattr(self.app, "shell", None), "active", "") == "settings"
        ):
            self._ensure_loaded()
            if etype == "ready":
                return

        if etype == "conversation.changed":
            if getattr(getattr(self.app, "shell", None), "active", "") == "settings":
                self._ensure_loaded(force=True)
            return

        if etype == "model.catalog":
            self._clear_op("model.list")
            self._models = parse_model_catalog(event)
            self._render_models_summary()
            return

        if etype == "model.changed":
            self._render_models_summary()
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

        if etype == "cloud.policy.changed":
            if self._receive_setting_review("cloud.policy.set", req_id, event, event.get("policy")):
                return
            matched = self._pop_by_id(req_id) if req_id else None
            if matched is None:
                self._clear_op("cloud.policy.get")
                self._clear_op("cloud.policy.set")
            policy = event.get("policy")
            if isinstance(policy, Mapping):
                self._cloud_policy = dict(policy)
                self._render_cloud_policy()
                announce = matched == "cloud.policy.set" or "cloud.policy.get" in self._explicit_refresh_ops
                self._explicit_refresh_ops.discard("cloud.policy.get")
                if announce:
                    self._set_status(format_cloud_status(self._cloud_policy), ok=True)
            return

        if etype == "isolation.changed":
            if self._receive_setting_review("isolation.set", req_id, event, event.get("isolation")):
                return
            matched = self._pop_by_id(req_id) if req_id else None
            if matched is None:
                self._clear_op("isolation.get")
                self._clear_op("isolation.set")
            from_poll = self._isolation_polling and matched != "isolation.set"
            self._isolation_polling = False
            explicit = "isolation.get" in self._explicit_refresh_ops
            self._explicit_refresh_ops.discard("isolation.get")
            isolation = event.get("isolation")
            if isinstance(isolation, Mapping):
                self._isolation = dict(isolation)
                self._render_isolation(sync_inputs=not from_poll)
                self._maybe_poll_isolation()
                if matched == "isolation.set":
                    self._set_status("Preferencias de aislamiento actualizadas.", ok=True)
                elif explicit:
                    self._set_status("Estado de aislamiento actualizado.", ok=True)
            return

        if etype == "release.channel.result":
            if req_id:
                self._pop_by_id(req_id)
            self._handle_release_result(event)
            return

        if etype == "diagnostics.snapshot":
            if req_id:
                self._pop_by_id(req_id)
            else:
                self._clear_op("diagnostics.get")
            diag = event.get("diagnostics")
            if isinstance(diag, Mapping):
                lic = diag.get("license")
                self._license_snapshot = dict(lic) if isinstance(lic, Mapping) else {}
                self._render_license()
            return

        if etype == "busy" and req_id:
            matched = self._pop_by_id(req_id)
            if matched:
                self._set_status(f"Conversacion ocupada; {matched} no se aplico.", warn=True)
            return

        if etype == "error":
            self._handle_error_event(req_id, event)

    def _handle_error_event(self, req_id: str, event: Mapping[str, Any]) -> None:
        message = str(event.get("message", "") or "Error del bridge")
        if req_id:
            matched = self._pop_by_id(req_id)
            if matched is not None:
                self._set_status(message, error=True)
                if matched.startswith("cloud.policy"):
                    self._render_cloud_policy()
            return
        lowered = message.lower()
        for prefix, op_keys in (
            ("parallelism", ("parallelism.set",)),
            ("model.list:", ("model.list",)),
            ("cloud.policy", ("cloud.policy.get", "cloud.policy.set")),
            ("isolation", ("isolation.get", "isolation.set")),
            ("credentials.", ("credentials.list", "credentials.set", "credentials.delete")),
            ("release.channel", ("release.channel",)),
            ("diagnostics.", ("diagnostics.get",)),
        ):
            if lowered.startswith(prefix) or (prefix == "parallelism" and prefix in lowered):
                matched_any = False
                for key in op_keys:
                    if key in self._pending_ops:
                        self._clear_op(key)
                        matched_any = True
                if matched_any:
                    self._set_status(message, error=True)
                    if prefix == "cloud.policy":
                        self._render_cloud_policy()
                    return

    # -- render helpers ----------------------------------------------------

    def _select_pane(self, pane: str) -> None:
        self._pane = pane
        self.query_one("#st-work", ContentSwitcher).current = f"st-pane-{pane}"
        for pane_id, _ in _PANES:
            self.query_one(f"#st-nav-{pane_id}", Button).set_class(pane_id == pane, "selected")
        self._ensure_loaded()

    def _set_status(self, text: str, *, ok: bool = False, warn: bool = False, error: bool = False) -> None:
        try:
            widget = self.query_one("#st-status", Static)
        except NoMatches:
            return
        widget.update(terminal_literal(text))
        widget.set_class(ok, "st-ok")
        widget.set_class(warn, "st-warn")
        widget.set_class(error, "st-error")

    def _render_models_summary(self) -> None:
        identity = getattr(getattr(self.app, "shell", None), "identity", {}) or {}
        active_model = str(identity.get("model") or "auto / segun conversacion")
        total = len([m for m in self._models if m.target_id != "auto"])
        ready = len([m for m in self._models if m.target_id != "auto" and m.ready])
        lines = [
            f"Conversacion activa: {self._scope or 'sin conexion'}",
            f"Modelo actual: {active_model}",
            f"Catalogo informado: {ready} listos de {total} modelos configurados/descubiertos.",
        ]
        self.query_one("#st-models-summary", Static).update(terminal_literal("\n".join(lines)))

    def _render_credentials(self) -> None:
        list_view = self.query_one("#st-cred-list", ListView)
        previous = list_view.index
        list_view.clear()
        if not self._credentials:
            list_view.append(ListItem(Static("Sin credenciales configuradas.", classes="st-cred-row", markup=False)))
            self.query_one("#st-cred-detail", Static).update("Sin credenciales registradas.")
            self.query_one("#st-cred-del-btn", Button).disabled = True
            return
        for row in self._credentials:
            text = f"{row.name} · {credential_status_text(row)}"
            list_view.append(ListItem(Static(Text(terminal_literal(text)), classes="st-cred-row", markup=False)))
        list_view.index = previous if previous is not None and 0 <= previous < len(self._credentials) else 0
        self._update_credential_detail()

    def _selected_credential(self) -> CredentialRow | None:
        idx = self.query_one("#st-cred-list", ListView).index
        if idx is None or not 0 <= idx < len(self._credentials):
            return None
        return self._credentials[idx]

    def _update_credential_detail(self) -> None:
        row = self._selected_credential()
        del_btn = self.query_one("#st-cred-del-btn", Button)
        detail = self.query_one("#st-cred-detail", Static)
        if row is None:
            detail.update("Sin credencial seleccionada.")
            del_btn.disabled = True
            return
        profiles = ", ".join(row.profiles) if row.profiles else "ninguno"
        detail.update(terminal_literal(f"{row.name} · {credential_status_text(row)}\nPerfiles: {profiles}"))
        del_btn.disabled = row.source != "store"

    def _render_cloud_policy(self) -> None:
        info = self.query_one("#st-cloud-info", Static)
        enable_btn = self.query_one("#st-cloud-enable-btn", Button)
        revoke_btn = self.query_one("#st-cloud-revoke-btn", Button)
        policy = self._cloud_policy
        if policy is None:
            info.update("Cargando politica cloud...")
            enable_btn.disabled = True
            revoke_btn.disabled = True
            return
        available = bool(policy.get("available"))
        enabled = bool(policy.get("enabled"))
        configured = bool(policy.get("configured"))
        reconsent = bool(policy.get("requires_reconsent"))
        project_id = str(policy.get("project_id") or "sin proyecto")
        consent_ver = str(policy.get("consent_version") or "-")
        current_ver = str(policy.get("current_consent_version") or "-")
        lines = [
            f"Proyecto: {project_id}",
            f"Estado: {format_cloud_status(policy)}",
            f"Version consentimiento: {consent_ver} (vigente: {current_ver})",
            "Alcance y confirmacion: solo este proyecto; habilitar egreso exige confirmacion.",
        ]
        info.update(terminal_literal("\n".join(lines)))
        enable_btn.label = "Renovar nube..." if enabled and not reconsent else "Permitir nube..."
        enable_btn.disabled = not available
        revoke_btn.disabled = not available or (configured and not enabled)

    def _render_isolation(self, *, sync_inputs: bool = True) -> None:
        info = self.query_one("#st-iso-status", Static)
        warnings = self.query_one("#st-iso-warnings", Static)
        if self._isolation is None:
            info.update("Cargando preferencias y estado de aislamiento...")
            warnings.update("")
            return
        raw_prefs = self._isolation.get("preferences")
        raw_status = self._isolation.get("status")
        prefs: Mapping[str, Any] = raw_prefs if isinstance(raw_prefs, Mapping) else {}
        status: Mapping[str, Any] = raw_status if isinstance(raw_status, Mapping) else {}
        restart = bool(self._isolation.get("restart_required"))
        env_locked = list(self._isolation.get("env_locked") or [])

        reason = str(status.get("reason") or "sin motivo")
        if reason == "detecting":
            tier_text = "detectando entorno de sandbox en segundo plano..."
        else:
            tier_text = (
                f"Tier: {status.get('kind', 'none')}/{status.get('provider', 'none')} · "
                f"disponible={bool(status.get('available'))} · real={bool(status.get('real'))} · "
                f"ejecutable={bool(status.get('can_execute'))} · {reason}"
            )
        info.update(terminal_literal(tier_text))
        warn_parts: list[str] = []
        if restart:
            warn_parts.append("Requiere reiniciar el runtime para aplicar proveedor, imagen o limites.")
        if env_locked:
            warn_parts.append(f"Bloqueado por variables de entorno: {', '.join(str(x) for x in env_locked)}")
        warnings.update(terminal_literal("\n".join(warn_parts)))

        if sync_inputs:
            self._set_select_silent("#st-iso-mode", str(prefs.get("mode") or SANDBOX_MODES[0]), SANDBOX_MODES)
            self._set_select_silent("#st-iso-session", str(prefs.get("session") or SESSION_MODES[0]), SESSION_MODES)
            self._set_select_silent(
                "#st-iso-provider", str(prefs.get("provider") or SANDBOX_PROVIDERS[0]), SANDBOX_PROVIDERS
            )
            host_val = "yes" if bool(prefs.get("host_on_approval")) else "no"
            self._set_select_silent("#st-iso-host", host_val, ("no", "yes"))
            self.query_one("#st-iso-image", Input).value = str(prefs.get("image") or "")
            self.query_one("#st-iso-memory", Input).value = str(prefs.get("memory") or "")
            self.query_one("#st-iso-cpus", Input).value = str(prefs.get("cpus") or "")
            self.query_one("#st-iso-pids", Input).value = str(prefs.get("pids_limit") or "")

        locked_set = {str(x) for x in env_locked}
        for field, selector in (
            ("mode", "#st-iso-mode"),
            ("session", "#st-iso-session"),
            ("provider", "#st-iso-provider"),
            ("host_on_approval", "#st-iso-host"),
            ("image", "#st-iso-image"),
            ("memory", "#st-iso-memory"),
            ("cpus", "#st-iso-cpus"),
            ("pids_limit", "#st-iso-pids"),
        ):
            self.query_one(selector).disabled = _ENV_LOCK_BY_FIELD[field] in locked_set

    def _set_select_silent(self, selector: str, value: str, allowed: tuple[str, ...]) -> None:
        widget = self.query_one(selector, Select)
        if value in allowed and widget.value != value:
            with widget.prevent(Select.Changed):
                widget.value = value

    def _maybe_poll_isolation(self) -> None:
        self._stop_isolation_poll()
        if self._isolation is None or not self._scope:
            return
        status = self._isolation.get("status")
        if not isinstance(status, Mapping) or status.get("reason") != "detecting":
            return
        if self._isolation_poll_tries >= ISOLATION_POLL_MAX:
            return
        self._isolation_poll_tries += 1
        expected_scope = self._scope
        self._isolation_poll_timer = self.set_timer(
            ISOLATION_POLL_SECONDS,
            lambda s=expected_scope: self._poll_isolation_once(s),
        )

    def _poll_isolation_once(self, expected_scope: str) -> None:
        if self._active_scope() != expected_scope:
            return
        bridge = getattr(self.app, "_bridge", None)
        closed_evt = getattr(bridge, "_closed", None)
        if bridge is None or (closed_evt is not None and closed_evt.is_set()):
            return
        self._isolation_polling = True
        self._send_scoped("isolation.get", "isolation.get", expected_scope)

    def _render_execution(self) -> None:
        par_label = str(self._parallelism) if self._parallelism is not None else "sin confirmar"
        self.query_one("#st-par-current", Static).update(
            terminal_literal(f"Limite maximo de conversaciones simultaneas (1..8): {par_label}")
        )
        for limit in range(1, 9):
            self.query_one(f"#st-par-{limit}", Button).set_class(self._parallelism == limit, "selected")
        effort = str(getattr(self.app, "_effort_level", "none") or "none")
        self.query_one("#st-exec-effort", Static).update(
            terminal_literal(
                f"Esfuerzo activo: {effort}\nPermisos por defecto: gestionados desde el compositor o dialogo de aprobacion."
            )
        )

    def _render_appearance(self) -> None:
        pref = str(getattr(self.app, "_theme_preference", "dark") or "dark")
        names = {"dark": "oscuro", "light": "claro", "system": "sistema (oscuro)"}
        self.query_one("#st-theme-state", Static).update(terminal_literal(f"Tema activo: {names.get(pref, pref)}"))

    def _render_release_candidate(self) -> None:
        card = self.query_one("#st-rel-candidate", Static)
        prep_btn = self.query_one("#st-rel-prepare-btn", Button)
        cand = self._release_candidate
        if cand is None:
            card.update("Sin comprobacion reciente.")
            prep_btn.disabled = True
            return
        repo_label = self._release_checked_repo or str(cand.get("repository") or "-")
        lines = [
            f"Disponible: {cand.get('version', '?')} ({cand.get('target', '?')}) · Repo: {repo_label}",
            f"Archivo: {cand.get('asset_name', '?')} · {cand.get('size', '?')} bytes",
            f"SHA-256: {cand.get('sha256', '?')}",
            f"Release: {cand.get('release_url', '')}",
        ]
        card.update(terminal_literal("\n".join(lines)))
        prep_btn.disabled = False

    def _render_license(self) -> None:
        card = self.query_one("#st-lic-info", Static)
        lic = self._license_snapshot
        if lic is None:
            card.update("Cargando estado de licencia...")
            return
        if not lic:
            card.update("Estado de licencia no disponible.")
            return
        parts = [
            f"Edicion: {lic.get('edition') or 'desconocida'}",
            f"Estado: {lic.get('status') or 'desconocido'}",
            f"Origen: {lic.get('source') or '-'}",
        ]
        if lic.get("expires_at"):
            parts.append(f"Vence: {lic['expires_at']}")
        if lic.get("degraded_to_free"):
            parts.append("Degradada a free")
        if lic.get("enforcement"):
            parts.append(f"Modo: {lic['enforcement']}")
        card.update(terminal_literal(" · ".join(parts)))

    # -- user actions ------------------------------------------------------

    def action_reload_pane(self) -> None:
        if isinstance(self.app.focused, Input):
            return
        self._ensure_loaded(force=True)

    @on(Button.Pressed, ".st-rail-btn")
    def _on_rail_button(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "st-open-models-btn":
            open_models(self.app)  # type: ignore[arg-type]
            return
        if btn_id == "st-open-diag-btn":
            self.app.action_diagnostics()  # type: ignore[attr-defined]
            return
        if btn_id.startswith("st-nav-"):
            self._select_pane(btn_id.removeprefix("st-nav-"))

    @on(Button.Pressed, "#st-models-open-btn")
    def _on_models_open(self) -> None:
        open_models(self.app)  # type: ignore[arg-type]

    @on(Button.Pressed, "#st-models-refresh-btn")
    def _on_models_refresh(self) -> None:
        if self._scope:
            self._send_scoped("model.list", "model.list", self._scope)

    @on(ListView.Highlighted, "#st-cred-list")
    def _on_cred_highlighted(self) -> None:
        self._update_credential_detail()

    @on(Button.Pressed, "#st-cred-refresh-btn")
    def _on_cred_refresh(self) -> None:
        if self._scope:
            self._send_scoped("credentials.list", "credentials.list", self._scope)

    @on(Button.Pressed, "#st-cred-set-btn")
    def _on_cred_set(self) -> None:
        if getattr(self.app, "demo_mode", False):
            self._set_status("Credenciales no disponibles en modo demo.", warn=True)
            return
        if not self._scope:
            return
        selected = self._selected_credential()
        suggestions = tuple(row.name for row in self._credentials)
        self.app.push_screen(
            CredentialSecretModal(
                initial_name=selected.name if selected else "",
                suggested_names=suggestions,
            ),
            self._on_cred_secret_submitted,
        )

    def _on_cred_secret_submitted(self, payload: tuple[str, str] | None) -> None:
        scope = self._active_scope()
        if payload is None or not scope or scope != self._scope:
            self._set_status("Configuracion de credencial cancelada.", warn=True)
            return
        name, secret = payload
        self._set_status(f"Guardando credencial {name}...")
        self._send_scoped("credentials.set", "credentials.set", scope, credential_name=name, secret=secret)
        del secret

    @on(Button.Pressed, "#st-cred-del-btn")
    def _on_cred_delete(self) -> None:
        row = self._selected_credential()
        if row is None or row.source != "store" or not self._scope:
            return
        self.app.push_screen(
            ConfirmActionModal(
                f"Eliminar credencial {row.name}",
                f"Se eliminara el secreto almacenado para {row.name}. Los perfiles que dependen de el quedaran bloqueados.",
            ),
            lambda confirmed, name=row.name: self._confirm_cred_delete(name, confirmed),
        )

    def _confirm_cred_delete(self, name: str, confirmed: bool | None) -> None:
        scope = self._active_scope()
        if confirmed is not True or not scope or scope != self._scope:
            self._set_status("Eliminacion cancelada.", warn=True)
            return
        self._send_scoped("credentials.delete", "credentials.delete", scope, credential_name=name)

    @on(Button.Pressed, "#st-cloud-refresh-btn")
    def _on_cloud_refresh(self) -> None:
        if self._scope:
            self._explicit_refresh_ops.add("cloud.policy.get")
            self._send_scoped("cloud.policy.get", "cloud.policy.get", self._scope)

    def _prepare_setting(self, request_type: str, title: str, consequence: str, **changes: Any) -> None:
        scope = self._active_scope()
        if not scope or scope != self._scope or request_type in self._pending_ops:
            return
        self._send_scoped(
            request_type, request_type, scope, prepare=True, review=(title, consequence, changes), **changes
        )

    def _receive_setting_review(self, request_type: str, request_id: str, event: dict[str, Any], view: object) -> bool:
        pending = self._pending_ops.get(request_type)
        if pending is None or pending.review is None or pending.request_id != request_id:
            return isinstance(view, Mapping) and "confirmation" in view
        self._clear_op(request_type)
        scope = self._scope
        if event.get("conversation_id") != scope or self._active_scope() != scope:
            return True
        challenge = view.get("confirmation") if isinstance(view, Mapping) else None
        approval_id = challenge.get("approval_id") if isinstance(challenge, Mapping) else None
        token = challenge.get("confirmation_token") if isinstance(challenge, Mapping) else None
        if not isinstance(token, str) or not token or not isinstance(approval_id, str) or not approval_id:
            self._set_status("El bridge no entrego la confirmacion del cambio.", error=True)
            return True
        title, consequence, changes = pending.review

        def confirm(typed: str | None) -> None:
            if typed is None:
                if request_type == "isolation.set":
                    self._render_isolation()
                self._set_status("Cambio de politica cancelado.", warn=True)
            elif self._scope == scope and self._active_scope() == scope:
                self._send_scoped(
                    request_type, request_type, scope, approval_id=approval_id, confirmation_token=typed, **changes
                )

        self.app.push_screen(TypedConfirmationModal(title, consequence, token), confirm)
        return True

    @on(Button.Pressed, "#st-cloud-enable-btn")
    def _on_cloud_enable(self) -> None:
        self._prepare_cloud(True)

    @on(Button.Pressed, "#st-cloud-revoke-btn")
    def _on_cloud_revoke(self) -> None:
        self._prepare_cloud(False)

    def _prepare_cloud(self, enabled: bool) -> None:
        policy = self._cloud_policy
        if not policy or not policy.get("available") or not policy.get("project_id"):
            return
        consequence = (
            "Permitira enviar prompts, contexto adjunto y metadatos a proveedores cloud."
            if enabled
            else "Los modelos cloud quedaran bloqueados para el proyecto."
        )
        self._prepare_setting(
            "cloud.policy.set",
            "Cambiar salida de datos a la nube",
            f"{consequence} Proyecto: {policy['project_id']}",
            project_id=policy["project_id"],
            enabled=enabled,
            consent_version=policy["current_consent_version"],
        )

    @on(Button.Pressed, "#st-iso-refresh-btn")
    def _on_iso_refresh(self) -> None:
        if self._scope:
            self._isolation_polling = False
            self._explicit_refresh_ops.add("isolation.get")
            self._send_scoped("isolation.get", "isolation.get", self._scope)

    @on(Button.Pressed, "#st-iso-apply-btn")
    def _on_iso_apply(self) -> None:
        scope = self._active_scope()
        if not scope or scope != self._scope:
            return
        raw_iso_prefs = self._isolation.get("preferences") if isinstance(self._isolation, Mapping) else None
        current_prefs: dict[str, Any] = dict(raw_iso_prefs) if isinstance(raw_iso_prefs, Mapping) else {}
        locked = {str(x) for x in (self._isolation or {}).get("env_locked") or []}
        changes: dict[str, Any] = {}
        for field, selector in (
            ("mode", "#st-iso-mode"),
            ("session", "#st-iso-session"),
            ("provider", "#st-iso-provider"),
        ):
            val = self.query_one(selector, Select).value
            if _ENV_LOCK_BY_FIELD[field] not in locked and isinstance(val, str) and val != current_prefs.get(field):
                changes[field] = val
        host_sel = self.query_one("#st-iso-host", Select).value
        host_bool = host_sel == "yes"
        if _ENV_LOCK_BY_FIELD["host_on_approval"] not in locked and host_bool != bool(
            current_prefs.get("host_on_approval")
        ):
            changes["host_on_approval"] = host_bool
        for field, selector in (
            ("image", "#st-iso-image"),
            ("memory", "#st-iso-memory"),
            ("cpus", "#st-iso-cpus"),
        ):
            if _ENV_LOCK_BY_FIELD[field] in locked:
                continue
            raw = self.query_one(selector, Input).value.strip()
            existing = str(current_prefs.get(field) or "")
            if not raw:
                if existing:
                    self._set_status(f"El campo {field} no puede quedar vacio.", error=True)
                    return
                continue
            if raw != existing:
                changes[field] = raw
        if _ENV_LOCK_BY_FIELD["pids_limit"] not in locked:
            raw_pids = self.query_one("#st-iso-pids", Input).value.strip()
            existing_pids = str(current_prefs.get("pids_limit") or "")
            if not raw_pids:
                if existing_pids:
                    self._set_status("pids_limit debe ser un numero entero (16..32768).", error=True)
                    return
            elif raw_pids != existing_pids:
                try:
                    changes["pids_limit"] = int(raw_pids)
                except ValueError:
                    self._set_status("pids_limit debe ser un numero entero (16..32768).", error=True)
                    return

        if not changes:
            self._set_status("No hay cambios de aislamiento pendientes.")
            return

        _, _, reason = _is_isolation_downgrade(current_prefs, changes)
        details = ", ".join(f"{name}={value}" for name, value in changes.items())
        self._prepare_setting(
            "isolation.set",
            "Cambiar aislamiento",
            f"{reason or 'Se actualizaran las preferencias.'} {details}",
            **changes,
        )

    @on(Button.Pressed, ".st-par-btn")
    def _on_parallelism_btn(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        try:
            limit = int(btn_id.removeprefix("st-par-"))
        except ValueError:
            return
        scope = self._active_scope() or "global"
        self._set_status(f"Aplicando paralelismo {limit}...")
        self._send_scoped("parallelism.set", "parallelism.set", scope, parallelism=limit)

    @on(Button.Pressed, "#st-exec-effort-btn")
    def _on_exec_effort_btn(self) -> None:
        self.app.action_effort()  # type: ignore[attr-defined]

    @on(Button.Pressed, "#st-theme-dark")
    def _on_theme_dark(self) -> None:
        self._apply_theme("dark")

    @on(Button.Pressed, "#st-theme-light")
    def _on_theme_light(self) -> None:
        self._apply_theme("light")

    @on(Button.Pressed, "#st-theme-system")
    def _on_theme_system(self) -> None:
        self._apply_theme("system")

    def _apply_theme(self, mode: str) -> None:
        applied = self.app.apply_terminal_theme(mode)  # type: ignore[attr-defined]
        self._render_appearance()
        self._set_status(f"Tema aplicado: {applied}.", ok=True)

    @on(Button.Pressed, "#st-rel-check-btn")
    def _on_release_check(self) -> None:
        scope = self._active_scope()
        if not scope or scope != self._scope:
            return
        repo = self.query_one("#st-rel-repo", Input).value.strip()
        if not _REPO_PATTERN.fullmatch(repo):
            self._set_status("Repositorio GitHub invalido; usa formato owner/repo.", error=True)
            return
        target_val = self.query_one("#st-rel-target", Select).value
        target = str(target_val) if isinstance(target_val, str) else _default_release_target()
        fmt_val = self.query_one("#st-rel-format", Select).value
        fmt = "deb" if fmt_val == "deb" else ""
        if fmt and not target.startswith("linux-"):
            self._set_status("El formato deb solo aplica a destinos linux-*.", error=True)
            return
        self.app.push_screen(
            ConfirmActionModal(
                "Consultar canal de actualizaciones",
                f"Se consultara GitHub Releases en {repo} para {target}. No se envian archivos ni se ejecuta instalador.",
            ),
            lambda ok, r=repo, t=target, f=fmt: (
                self._commit_release_check(r, t, f)
                if ok is True
                else self._set_status("Comprobacion de canal cancelada.", warn=True)
            ),
        )

    def _commit_release_check(self, repo: str, target: str, package_format: str) -> None:
        scope = self._active_scope()
        if not scope or scope != self._scope:
            return
        self._release_candidate = None
        self._release_plan = None
        self._release_checked_repo = repo
        self._render_release_candidate()
        self._set_status(f"Consultando canal {repo}...")
        fields: dict[str, Any] = {
            "operation": "check",
            "repository": repo,
            "target": target,
            "current_version": NEXO_VERSION,
        }
        if package_format == "deb":
            fields["package_format"] = "deb"
        self._send_scoped("release.channel", "release.channel", scope, timeout=RELEASE_CHECK_TIMEOUT, **fields)

    @on(Button.Pressed, "#st-rel-prepare-btn")
    def _on_release_prepare(self) -> None:
        scope = self._active_scope()
        if not scope or scope != self._scope or self._release_candidate is None:
            return
        outdir = self.query_one("#st-rel-outdir", Input).value.strip()
        if not outdir:
            self._set_status("Indica una carpeta absoluta de destino antes de descargar.", error=True)
            return
        self._set_status("Validando destino y preparando descarga...")
        self._send_scoped(
            "release.channel",
            "release.channel",
            scope,
            operation="prepare_download",
            output_dir=outdir,
        )

    def _handle_release_result(self, event: Mapping[str, Any]) -> None:
        result = event.get("result")
        if not isinstance(result, Mapping):
            self._set_status("Respuesta invalida del canal de version.", error=True)
            return
        op = str(result.get("operation", "") or "")
        status = str(result.get("status", "") or "")
        reason = str(result.get("reason") or "")
        if op == "check":
            if status == "available" and isinstance(result.get("candidate"), Mapping):
                self._release_candidate = dict(result["candidate"])
                self._render_release_candidate()
                self._set_status(f"Nueva version disponible: {self._release_candidate.get('version', '?')}.", ok=True)
            elif status == "current":
                self._release_candidate = None
                self._render_release_candidate()
                self._set_status("Tu version ya esta al dia en ese canal.", ok=True)
            else:
                self._set_status(f"Error al consultar canal: {reason or status}.", error=True)
            return

        if op == "prepare_download":
            if status != "approval_required":
                self._set_status(f"No se pudo preparar descarga: {reason or status}.", error=True)
                return
            token = str(result.get("confirmation_token") or "")
            approval_id = str(result.get("approval_id") or "")
            destination = str(result.get("destination") or "")
            raw_cand = result.get("candidate")
            cand: Mapping[str, Any] = raw_cand if isinstance(raw_cand, Mapping) else {}
            if not token or not approval_id:
                self._set_status("Confirmacion de descarga invalida.", error=True)
                return
            self._release_plan = {"approval_id": approval_id, "token": token}
            consequence = (
                f"Archivo: {cand.get('asset_name', '?')} ({cand.get('size', '?')} bytes)\n"
                f"Destino: {destination}\nSHA-256: {cand.get('sha256', '?')}\n"
                "Solo descarga verificada; no se ejecuta el instalador."
            )
            self.app.push_screen(
                TypedConfirmationModal("Confirmar descarga de release", consequence, token),
                self._on_release_download_confirmed,
            )
            return

        if op == "download":
            if status == "downloaded" and isinstance(result.get("download"), Mapping):
                dl = result["download"]
                self.query_one("#st-rel-candidate", Static).update(
                    terminal_literal(f"Descarga verificada en: {dl.get('path', '')}\nSHA-256: {dl.get('sha256', '')}")
                )
                self._release_candidate = None
                self.query_one("#st-rel-prepare-btn", Button).disabled = True
                self._set_status("Instalador descargado y verificado por SHA-256.", ok=True)
            elif status == "cancelled":
                self._set_status("Descarga cancelada; aprobacion liberada.", warn=True)
            else:
                self._set_status(f"Fallo en descarga: {reason or status}.", error=True)

    def _on_release_download_confirmed(self, typed: str | None) -> None:
        plan = self._release_plan
        self._release_plan = None
        scope = self._active_scope()
        if not plan or not scope or scope != self._scope:
            self._set_status("Descarga cancelada.", warn=True)
            return
        if typed is None:
            self._send_scoped(
                "release.channel",
                "release.channel",
                scope,
                operation="download",
                approval_id=plan["approval_id"],
                confirmation_token=plan["token"],
                approved=False,
            )
            return
        self._set_status("Descargando paquete del release...")
        self._send_scoped(
            "release.channel",
            "release.channel",
            scope,
            timeout=RELEASE_DOWNLOAD_TIMEOUT,
            operation="download",
            approval_id=plan["approval_id"],
            confirmation_token=typed,
            approved=True,
        )

    @on(Button.Pressed, "#st-lic-diag-btn")
    def _on_lic_diag(self) -> None:
        self.app.action_diagnostics()  # type: ignore[attr-defined]

    @on(Button.Pressed, "#st-lic-refresh-btn")
    def _on_lic_refresh(self) -> None:
        if self._scope:
            self._send_scoped("diagnostics.get", "diagnostics.get", self._scope)


def _register_palette_command() -> None:
    from nexo.terminal.palette import registrar_comando

    registrar_comando(
        "abrir-ajustes", "Ajustes", "Abrir pantalla Ajustes (9)", lambda app: app.shell.select("settings")
    )


_register_palette_command()
