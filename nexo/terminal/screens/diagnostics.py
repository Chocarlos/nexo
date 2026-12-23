"""Diagnostico (seccion S12): entorno, informe doctor/producto y mantenimiento gobernado.

Cliente in-process de ``diagnostics.get``, ``diagnostics.run`` y
``diagnostics.action``. No es una seccion del riel: se abre con F5 desde
Actividad, desde la paleta (Ctrl+K) o desde Ajustes, y ``Volver a Ajustes``
regresa al riel. ``diagnostics.run`` emite varios ``diagnostics.progress`` y un
``diagnostics.report`` con el MISMO id de request: el mecanismo correlacionado
del shell retira el pendiente en el primer evento, asi que el envio va directo
por ``bridge.send`` y los eventos llegan reenviados por la seccion Actividad
(que suscribe ``diagnostics.*``). Cada espera tiene su propio watchdog.

Las acciones de mantenimiento son gobernadas: la primera respuesta
``approval_required`` entrega un token literal que el humano debe teclear
EXACTAMENTE en el modal; solo entonces se envia la segunda peticion con
``approval_id`` y token. Ninguna accion cambia nada sin esa confirmacion y el
modal dice que se pierde o que version queda. Ver tui-preview-spec seccion 7.5.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, Input, ListItem, ListView, Static

from nexo.terminal.screens.modals import ApprovalStrictModal
from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from textual.timer import Timer

    from nexo.terminal.app import TerminalFaceApp

#: Espera por el snapshot de entorno (Desktop usa 30) y por cada accion.
SNAPSHOT_TIMEOUT = 30.0
ACTION_TIMEOUT = 90.0
#: Sin novedades de un run en este tiempo (o en total) se declara perdido.
RUN_IDLE_TIMEOUT = 60.0
RUN_TOTAL_TIMEOUT = 300.0

_T = _FACE_THEME


def _mapping(value: object) -> dict[str, Any]:
    """Vista dict del payload (el contrato lo garantiza; el UI no asume)."""
    return value if isinstance(value, dict) else {}


def _sequence(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


_STYLE_OK = Style(color=_T.ok, bold=True)
_STYLE_WARN = Style(color=_T.warn, bold=True)
_STYLE_BAD = Style(color=_T.bad, bold=True)
_STYLE_DIM = Style(color=_T.dim)
_STYLE_ACCENT = Style(color=_T.accent)

# Que cambia cada accion gobernada: el modal lo muestra ANTES de pedir el token.
_CONSEQUENCES = {
    "license.import": (
        "Se instalara el documento de licencia pegado y sustituira la actual. "
        "La edicion y los derechos de esta instalacion pueden cambiar."
    ),
    "license.clear": (
        "Se borrara la licencia instalada. La instalacion vuelve a la edicion "
        "free y las funciones de pago dejan de estar disponibles."
    ),
    "update.apply": (
        "Se aplicara el paquete seleccionado sobre la instalacion actual. El "
        "runtime quedara en la version del paquete y no se puede deshacer desde aqui."
    ),
    "update.rollback": (
        "Se restaurara la version anterior de Nexo indicada. Los cambios del "
        "runtime posteriores a esa version se pierden."
    ),
}
_OPERATION_LABELS = {
    "license.import": "Importar licencia",
    "license.clear": "Borrar licencia",
    "update.check": "Verificar paquete",
    "update.apply": "Aplicar paquete",
    "update.rollback": "Revertir version",
}
_CHECK_STATUS = {
    "ok": ("✓ ", _STYLE_OK),
    "warn": ("▲ ", _STYLE_WARN),
    "fail": ("✗ ", _STYLE_BAD),
    "error": ("✗ ", _STYLE_BAD),
    "skip": ("· ", _STYLE_DIM),
    "skipped": ("· ", _STYLE_DIM),
}

_SECTION_CSS = f"""
#dg-box {{
    width: 100%; height: 100%; background: {_T.main}; border: round {_T.line2};
}}
#dg-titlebar {{ height: 1; padding: 0 1; color: {_T.text}; text-style: bold; background: {_T.panel2}; }}
#dg-columns {{ height: 1fr; }}
#dg-rail {{ width: 26; min-width: 18; border-right: solid {_T.line}; }}
#dg-rail ListView {{
    background: {_T.main}; border: none; padding: 0; height: 1fr; scrollbar-size-vertical: 1;
}}
#dg-rail-list ListItem {{ background: transparent; height: auto; }}
.dg-rail-row {{ background: {_T.main}; color: {_T.text}; width: 1fr; padding: 0 1; }}
#dg-rail-list ListItem.-hovered .dg-rail-row {{ background: {_T.panel2}; }}
#dg-rail-list ListItem.-highlight .dg-rail-row {{ background: {_T.panel3}; color: {_T.text}; }}
#dg-rail-list ListView:focus ListItem.-highlight .dg-rail-row {{
    background: {_T.accw}; color: {_T.accent}; text-style: bold;
}}
#dg-panel {{ width: 1fr; }}
#dg-status {{ height: auto; min-height: 1; padding: 0 1; color: {_T.muted}; }}
#dg-status.dg-error {{ color: {_T.bad}; }}
#dg-status.dg-ok {{ color: {_T.ok}; }}
#dg-status.dg-warn {{ color: {_T.warn}; }}
#dg-body {{ padding: 0 1; }}
.dg-block-title {{ height: auto; padding: 1 0 0 0; color: {_T.text}; text-style: bold; }}
.dg-rows {{ height: auto; color: {_T.text}; }}
.dg-hint {{ height: auto; color: {_T.dim}; }}
#dg-run-actions {{ height: 3; padding: 1 0; }}
#dg-run-actions Button {{ margin: 0 1 0 0; }}
#dg-checks {{ border: none; background: {_T.main}; padding: 0; height: 1fr; scrollbar-size-vertical: 1; }}
#dg-checks ListItem {{ background: transparent; height: auto; }}
.dg-check-row {{ background: {_T.main}; color: {_T.text}; width: 1fr; padding: 0 1; }}
#dg-checks ListItem.-hovered .dg-check-row {{ background: {_T.panel2}; }}
#dg-checks ListItem.-highlight .dg-check-row {{ background: {_T.panel3}; }}
#dg-checks:focus ListItem.-highlight .dg-check-row {{ background: {_T.accw}; color: {_T.accent}; }}
#dg-report-meta {{ height: auto; padding: 0 1; color: {_T.muted}; }}
#dg-packages, #dg-rollbacks {{
    border: none; background: {_T.main}; padding: 0; height: auto; max-height: 6;
    scrollbar-size-vertical: 1;
}}#dg-packages ListItem, #dg-rollbacks ListItem {{ background: transparent; height: auto; }}
.dg-pkg-row {{ background: {_T.main}; color: {_T.text}; width: 1fr; padding: 0 1; }}
#dg-packages ListItem.-highlight .dg-pkg-row, #dg-rollbacks ListItem.-highlight .dg-pkg-row {{
    background: {_T.accw}; color: {_T.accent};
}}
.dg-actions-row {{ height: 3; padding: 0; }}
.dg-actions-row Button {{ margin: 0 1 0 0; }}
#dg-footer {{ height: 1; padding: 0 1; color: {_T.dim}; background: {_T.panel2}; }}
/* La anchura responsiva se gobierna con clases propias desde on_resize: el
   DEFAULT_CSS de una pantalla no alcanza a ancestros. */
#dg-box.dg-narrow #dg-rail {{ width: 1fr; border-right: none; border-bottom: solid {_T.line}; height: auto; max-height: 5; }}
#dg-box.dg-narrow #dg-rail ListView {{ height: auto; max-height: 4; }}
"""

_MODAL_CSS = f"""
#dg-confirm-box {{
    width: 72; max-width: 92%; height: auto; border: round {_T.bad};
    background: {_T.panel}; color: {_T.text}; padding: 1 2;
}}
#dg-confirm-title {{ color: {_T.bad}; text-style: bold; padding: 0 0 1 0; }}
#dg-confirm-consequence {{ color: {_T.text}; }}
#dg-confirm-token {{ color: {_T.warn}; text-style: bold; padding: 1 0; }}
#dg-confirm-error {{ color: {_T.bad}; }}
#dg-confirm-hint {{ color: {_T.dim}; }}
#dg-import-box {{
    width: 72; max-width: 92%; height: auto; border: round {_T.warn};
    background: {_T.panel}; color: {_T.text}; padding: 1 2;
}}
#dg-import-title {{ color: {_T.warn}; text-style: bold; padding: 0 0 1 0; }}
#dg-import-hint {{ color: {_T.dim}; }}
"""

# Pantallas abiertas: la seccion Actividad reenvia aqui los eventos diagnostics.*
# (y los error correlacionados a un run activo). Registro en el hilo UI.
_OPEN_SCREENS: set[DiagnosticsScreen] = set()


def notify(app: Any, event: dict[str, Any]) -> None:
    """Entrega un evento del bridge a las pantallas Diagnostico abiertas."""
    for screen in tuple(_OPEN_SCREENS):
        if screen.app is app:
            screen.receive_event(event)


def open_diagnostics(app: Any) -> None:
    """Abre Diagnostico desde la paleta, F5 o Ajustes (nunca sobre otro modal)."""
    if len(app.screen_stack) > 1:
        return
    app.push_screen(DiagnosticsScreen())


class _RailItem(ListItem):
    def __init__(self, label: str) -> None:
        super().__init__(Static(label, classes="dg-rail-row", markup=False))


def _rail_list() -> ListView:
    return ListView(*(_RailItem(label) for label in DiagnosticsScreen._RAIL), id="dg-rail-list")


class DiagnosticsConfirmModal(ApprovalStrictModal):
    """Confirmacion estricta de mantenimiento: el token se teclea, nunca se rellena.

    Devuelve el token tecleado solo si coincide EXACTAMENTE con el que el runtime
    entrego; cualquier otra salida es cadena vacia y no se envia nada (el grant de
    un solo uso permanece intacto).
    """

    BINDINGS = [("escape", "cancel", "Cancelar")]

    DEFAULT_CSS = _MODAL_CSS

    def __init__(self, *, operation: str, consequence: str, token: str, expires_at: str | None) -> None:
        super().__init__(operation, token)
        self._operation = operation
        self._consequence = consequence
        self._token = token
        self._expires_at = expires_at

    def compose(self) -> ComposeResult:
        label = _OPERATION_LABELS.get(self._operation, self._operation)
        with Vertical(id="dg-confirm-box"):
            yield Static(f"Confirmar: {label}", id="dg-confirm-title", markup=False)
            yield Static(terminal_literal(self._consequence), id="dg-confirm-consequence", markup=False)
            if self._expires_at:
                yield Static(
                    terminal_literal(f"La aprobacion vence: {self._expires_at}"), id="dg-confirm-expiry", markup=False
                )
            yield Static(
                terminal_literal(f"Teclea exactamente para confirmar:  {self._token}"),
                id="dg-confirm-token",
                markup=False,
            )
            yield Input(placeholder="Escribe el token...", id="dg-confirm-input")
            yield Static("", id="dg-confirm-error", markup=False)
            yield Static("Enter confirma · Escape cancela sin enviar nada", id="dg-confirm-hint", markup=False)

    def on_mount(self, event: events.Mount | None = None) -> None:
        if event is not None:
            event.stop()  # El padre usa #strict-input; esta variante conserva su propio layout.
            event.prevent_default()
        # Los hijos pueden montarse despues del on_mount del modal: diferir un ciclo.
        self.app.call_after_refresh(self._focus_input)

    def _focus_input(self) -> None:
        try:
            self.query_one("#dg-confirm-input", Input).focus()
        except Exception:  # noqa: BLE001 - el modal puede estar desmontandose
            return

    @on(Input.Submitted, "#dg-confirm-input")
    def _confirm(self, event: Input.Submitted) -> None:
        if event.value == self._token:
            self.dismiss(event.value)
            return
        self.query_one("#dg-confirm-error", Static).update("El token no coincide. No se envio nada.")

    def action_cancel(self) -> None:
        self.dismiss("")


class LicenseImportModal(ModalScreen[str]):
    """Pide el documento de licencia pegado; solo devuelve texto no vacio."""

    BINDINGS = [("escape", "cancel", "Cancelar")]

    DEFAULT_CSS = _MODAL_CSS

    def compose(self) -> ComposeResult:
        with Vertical(id="dg-import-box"):
            yield Static("Importar licencia", id="dg-import-title", markup=False)
            yield Static(
                "Pega el documento de licencia completo en una linea y pulsa Enter. "
                "El documento es secreto: no se muestra en el chat ni en los logs.",
                id="dg-import-hint",
                markup=False,
            )
            yield Input(placeholder="Pega aqui el documento de licencia...", id="dg-import-input", password=True)
            yield Static(
                "Enter continua hacia la confirmacion estricta · Escape cancela", id="dg-import-hint2", markup=False
            )

    def on_mount(self) -> None:
        self.app.call_after_refresh(self._focus_input)

    def _focus_input(self) -> None:
        try:
            self.query_one("#dg-import-input", Input).focus()
        except Exception:  # noqa: BLE001 - el modal puede estar desmontandose
            return

    @on(Input.Submitted, "#dg-import-input")
    def _submit(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self.dismiss(event.value)
            return
        self.query_one("#dg-import-hint2", Static).update("El documento esta vacio. Pega la licencia o pulsa Escape.")

    def action_cancel(self) -> None:
        self.dismiss("")


class DiagnosticsScreen(ModalScreen[None]):
    """Entorno, informe en vivo y mantenimiento gobernado del diagnostico."""

    BINDINGS = [
        Binding("escape", "close", "Cerrar"),
        Binding("d", "run_doctor", "Ejecutar doctor"),
        Binding("p", "run_product", "Chequeo de producto"),
        Binding("c", "cancel_wait", "Dejar de esperar"),
        Binding("r", "reload", "Refrescar entorno"),
    ]

    DEFAULT_CSS = _SECTION_CSS

    _RAIL = ("Entorno", "Informe", "Mantenimiento", "Volver a Ajustes")

    def __init__(self) -> None:
        super().__init__()
        self._closing = False
        self._env: dict[str, Any] | None = None
        self._env_waiting = False
        self._env_timer: Timer | None = None
        self._run_id: str | None = None
        self._run_kind: str | None = None
        self._run_timer: Timer | None = None
        self._run_total_timer: Timer | None = None
        self._run_abandoned = False
        self._checks: list[dict[str, Any]] = []
        self._report: dict[str, Any] | None = None
        self._acting = False
        self._action_timer: Timer | None = None
        self._pending_grant: dict[str, Any] | None = None
        self._pending_operation: str | None = None
        self._pending_fields: dict[str, str] = {}
        self._packages_cache: list[dict[str, Any]] = []
        self._rollback_versions: list[str] = []
        self._scope = ""
        self._apply_available = False
        self._env_request: str | None = None
        self._action_request: str | None = None

    # -- composicion -----------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="dg-box"):
            yield Static("Diagnostico", id="dg-titlebar", markup=False)
            with Horizontal(id="dg-columns"):
                with Vertical(id="dg-rail"):
                    yield _rail_list()
                with Vertical(id="dg-panel"):
                    yield Static("", id="dg-status", markup=False)
                    with VerticalScroll(id="dg-body"):
                        with Vertical(id="dg-env"):
                            yield Static("Entorno", classes="dg-block-title", markup=False)
                            yield Static("", id="dg-env-rows", markup=False)
                            yield Static(
                                "El informe de chequeos se ejecuta bajo demanda: nada cambia sin tu confirmacion.",
                                classes="dg-hint",
                                markup=False,
                            )
                            with Horizontal(id="dg-run-actions"):
                                yield Button("d  Ejecutar doctor", id="dg-doctor-btn")
                                yield Button("p  Ejecutar chequeo de producto", id="dg-product-btn")
                        with Vertical(id="dg-report"):
                            yield Static("Informe", classes="dg-block-title", markup=False)
                            yield Static(
                                "Sin informe todavia. d ejecuta el doctor; p el chequeo de producto.",
                                id="dg-report-state",
                                markup=False,
                            )
                            yield Static(
                                "  CHEQUEO                 ESTADO      DETALLE", classes="dg-hint", markup=False
                            )
                            yield ListView(id="dg-checks")
                            yield Static("", id="dg-report-meta", markup=False)
                        with Vertical(id="dg-maint"):
                            yield Static("Mantenimiento", classes="dg-block-title", markup=False)
                            yield Static("Licencia", classes="dg-block-title", markup=False)
                            yield Static("", id="dg-license-line", markup=False)
                            with Horizontal(classes="dg-actions-row"):
                                yield Button("Importar licencia...", id="dg-import-btn")
                                yield Button("Borrar licencia", id="dg-clear-btn", variant="error")
                            yield Static("Actualizaciones del runtime", classes="dg-block-title", markup=False)
                            with Horizontal(classes="dg-actions-row"):
                                yield Button("Buscar paquetes disponibles", id="dg-list-btn")
                            yield Static("", id="dg-packages-state", markup=False)
                            yield ListView(id="dg-packages")
                            yield Static("", id="dg-package-note", markup=False)
                            with Horizontal(classes="dg-actions-row"):
                                yield Button("Verificar paquete", id="dg-check-btn")
                                yield Button("Aplicar paquete", id="dg-apply-btn", variant="error")
                            yield Static("Versiones anteriores", classes="dg-block-title", markup=False)
                            yield ListView(id="dg-rollbacks")
                            with Horizontal(classes="dg-actions-row"):
                                yield Button("Revertir a la seleccionada", id="dg-rollback-btn", variant="error")
                            yield Static("", id="dg-action-result", markup=False)
            yield Static(
                "↑↓ Moverse · Enter Abrir · d Doctor · p Producto · c Dejar de esperar · Esc Cerrar · Ctrl+K Comandos",
                id="dg-footer",
                markup=False,
            )

    def on_mount(self) -> None:
        _OPEN_SCREENS.add(self)
        # Los hijos pueden montarse despues del on_mount de la pantalla (visto
        # con el bridge real): la inicializacion se difiere un ciclo.
        self.app.call_after_refresh(self._start)

    def _start(self) -> None:
        if self._closing:
            return
        self._scope = str(self._app._bridge.active_conversation_id)
        try:
            self._select_rail(0)
        except Exception:  # noqa: BLE001 - la pantalla puede estar desmontandose
            return
        self._load_env()

    def on_unmount(self) -> None:
        self._closing = True
        _OPEN_SCREENS.discard(self)
        self._stop_run_timers()
        self._run_id = None
        self._pending_fields.clear()
        self._pending_grant = None
        self._retire_requests()
        if self._env_timer is not None:
            self._env_timer.stop()
        if self._action_timer is not None:
            self._action_timer.stop()

    def on_resize(self, event: Any) -> None:
        box = self.query_one("#dg-box")
        box.set_class(event.size.width < 84, "dg-narrow")

    @property
    def _app(self) -> TerminalFaceApp:
        return self.app  # type: ignore[return-value]

    # -- rail y paneles --------------------------------------------------------

    def _select_rail(self, index: int) -> None:
        for pane, active in (
            ("#dg-env", index == 0),
            ("#dg-report", index == 1),
            ("#dg-maint", index == 2),
        ):
            self.query_one(pane).display = active

    @on(ListView.Highlighted, "#dg-rail-list")
    def _rail_highlighted(self, event: ListView.Highlighted) -> None:
        control = event.control
        if control is not None and control.index is not None:
            self._select_rail(control.index)

    @on(ListView.Selected, "#dg-rail-list")
    def _rail_selected(self, event: ListView.Selected) -> None:
        control = event.control
        if control is not None and control.index == 3:
            self.action_back_to_settings()

    def action_back_to_settings(self) -> None:
        self.dismiss(None)
        app = self._app
        app.call_after_refresh(lambda: app.shell.select("settings"))

    def action_close(self) -> None:
        self.dismiss(None)

    # -- entorno (diagnostics.get) --------------------------------------------

    def _load_env(self) -> None:
        if not self._scope_current():
            return
        bridge = self._app._bridge
        if bridge is None:
            self._set_status("Sin bridge conectado", error=True)
            return
        if self._env_waiting:
            return
        self._env_waiting = True
        self._set_status("Consultando entorno...")
        scope = str(bridge.active_conversation_id)
        try:
            self._env_request = self._app.shell.requests.submit(
                lambda: bridge.send("diagnostics.get", conversation_id=scope),
                self._on_env,
                responses=("diagnostics.snapshot",),
                timeout=SNAPSHOT_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._env_waiting = False
            self._set_status(f"No se pudo consultar el entorno: {exc}", error=True)
            return
        if self._env_timer is not None:
            self._env_timer.stop()
        # Watchdog: si un cambio de conversacion barre el pendiente, ni el
        # callback ni la expiracion del shell disparan; este timer si.
        self._env_timer = self._app.set_timer(SNAPSHOT_TIMEOUT + 5, self._env_lost)

    def _env_lost(self) -> None:
        self._env_timer = None
        if not self._env_waiting:
            return
        self._env_waiting = False
        self._set_status("El entorno no llego; vuelve a abrir Diagnostico o pulsa r.", error=True)

    def _on_env(self, event: dict[str, Any]) -> None:
        if not self._scope_current():
            return
        self._env_waiting = False
        if self._env_timer is not None:
            self._env_timer.stop()
            self._env_timer = None
        if event.get("type") == "error":
            self._set_status(f"No se pudo consultar el entorno: {event.get('message', '')}", error=True)
            return
        data = event.get("diagnostics")
        if not isinstance(data, dict):
            self._set_status("El runtime no devolvio un entorno utilizable.", error=True)
            return
        self._env = data
        self._render_env()
        self._set_status("")

    def _render_env(self) -> None:
        env = self._env
        if env is None:
            return
        try:
            rows_widget = self.query_one("#dg-env-rows", Static)
            license_widget = self.query_one("#dg-license-line", Static)
        except NoMatches:
            # La primera respuesta del bridge puede llegar antes de que los
            # hijos de la pantalla terminen de montarse: reintentar un ciclo.
            if not self._closing:
                self.app.call_after_refresh(self._render_env)
            return
        isolation = _mapping(env.get("isolation"))
        api = _mapping(env.get("api"))
        license_ = _mapping(env.get("license"))
        updates = _mapping(env.get("updates"))
        isolation_text = "no disponible"
        if isolation:
            parts = [str(isolation.get("kind") or "sin clase"), f"proveedor {isolation.get('provider') or 'ninguno'}"]
            if isolation.get("real"):
                parts.append("aislamiento real")
            elif isolation.get("reason"):
                parts.append(str(isolation["reason"]))
            if isolation.get("risk_profile"):
                parts.append(f"riesgo {isolation['risk_profile']}")
            isolation_text = " · ".join(parts)
        license_parts = [
            str(license_.get("edition") or "sin edicion"),
            str(license_.get("status") or "estado desconocido"),
        ]
        if license_.get("source"):
            license_parts.append(f"fuente {license_['source']}")
        if license_.get("expires_at"):
            license_parts.append(f"vence {license_['expires_at']}")
        if license_.get("degraded_to_free"):
            license_parts.append("degradada a free")
        api_text = (
            f"{api.get('host')}:{api.get('port')} · {'escucha' if api.get('listening') else 'no escucha'}"
            if api
            else "sin datos"
        )
        rows = [
            ("Runtime", f"Nexo {env.get('nexo_version') or '?'}"),
            ("Protocolo", str(env.get("protocol_version") or "?")),
            ("Aislamiento", isolation_text),
            ("API local", api_text),
            ("Licencia", " · ".join(license_parts)),
            ("Actualizacion", f"instalada {updates.get('current_version') or env.get('nexo_version') or '?'}"),
            ("Proyecto", str(env.get("project_root") or "?")),
            ("Datos", str(env.get("data_dir") or "?")),
        ]
        width = max(len(label) for label, _ in rows) + 2
        text = Text()
        for index, (label, value) in enumerate(rows):
            text.append(f"{label.ljust(width)}", _STYLE_DIM)
            text.append(terminal_literal(value))
            if index < len(rows) - 1:
                text.append("\n")
        rows_widget.update(text)
        license_widget.update(terminal_literal(" · ".join(license_parts) or "Sin datos de licencia"))

    # -- runs (diagnostics.run) -------------------------------------------------

    def _run_check(self, kind: str) -> None:
        if not self._scope_current():
            return
        if self._run_id is not None:
            self._set_status("Ya hay un chequeo en curso; c deja de esperarlo.", warn=True)
            return
        bridge = self._app._bridge
        if bridge is None:
            self._set_status("Sin bridge conectado", error=True)
            return
        self._checks = []
        self._report = None
        self.query_one("#dg-report-meta", Static).update("")
        self._run_abandoned = False
        self._run_kind = kind
        self._fill_checks([])
        self._select_rail(1)
        rail = self.query_one("#dg-rail-list", ListView)
        rail.index = 1
        label = "doctor" if kind == "doctor" else "chequeo de producto"
        self._set_status(f"Ejecutando {label}...")
        self._report_state(f"Ejecutando {label}... · 0 comprobaciones · c deja de esperar")
        scope = str(bridge.active_conversation_id)
        try:
            # Envio directo: el run emite varios progress con el MISMO id y el
            # mecanismo correlacionado retira el pendiente en el primero.
            self._run_id = bridge.send("diagnostics.run", conversation_id=scope, check=kind)
        except (RuntimeError, AttributeError) as exc:
            self._run_id = None
            self._set_status(f"No se pudo ejecutar el chequeo: {exc}", error=True)
            return
        self._arm_run_timers()

    def _arm_run_timers(self) -> None:
        self._stop_run_timers()
        self._run_timer = self._app.set_timer(RUN_IDLE_TIMEOUT, self._run_lost)
        self._run_total_timer = self._app.set_timer(RUN_TOTAL_TIMEOUT, self._run_lost)

    def _stop_run_timers(self) -> None:
        for timer in (self._run_timer, self._run_total_timer):
            if timer is not None:
                timer.stop()
        self._run_timer = None
        self._run_total_timer = None

    def _run_lost(self) -> None:
        if self._run_id is None or self._run_abandoned:
            return
        kind = self._run_kind
        self._finish_run()
        label = "doctor" if kind == "doctor" else "chequeo de producto"
        self._set_status(f"El {label} no termino de informar; no hay informe.", error=True)
        self._report_state(f"El {label} se quedo a medias ({len(self._checks)} comprobaciones). No hay informe final.")

    def _finish_run(self) -> None:
        self._stop_run_timers()
        self._run_id = None
        self._run_kind = None

    def action_run_doctor(self) -> None:
        self._run_check("doctor")

    def action_run_product(self) -> None:
        self._run_check("product")

    def action_cancel_wait(self) -> None:
        """Deja de esperar el informe; el chequeo puede seguir en el runtime."""
        if self._run_id is None:
            return
        self._run_abandoned = True
        self._finish_run()
        self._set_status(
            "Se dejo de esperar el informe. El chequeo puede seguir en el runtime; su resultado ya no se mostrara.",
            warn=True,
        )
        self._report_state(f"Cancelada la espera con {len(self._checks)} comprobaciones. Sin informe final.")

    def receive_event(self, event: dict[str, Any]) -> None:
        """Consumir progress/report (y errores) del run en curso, reenviados por Actividad."""
        if not self._scope_current() or event.get("conversation_id", self._scope) != self._scope:
            return
        if self._run_id is None or str(event.get("id", "")) != self._run_id or self._run_abandoned:
            return
        etype = str(event.get("type", ""))
        if etype == "diagnostics.progress":
            check = _mapping(event.get("check"))
            if len(self._checks) < 80:
                self._checks.append(check)
            self._fill_checks(self._checks)
            self._report_state(
                f"Ejecutando {self._run_kind}... · {len(self._checks)} comprobaciones · c deja de esperar"
            )
            # Cada novedad reanima el watchdog de inactividad.
            if self._run_timer is not None:
                self._run_timer.stop()
            self._run_timer = self._app.set_timer(RUN_IDLE_TIMEOUT, self._run_lost)
            return
        if etype == "diagnostics.report":
            self._report = _mapping(event.get("report"))
            self._checks = [row for row in _sequence(self._report.get("checks"))[:80] if isinstance(row, dict)]
            self._fill_checks(self._checks)
            self._finish_run()
            self._render_report()
            return
        if etype == "error":
            self._finish_run()
            message = str(event.get("message", ""))
            self._set_status(f"El chequeo fallo: {message}", error=True)
            self._report_state(f"Fallo la ejecucion ({message}). Las comprobaciones previas se conservan.")

    def _report_state(self, text: str) -> None:
        self.query_one("#dg-report-state", Static).update(terminal_literal(text))

    def _fill_checks(self, checks: list[dict[str, Any]]) -> None:
        view = self.query_one("#dg-checks", ListView)
        view.clear()
        for check in checks:
            view.append(ListItem(Static(self._check_text(check), classes="dg-check-row", markup=False)))
        if checks:
            view.index = len(checks) - 1

    def _check_text(self, check: dict[str, Any]) -> Text:
        status = terminal_literal(str(check.get("status", ""))).lower()
        icon, style = _CHECK_STATUS.get(status, ("· ", _STYLE_DIM))
        name = terminal_literal(str(check.get("name", "")))[:24].ljust(24)
        message = terminal_literal(str(check.get("message") or check.get("detail") or ""))
        row = Text()
        row.append(icon, style)
        row.append(name)
        row.append("  ")
        row.append(status or "?", style)
        row.append("  ")
        row.append(message)
        if check.get("optional"):
            row.append("  (opcional)", _STYLE_DIM)
        return row

    def _render_report(self) -> None:
        report = self._report or {}
        kind = str(report.get("kind") or self._run_kind or "?")
        status = terminal_literal(str(report.get("status") or "?"))
        style = _STYLE_OK if status == "ok" else _STYLE_BAD if status in {"fail", "error"} else _STYLE_WARN
        state = self.query_one("#dg-report-state", Static)
        state.update(
            Text("Informe ", style=_STYLE_DIM)
            .append(terminal_literal(kind), _STYLE_DIM)
            .append(" · ", style=_STYLE_DIM)
            .append(status, style)
            .append(f" · {len(self._checks)} comprobaciones", style=_STYLE_DIM)
        )
        meta = []
        if report.get("json_path"):
            meta.append(f"JSON: {report['json_path']}")
        if report.get("markdown_path"):
            meta.append(f"Informe: {report['markdown_path']}")
        self.query_one("#dg-report-meta", Static).update(terminal_literal("\n".join(meta)))
        self._set_status(f"Chequeo {kind} terminado: {status}", ok=status == "ok", error=status in {"fail", "error"})

    # -- mantenimiento (diagnostics.action) ------------------------------------

    def _selected_package(self) -> dict[str, Any] | None:
        view = self.query_one("#dg-packages", ListView)
        packages = self._packages_cache
        if not packages or view.index is None or not 0 <= view.index < len(packages):
            return None
        return packages[view.index]

    def _selected_rollback(self) -> str | None:
        view = self.query_one("#dg-rollbacks", ListView)
        versions = self._rollback_versions
        if not versions or view.index is None or not 0 <= view.index < len(versions):
            return None
        return versions[view.index]

    @on(ListView.Highlighted, "#dg-packages")
    def _package_highlighted(self, event: ListView.Highlighted) -> None:
        del event
        self._render_package_note()

    @on(ListView.Highlighted, "#dg-rollbacks")
    def _rollback_highlighted(self, event: ListView.Highlighted) -> None:
        del event
        self._render_package_note()

    def _render_package_note(self) -> None:
        package = self._selected_package()
        note = self.query_one("#dg-package-note", Static)
        apply_btn = self.query_one("#dg-apply-btn", Button)
        check_btn = self.query_one("#dg-check-btn", Button)
        rollback_btn = self.query_one("#dg-rollback-btn", Button)
        if package is None and not self._packages_cache:
            note.update("")
            apply_btn.disabled = True
            check_btn.disabled = True
        elif package is None:
            note.update("Selecciona un paquete de la lista.")
            apply_btn.disabled = True
            check_btn.disabled = True
        else:
            signature = str(package.get("signature_status", ""))
            check_btn.disabled = False
            if signature == "valid" and self._apply_available:
                apply_btn.disabled = False
                note.update(
                    terminal_literal(
                        f"{package.get('id')} · version {package.get('version')} · canal {package.get('channel')} · firma valida"
                    )
                )
            else:
                # Fail closed: sin firma valida no se ofrece aplicar.
                apply_btn.disabled = True
                note.update(
                    terminal_literal(
                        f"{package.get('id')} · firma {signature or 'desconocida'}: aplicar no se ofrece (instalacion no disponible o firma no valida)."
                    )
                )
        rollback_btn.disabled = not self._apply_available or self._selected_rollback() is None

    @on(Button.Pressed, "#dg-doctor-btn")
    def _doctor_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_run_doctor()

    @on(Button.Pressed, "#dg-product-btn")
    def _product_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_run_product()

    @on(Button.Pressed, "#dg-list-btn")
    def _list_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._maintenance_action("update.list")

    @on(Button.Pressed, "#dg-check-btn")
    def _check_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        package = self._selected_package()
        if package is None:
            self._action_result("Selecciona un paquete primero.", warn=True)
            return
        self._maintenance_action("update.check", package_id=str(package.get("id", "")))

    @on(Button.Pressed, "#dg-apply-btn")
    def _apply_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        package = self._selected_package()
        if package is None:
            self._action_result("Selecciona un paquete primero.", warn=True)
            return
        self._maintenance_action("update.apply", package_id=str(package.get("id", "")))

    @on(Button.Pressed, "#dg-rollback-btn")
    def _rollback_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        version = self._selected_rollback()
        if version is None:
            self._action_result("Selecciona una version anterior primero.", warn=True)
            return
        self._maintenance_action("update.rollback", version=str(version))

    @on(Button.Pressed, "#dg-clear-btn")
    def _clear_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._maintenance_action("license.clear")

    @on(Button.Pressed, "#dg-import-btn")
    def _import_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._app.push_screen(LicenseImportModal(), self._on_import_document)

    def _on_import_document(self, document: str | None) -> None:
        if not self._scope_current():
            return
        if not document:
            self._action_result("Importacion cancelada. No se envio nada.")
            return
        self._maintenance_action("license.import", license=document)

    def _maintenance_action(self, operation: str, **fields: str) -> None:
        if not self._scope_current():
            return
        if operation not in _OPERATION_LABELS and operation != "update.list":
            self._action_result("Accion desconocida; no se envio nada.", error=True)
            return
        if self._acting or self._pending_grant is not None:
            self._action_result("Ya hay una accion en curso; espera su resultado.", warn=True)
            return
        bridge = self._app._bridge
        if bridge is None:
            self._action_result("Sin bridge conectado", error=True)
            return
        self._acting = True
        label = _OPERATION_LABELS.get(operation, operation)
        self._set_status(f"Solicitando {label}...")
        scope = str(bridge.active_conversation_id)
        self._pending_operation = operation
        self._pending_fields = fields
        try:
            self._action_request = self._app.shell.requests.submit(
                lambda: bridge.send("diagnostics.action", conversation_id=scope, operation=operation, **fields),
                self._on_action_first,
                responses=("diagnostics.action.result",),
                timeout=ACTION_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._acting = False
            self._pending_fields.clear()
            self._set_status(f"No se pudo pedir {label}: {type(exc).__name__}", error=True)
            return
        if self._action_timer is not None:
            self._action_timer.stop()
        self._action_timer = self._app.set_timer(ACTION_TIMEOUT + 5, self._action_lost)

    def _action_lost(self) -> None:
        self._action_timer = None
        if not self._acting:
            return
        self._acting = False
        self._set_status("La respuesta de la accion no llego; reintentalo.", error=True)

    def _on_action_first(self, event: dict[str, Any]) -> None:
        if not self._scope_current():
            return
        self._acting = False
        if self._action_timer is not None:
            self._action_timer.stop()
            self._action_timer = None
        if event.get("type") == "error":
            self._pending_fields.clear()
            self._pending_operation = None
            self._action_result(f"La accion fallo: {event.get('message', '')}", error=True)
            return
        result = _mapping(event.get("result"))
        operation = self._pending_operation or str(result.get("operation", ""))
        if operation not in _OPERATION_LABELS and operation != "update.list" or result.get("operation") != operation:
            self._pending_fields.clear()
            self._pending_operation = None
            self._action_result("Respuesta de accion desconocida; no se ofrece ejecutar.", error=True)
            return
        status = str(result.get("status", ""))
        if status == "approval_required":
            if (
                operation not in _CONSEQUENCES
                or result.get("operation") != operation
                or not result.get("approval_id")
                or not result.get("confirmation_token")
            ):
                self._pending_fields.clear()
                self._pending_operation = None
                self._action_result("Confirmacion incompleta o desconocida; no se ofrece ejecutar.", error=True)
                return
            grant = result
            self._pending_grant = grant
            consequence = _CONSEQUENCES[operation]
            target = self._pending_fields
            if target.get("package_id"):
                consequence += f" Paquete: {target['package_id']}."
            if target.get("version"):
                consequence += f" Version: {target['version']}."
            self._app.push_screen(
                DiagnosticsConfirmModal(
                    operation=operation,
                    consequence=consequence,
                    token=str(grant.get("confirmation_token", "")),
                    expires_at=grant.get("expires_at"),
                ),
                self._on_action_confirmed,
            )
            return
        self._pending_operation = None
        self._pending_fields = {}
        self._render_action_result(operation, result)

    def _on_action_confirmed(self, typed: str | None) -> None:
        if not self._scope_current():
            return
        grant = self._pending_grant
        operation = self._pending_operation
        fields = self._pending_fields
        self._pending_grant = None
        self._pending_fields = {}
        if not typed or grant is None or operation is None:
            self._pending_operation = None
            self._action_result("Accion cancelada. No se envio nada.")
            return
        bridge = self._app._bridge
        if bridge is None:
            self._action_result("Sin bridge conectado", error=True)
            return
        self._acting = True
        approval_id = str(grant.get("approval_id", ""))
        self._set_status("Aplicando la accion confirmada...")
        scope = str(bridge.active_conversation_id)
        try:
            self._action_request = self._app.shell.requests.submit(
                lambda: bridge.send(
                    "diagnostics.action",
                    conversation_id=scope,
                    operation=operation,
                    approval_id=approval_id,
                    confirmation_token=typed,
                    **fields,
                ),
                self._on_action_done,
                responses=("diagnostics.action.result",),
                timeout=ACTION_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._acting = False
            self._pending_operation = None
            self._set_status(f"No se pudo enviar la accion: {type(exc).__name__}", error=True)
            return
        if self._action_timer is not None:
            self._action_timer.stop()
        self._action_timer = self._app.set_timer(ACTION_TIMEOUT + 5, self._action_lost)

    def _on_action_done(self, event: dict[str, Any]) -> None:
        if not self._scope_current():
            return
        self._acting = False
        if self._action_timer is not None:
            self._action_timer.stop()
            self._action_timer = None
        if event.get("type") == "error":
            self._action_result(f"La accion fue rechazada: {event.get('message', '')}", error=True)
            return
        result = _mapping(event.get("result"))
        operation = str(result.get("operation", ""))
        expected = self._pending_operation
        self._pending_operation = None
        if operation != expected or operation not in _CONSEQUENCES:
            self._action_result("Respuesta de accion desconocida; no se confirma exito.", error=True)
            return
        self._render_action_result(operation, result)
        if operation in {"license.import", "license.clear", "update.apply", "update.rollback"}:
            # El entorno cambia: reconsultarlo y reflejar el estado real.
            self._load_env()

    def _render_action_result(self, operation: str, result: dict[str, Any]) -> None:
        status = str(result.get("status", ""))
        label = _OPERATION_LABELS.get(operation, operation)
        if status == "approval_required":
            self._action_result(f"{label}: se necesita confirmacion.", warn=True)
            return
        if status == "unavailable":
            reason = result.get("reason") or "sin razon informada"
            self._action_result(f"{label} no disponible: {reason}", warn=True)
            return
        if status == "verified":
            update = _mapping(result.get("update"))
            version = update.get("version") or "?"
            signature = update.get("signature_status") or "?"
            self._action_result(f"Paquete verificado: version {version} · firma {signature}.", ok=True)
            return
        if status in {"ok", "imported", "cleared", "applied", "rolled_back"}:
            done = {
                "imported": "Licencia importada.",
                "cleared": "Licencia borrada; la instalacion vuelve a free.",
                "applied": "Paquete aplicado; el runtime quedo en la version del paquete.",
                "rolled_back": "Version restaurada.",
                "ok": "Listo.",
            }[status]
            self._action_result(f"{label}: {done}", ok=True)
            if operation == "update.list":
                self._render_catalog(result)
            return
        # Estado no reconocido: mostrarlo tal cual, sin inventar exito.
        self._action_result(f"{label}: estado {status or 'desconocido'} (sin interpretar).", warn=True)

    def _render_catalog(self, result: dict[str, Any]) -> None:
        packages = _sequence(result.get("packages"))
        rollbacks = _sequence(result.get("rollback_versions"))
        self._packages_cache = [row for row in packages if isinstance(row, dict)]
        self._apply_available = result.get("apply_available") is True
        self._rollback_versions = [str(item) for item in rollbacks]
        packages_view = self.query_one("#dg-packages", ListView)
        packages_view.clear()
        for package in self._packages_cache:
            row = Text()
            row.append(terminal_literal(str(package.get("id", "")))[:28].ljust(28))
            row.append(str(package.get("version") or "?"), _STYLE_ACCENT)
            signature = str(package.get("signature_status", ""))
            signature_style = _STYLE_OK if signature == "valid" else _STYLE_WARN
            row.append(f"  {signature}", signature_style)
            packages_view.append(ListItem(Static(row, classes="dg-pkg-row", markup=False)))
        rollbacks_view = self.query_one("#dg-rollbacks", ListView)
        rollbacks_view.clear()
        for version in self._rollback_versions:
            rollbacks_view.append(ListItem(Static(terminal_literal(version), classes="dg-pkg-row", markup=False)))
        summary = f"{len(self._packages_cache)} paquetes en la bandeja"
        if not result.get("apply_available"):
            summary += " · aplicar no disponible en esta instalacion"
        self.query_one("#dg-packages-state", Static).update(terminal_literal(summary))
        self._render_package_note()

    # -- estados ----------------------------------------------------------------

    def action_reload(self) -> None:
        self._load_env()

    def _scope_current(self) -> bool:
        if self._closing:
            return False
        bridge = self._app._bridge
        if bridge is None or str(bridge.active_conversation_id) != self._scope:
            self._finish_run()
            self._pending_fields.clear()
            self._pending_grant = None
            self._pending_operation = None
            self._retire_requests()
            self._set_status("La conversacion cambio; cierra y vuelve a abrir Diagnostico.", error=True)
            return False
        return True

    def _retire_requests(self) -> None:
        requests = self._app.shell.requests
        for request_id in (self._env_request, self._action_request):
            if request_id is not None:
                requests.retire(request_id)
        self._env_request = self._action_request = None

    def _set_status(self, text: str, *, error: bool = False, ok: bool = False, warn: bool = False) -> None:
        try:
            status = self.query_one("#dg-status", Static)
        except NoMatches:
            # El status puede llegar antes de montar los hijos: reintentar.
            if not self._closing and text:
                self.app.call_after_refresh(lambda: self._set_status(text, error=error, ok=ok, warn=warn))
            return
        status.update(terminal_literal(text))
        status.set_class(error, "dg-error")
        status.set_class(ok, "dg-ok")
        status.set_class(warn, "dg-warn")

    def _action_result(self, text: str, *, error: bool = False, ok: bool = False, warn: bool = False) -> None:
        widget = self.query_one("#dg-action-result", Static)
        widget.update(terminal_literal(text))
        widget.set_class(error, "dg-error")
        widget.set_class(ok, "dg-ok")
        widget.set_class(warn, "dg-warn")
        self._set_status(text, error=error, ok=ok, warn=warn)


def _register_palette_command() -> None:
    """Destino de paleta: abrir Diagnostico desde Ctrl+K."""
    from nexo.terminal.palette import registrar_comando

    registrar_comando("abrir-diagnostico", "Diagnostico", "Abrir Diagnostico", open_diagnostics)


_register_palette_command()
