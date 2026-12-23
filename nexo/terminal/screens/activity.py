"""Actividad (seccion 8): registro, ejecuciones, salidas de red, bloqueos y metricas.

Cliente in-process de ``observability.get`` (``observability.snapshot``): la
misma vista que Desktop, con las fuentes que ya escribe el runtime (activity.log
rotado, auditoria web, egreso a proveedores, locks sin token, historial de jobs
y metricas por modelo). Todo el texto llega redactado del bridge y aqui se
renderiza inerte; la vista no reconstruye ningun valor sensible.

El refresco es por evento (turnos, estado del runtime, entrada a la seccion) y
manual con ``r``: nunca sondeo agresivo. El alcance de egreso y el truncado del
registro se muestran cuando el snapshot los indica. Esta seccion reenvia ademas
los eventos ``diagnostics.*`` a la pantalla Diagnostico abierta, porque el run
emite varios progresos con el mismo id de request. Ver tui-preview-spec 7.3.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import ListItem, ListView, Static

from nexo.terminal.screens import diagnostics as diagnostics_screen
from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from textual.timer import Timer

    from nexo.terminal.app import TerminalFaceApp

SNAPSHOT_TIMEOUT = 30.0
REFRESH_DEBOUNCE = 0.3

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
_STYLE_MUTED = Style(color=_T.muted)
_STYLE_ACCENT = Style(color=_T.accent)
_LEVEL_STYLES = {"ERROR": _STYLE_BAD, "WARN": _STYLE_WARN, "WARNING": _STYLE_WARN, "INFO": _STYLE_MUTED}
_RUN_STATUS_STYLES = {
    "completed": _STYLE_OK,
    "failed": _STYLE_BAD,
    "blocked": _STYLE_WARN,
    "awaiting_approval": _STYLE_WARN,
    "running": _STYLE_ACCENT,
}

# (id del riel, etiqueta, cabecera de la tabla)
_CATEGORIES = (
    ("registro", "Registro", "HORA       NIVEL    MENSAJE"),
    ("ejecuciones", "Ejecuciones", "ESTADO         TRABAJO                              MODELO"),
    ("red", "Salidas de red", "ORIGEN     DESTINO                              EVENTO"),
    ("bloqueos", "Bloqueos", "OBJETIVO                            MODO     ESTADO"),
    ("metricas", "Metricas", "MEDIDA"),
)
_CATEGORY_IDS = tuple(item[0] for item in _CATEGORIES)

_SECTION_CSS = f"""
#activity-columns {{ height: 1fr; }}
#activity-rail {{ width: 24; min-width: 18; border-right: solid {_T.line}; }}
#activity-rail ListView {{
    background: {_T.main}; border: none; height: 1fr; padding: 0; scrollbar-size-vertical: 1;
}}
#activity-rail-list ListItem {{ background: transparent; height: auto; }}
.activity-rail-row {{ background: {_T.main}; color: {_T.text}; width: 1fr; padding: 0 1; }}
#activity-rail-list ListItem.-hovered .activity-rail-row {{ background: {_T.panel2}; }}
#activity-rail-list ListItem.-highlight .activity-rail-row {{ background: {_T.panel3}; color: {_T.text}; }}
#activity-rail-list ListView:focus ListItem.-highlight .activity-rail-row {{
    background: {_T.accw}; color: {_T.accent}; text-style: bold;
}}
#activity-panel {{ width: 1fr; }}
#activity-status {{ height: auto; min-height: 1; padding: 0 1; color: {_T.muted}; }}
#activity-status.activity-error {{ color: {_T.bad}; }}
#activity-status.activity-ok {{ color: {_T.ok}; }}
#activity-table-title {{ height: auto; padding: 0 1; color: {_T.text}; text-style: bold; }}
#activity-table-header {{ height: 1; padding: 0 1; color: {_T.dim}; }}
#activity-table {{
    border: none; background: {_T.main}; padding: 0; height: 1fr; scrollbar-size-vertical: 1;
}}
#activity-table ListItem {{ background: transparent; height: auto; overflow: hidden hidden; }}
.activity-row {{ background: {_T.main}; color: {_T.text}; width: 1fr; height: auto; padding: 0 1; }}
#activity-table ListItem.-hovered .activity-row {{ background: {_T.panel2}; }}
#activity-table ListItem.-highlight .activity-row {{ background: {_T.panel3}; color: {_T.text}; }}
#activity-table:focus ListItem.-highlight .activity-row {{ background: {_T.accw}; color: {_T.accent}; text-style: bold; }}
#activity-table-state {{ height: auto; padding: 0 1; color: {_T.dim}; }}
#activity-table-state.activity-error {{ color: {_T.bad}; }}
#activity-detail-title {{ height: auto; padding: 0 1; color: {_T.text}; text-style: bold; }}
#activity-detail-body {{ height: 1fr; padding: 0 1; color: {_T.muted}; }}
/* Anchura responsiva con clases propias: el DEFAULT_CSS de la seccion no ve
   ancestros (#root); se gobierna desde on_resize como el resto del shell. */
.activity-compact #activity-rail {{ width: 20; }}
.activity-narrow #activity-rail {{
    width: 1fr; border-right: none; border-bottom: solid {_T.line}; height: auto; max-height: 5;
}}
.activity-narrow #activity-rail ListView {{ height: auto; max-height: 4; }}
"""


def _bar(filled: int, total: int, width: int = 20) -> Text:
    """Barra de texto acotada para metricas; sin division por cero."""
    if total <= 0:
        filled_cells = 0
    else:
        filled_cells = max(0, min(width, round(width * filled / total)))
    bar = Text()
    bar.append("█" * filled_cells, _STYLE_ACCENT)
    bar.append("░" * (width - filled_cells), _STYLE_DIM)
    return bar


@registrar_pantalla
class ActivitySection(TerminalSection):
    """Vista de consulta del snapshot de observabilidad de la conversacion."""

    section_id = "activity"
    title = "Actividad"
    navigation_number = 8
    shortcuts = (
        "↑↓ Moverse · Tab Riel / Lista / Detalle · Enter Detalle · r Refrescar · F5 Diagnostico · Ctrl+K Comandos"
    )
    # mission.snapshot llega con el latido del panel (cada 2,5 s): restaura el
    # foco de la seccion cuando el on_show de reentrada no dispara (Textual 5.3).
    # diagnostics.* y los error correlacionados se reenvian a la pantalla
    # Diagnostico abierta (los runs emiten varios eventos con el mismo id).
    event_types = (
        "observability.snapshot",
        "runtime.status",
        "turn.end",
        "turn.details",
        "mission.snapshot",
        "conversation.changed",
        "diagnostics.*",
        "error",
    )

    BINDINGS = [
        Binding("tab", "cycle_focus", "Riel / Lista / Detalle", show=False),
        Binding("shift+tab", "cycle_focus_back", "Atras", show=False),
        Binding("r", "reload", "Refrescar"),
        Binding("f5", "diagnostics", "Diagnostico"),
    ]

    DEFAULT_CSS = _SECTION_CSS

    def __init__(self) -> None:
        super().__init__()
        self._data: dict[str, Any] | None = None
        self._conversation = ""
        self._loading = False
        self._stale = True
        self._category = 0
        self._rebuilding = False
        self._row_titles: list[str] = []
        self._refresh_timer: Timer | None = None
        self._snapshot_timer: Timer | None = None
        self._closed = False

    # -- composicion -----------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="activity-columns"):
            with Vertical(id="activity-rail"):
                yield ListView(
                    *(
                        ListItem(Static(label, classes="activity-rail-row", markup=False))
                        for _, label, _ in _CATEGORIES
                    ),
                    id="activity-rail-list",
                )
            with Vertical(id="activity-panel"):
                yield Static("", id="activity-status", markup=False)
                yield Static("Registro", id="activity-table-title", markup=False)
                yield Static(_CATEGORIES[0][2], id="activity-table-header", markup=False)
                yield ListView(id="activity-table")
                yield Static("", id="activity-table-state", markup=False)
                yield Static("", id="activity-detail-title", markup=False)
                with VerticalScroll(id="activity-detail-scroll"):
                    yield Static("", id="activity-detail-body", markup=False)

    def on_resize(self, event: events.Resize) -> None:
        width = event.size.width
        self.set_class(width < 120, "activity-compact")
        self.set_class(width < 84, "activity-narrow")

    def on_show(self) -> None:
        if self._stale or self._data is None:
            self._load()
        self.app.call_after_refresh(self._focus_table)

    def on_hide(self) -> None:
        self._stale = True
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None

    def on_unmount(self) -> None:
        self._closed = True
        for timer in (self._refresh_timer, self._snapshot_timer):
            if timer is not None:
                timer.stop()
        self._refresh_timer = None
        self._snapshot_timer = None

    # -- carga -----------------------------------------------------------------

    @property
    def _app(self) -> TerminalFaceApp:
        return self.app  # type: ignore[return-value]

    def _load(self) -> None:
        if self._closed:
            return
        if self._loading:
            self._stale = True
            return
        bridge = self._app._bridge
        if bridge is None:
            self._table_state("Sin bridge conectado", error=True)
            return
        self._loading = True
        self._stale = False
        scope = str(bridge.active_conversation_id)
        self._conversation = scope
        self._set_status("Consultando actividad...")
        self._table_state("Cargando...")
        try:
            self._app.shell.requests.submit(
                lambda: bridge.send("observability.get", conversation_id=scope),
                self._on_snapshot,
                responses=("observability.snapshot",),
                timeout=SNAPSHOT_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._loading = False
            self._stale = True
            self._set_status(f"No se pudo consultar la actividad: {exc}", error=True)
            return
        if self._snapshot_timer is not None:
            self._snapshot_timer.stop()
        # Watchdog: si el shell barre el pendiente (cambio de scope), ni el
        # callback ni la expiracion disparan; este timer si.
        self._snapshot_timer = self._app.set_timer(SNAPSHOT_TIMEOUT + 5, self._snapshot_lost)

    def _snapshot_lost(self) -> None:
        self._snapshot_timer = None
        if not self._loading:
            return
        self._loading = False
        self._stale = True
        self._set_status("La actividad no llego; reintentando...", error=True)
        if self._app.shell.active == self.section_id:
            self._load()

    def _on_snapshot(self, event: dict[str, Any]) -> None:
        if self._closed or event.get("conversation_id", self._conversation) != self._conversation:
            return
        self._loading = False
        if self._snapshot_timer is not None:
            self._snapshot_timer.stop()
            self._snapshot_timer = None
        if event.get("type") == "error":
            self._stale = True
            self._set_status(f"No se pudo consultar la actividad: {event.get('message', '')}", error=True)
            self._table_state("Error", error=True)
            return
        data = event.get("observability")
        if not isinstance(data, dict):
            self._stale = True
            self._set_status("El runtime no devolvio un snapshot de actividad utilizable.", error=True)
            self._table_state("Error", error=True)
            return
        self._data = data
        self._conversation = str(event.get("conversation_id", ""))
        self._set_status("")
        self._render_category()
        if self._stale:
            self._load()

    # -- eventos del bridge ------------------------------------------------------

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        if self._closed:
            return
        etype = str(event.get("type", ""))
        current = str(self._app._bridge.active_conversation_id)
        if self._conversation != current:
            self._conversation = current
            self._data = None
            self._loading = False
            self._stale = True
            if self._snapshot_timer is not None:
                self._snapshot_timer.stop()
                self._snapshot_timer = None
            self._render_category()
            self._schedule_refresh()
        # Solo el callback correlacionado aplica snapshots. El broadcast puede
        # ser duplicado o tardio; el cambio de scope ya invalido el dato previo.
        if etype == "observability.snapshot":
            return
        if etype.startswith("diagnostics.") or etype == "error":
            # Solo interesan a una pantalla Diagnostico abierta; el filtro fino
            # (id del run) lo hace la propia pantalla.
            diagnostics_screen.notify(self.app, event)
            if etype.startswith("diagnostics."):
                return
        if etype in {"runtime.status", "turn.end", "turn.details"}:
            self._schedule_refresh()
            return
        if etype == "mission.snapshot":
            self._heartbeat()

    def _heartbeat(self) -> None:
        """Latido del panel: recupera carga y foco SOLO si la seccion esta
        activa y el foco es nulo o el boton de navegacion (nunca se roba al
        compositor ni a otro control)."""
        try:
            if self._app.shell.active != self.section_id or len(self.app.screen_stack) > 1:
                return
            if self._stale and not self._loading:
                self._load()
            focused = self.app.focused
            if focused is None or focused.id == f"nav-{self.section_id}":
                self._focus_table()
        except Exception:  # noqa: BLE001 - durante el desmontaje el arbol puede faltar
            return

    def _schedule_refresh(self) -> None:
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
        self._refresh_timer = self._app.set_timer(REFRESH_DEBOUNCE, self._refresh_now)

    def _refresh_now(self) -> None:
        self._refresh_timer = None
        if self._app.shell.active == self.section_id and len(self.app.screen_stack) == 1:
            self._load()
        else:
            self._stale = True

    # -- foco y atajos ------------------------------------------------------------

    def _focus_table(self) -> None:
        try:
            self.query_one("#activity-table", ListView).focus()
        except Exception:  # noqa: BLE001 - durante el desmontaje el arbol puede faltar
            return

    _FOCUS_ORDER = ("#activity-rail-list", "#activity-table", "#activity-detail-scroll")

    def _cycle_focus(self, step: int) -> None:
        try:
            focused = self.app.focused
            widgets = [self.query_one(selector) for selector in self._FOCUS_ORDER]
            current = next((index for index, widget in enumerate(widgets) if widget is focused), -1)
            widgets[(current + step) % len(widgets)].focus()
        except Exception:  # noqa: BLE001 - durante el desmontaje el arbol puede faltar
            return

    def action_cycle_focus(self) -> None:
        self._cycle_focus(+1)

    def action_cycle_focus_back(self) -> None:
        self._cycle_focus(-1)

    def action_focus_detail(self) -> None:
        try:
            self.query_one("#activity-detail-scroll").focus()
        except Exception:  # noqa: BLE001
            return

    def action_reload(self) -> None:
        self._load()

    def action_diagnostics(self) -> None:
        diagnostics_screen.open_diagnostics(self._app)

    # -- render ------------------------------------------------------------------

    @on(ListView.Highlighted, "#activity-rail-list")
    def _rail_highlighted(self, event: ListView.Highlighted) -> None:
        control = event.control
        if self._rebuilding or control is None or not control.has_focus:
            return
        index = control.index
        if index is not None and index != self._category:
            self._category = index
            self._render_category()

    @on(ListView.Highlighted, "#activity-table")
    def _table_highlighted(self, event: ListView.Highlighted) -> None:
        control = event.control
        if self._rebuilding or control is None or not control.has_focus:
            return
        if control.index is not None:
            self._render_detail()

    @on(ListView.Selected, "#activity-table")
    def _table_selected(self, event: ListView.Selected) -> None:
        # Enter sobre una fila lleva el foco al detalle para desplazarlo.
        event.stop()
        self.action_focus_detail()

    def _render_category(self) -> None:
        category_id, label, header = _CATEGORIES[self._category]
        title = self.query_one("#activity-table-title", Static)
        title.update(terminal_literal(f"{label} de actividad"))
        self.query_one("#activity-table-header", Static).update(terminal_literal(header))
        try:
            rows, self._row_titles, state, error = self._category_rows(category_id)
        except (ValueError, TypeError, OverflowError):
            rows, self._row_titles, state, error = (
                [],
                [],
                "Datos de actividad no validos; pulsa r para reintentar.",
                True,
            )
        self._rebuilding = True
        try:
            table = self.query_one("#activity-table", ListView)
            table.clear()
            if rows:
                table.extend(ListItem(Static(row, classes="activity-row", markup=False)) for row in rows)
                table.index = 0
        finally:
            self._rebuilding = False
        self._table_state(state, error=error)
        self._render_detail()
        if rows:
            self.call_after_refresh(self._settle_selection)

    def _settle_selection(self) -> None:
        if self._closed:
            return
        table = self.query_one("#activity-table", ListView)
        if table.children:
            if any(not child.is_mounted for child in table.children):
                self.call_after_refresh(self._settle_selection)
                return
            # clear/extend desmontan y montan en diferido: fijar el foco sobre
            # los hijos nuevos, sin conservar el highlight del nodo retirado.
            table.index = None
            table.index = 0
            self._render_detail()

    def _category_rows(self, category_id: str) -> tuple[list[Text], list[str], str, bool]:
        data = self._data
        if data is None:
            return [], [], "Sin datos", False
        if category_id == "registro":
            log = _mapping(data.get("activity_log"))
            lines = _sequence(log.get("lines"))
            rows: list[Text] = []
            titles: list[str] = []
            for line in lines:
                if not isinstance(line, dict):
                    continue
                row = Text()
                row.append(f"{terminal_literal(str(line.get('at', '')))[:19]:<19}  ", _STYLE_DIM)
                level = terminal_literal(str(line.get("level", ""))).upper()
                row.append(f"{level:<8}", _LEVEL_STYLES.get(level, _STYLE_MUTED))
                row.append(terminal_literal(str(line.get("message", ""))))
                rows.append(row)
                titles.append(f"{line.get('at', '')} · {level}")
            if not log.get("available"):
                return [], [], "Registro de actividad no disponible todavia", False
            state = f"{len(rows)} eventos" if rows else "Sin eventos"
            if log.get("truncated"):
                state += " · registro truncado por el runtime (se muestra el final)"
            return rows, titles, state, False
        if category_id == "ejecuciones":
            runs = _sequence(data.get("runs"))
            rows = []
            titles = []
            for run in runs:
                if not isinstance(run, dict):
                    continue
                row = Text()
                status = terminal_literal(str(run.get("status", "")))
                row.append(f"{status:<15}", _RUN_STATUS_STYLES.get(status, _STYLE_MUTED))
                row.append(
                    terminal_literal(str(run.get("objective") or run.get("kind") or run.get("job_id", "")))[:38].ljust(
                        38
                    )
                )
                row.append("  ")
                row.append(terminal_literal(str(run.get("model") or "-")), _STYLE_DIM)
                rows.append(row)
                titles.append(str(run.get("job_id") or run.get("kind") or "ejecucion"))
            return rows, titles, f"{len(rows)} ejecuciones" if rows else "Sin ejecuciones registradas", False
        if category_id == "red":
            egress = _sequence(data.get("egress"))
            rows = []
            titles = []
            for item in egress:
                if not isinstance(item, dict):
                    continue
                row = Text()
                kind = str(item.get("kind", ""))
                row.append(f"{'proveedor' if kind == 'provider' else 'web':<10}")
                row.append(terminal_literal(str(item.get("target") or "?"))[:38].ljust(38))
                row.append("  ")
                row.append(terminal_literal(str(item.get("event") or "-")), _STYLE_DIM)
                rows.append(row)
                titles.append(str(item.get("target") or "?"))
            scope = str(data.get("provider_egress_scope") or "")
            state = f"{len(rows)} salidas" if rows else "Sin salidas de red registradas"
            if scope:
                state += f" · alcance del egreso a proveedores: {scope}"
            return rows, titles, state, False
        if category_id == "bloqueos":
            locks = _sequence(data.get("locks"))
            rows = []
            titles = []
            for lock in locks:
                if not isinstance(lock, dict):
                    continue
                row = Text()
                row.append(terminal_literal(str(lock.get("target") or "?"))[:36].ljust(36))
                row.append("  ")
                row.append(f"{terminal_literal(str(lock.get('mode') or '-')):<8}", _STYLE_MUTED)
                state_text = terminal_literal(str(lock.get("state") or "-"))
                style = _STYLE_WARN if lock.get("expired") else _STYLE_MUTED
                row.append(state_text, style)
                if lock.get("expired"):
                    row.append(" (expirado)", _STYLE_WARN)
                rows.append(row)
                titles.append(str(lock.get("target") or "?"))
            return rows, titles, f"{len(rows)} bloqueos activos" if rows else "Sin bloqueos de workspace", False
        # metricas: barras de texto sobre los contadores del snapshot.
        metrics = _mapping(data.get("metrics"))
        if not metrics:
            return [], [], "Sin metricas", False
        rows = []
        titles = []
        total = metrics.get("missions_total") or 0
        completed = metrics.get("missions_completed") or 0
        row = Text("Misiones completadas  ")
        row.append(_bar(int(completed), int(total)))
        row.append(f"  {completed}/{total}", _STYLE_DIM)
        rows.append(row)
        titles.append(f"Misiones completadas: {completed}/{total}")
        failed = metrics.get("missions_failed") or 0
        blocked = metrics.get("missions_blocked") or 0
        row = Text("Misiones con fallo    ")
        row.append(_bar(int(failed), int(total)))
        row.append(f"  {failed} fallos · {blocked} bloqueos", _STYLE_DIM)
        rows.append(row)
        titles.append(f"Misiones con fallo: {failed} · bloqueos: {blocked}")
        blocks = metrics.get("security_blocks") or 0
        row = Text("Bloqueos de seguridad ")
        row.append(str(int(blocks)), _STYLE_BAD if blocks else _STYLE_DIM)
        rows.append(row)
        titles.append("Bloqueos de seguridad")
        tokens = metrics.get("estimated_tokens") or 0
        row = Text("Tokens estimados      ")
        row.append(str(int(tokens)), _STYLE_DIM)
        rows.append(row)
        titles.append("Tokens estimados")
        rate = metrics.get("success_rate")
        if isinstance(rate, (int, float)):
            row = Text("Tasa de exito         ")
            row.append(f"{round(float(rate) * 100, 1)}%", _STYLE_DIM)
            rows.append(row)
            titles.append("Tasa de exito")
        duration = metrics.get("average_duration_seconds")
        if isinstance(duration, (int, float)):
            row = Text("Duracion media        ")
            row.append(f"{round(float(duration), 1)} s", _STYLE_DIM)
            rows.append(row)
            titles.append("Duracion media")
        models = _sequence(metrics.get("models"))
        top = max((int(item.get("jobs", 0)) for item in models if isinstance(item, dict)), default=0)
        for item in models[:8]:
            if not isinstance(item, dict):
                continue
            jobs = int(item.get("jobs", 0))
            row = Text()
            row.append(terminal_literal(str(item.get("model") or "?"))[:18].ljust(19))
            row.append(_bar(jobs, top or 1))
            row.append(f"  {jobs} jobs", _STYLE_DIM)
            rows.append(row)
            titles.append(f"Uso del modelo {item.get('model')}")
        state = f"{total} misiones"
        if models:
            state += f" · {len(models)} modelos"
        return rows, titles, state, False

    # -- detalle -------------------------------------------------------------------

    def _render_detail(self) -> None:
        category_id, _, _ = _CATEGORIES[self._category]
        title = self.query_one("#activity-detail-title", Static)
        body = self.query_one("#activity-detail-body", Static)
        data = self._data
        if data is None:
            title.update("Sin datos de actividad")
            body.update("")
            return
        index = self._detail_index()
        if index is None or not 0 <= index < len(self._row_titles):
            title.update("Sin fila seleccionada")
            body.update("")
            return
        title.update(terminal_literal(self._row_titles[index]))
        detail = self._detail_text(category_id, index)
        body.update(terminal_literal(detail) if detail else "Selecciona una fila para ver su detalle.")

    def _detail_index(self) -> int | None:
        try:
            return self.query_one("#activity-table", ListView).index
        except Exception:  # noqa: BLE001 - durante el desmontaje el arbol puede faltar
            return None

    def _detail_text(self, category_id: str, index: int) -> str:
        data = self._data or {}
        if category_id == "registro":
            log = _mapping(data.get("activity_log"))
            lines = [line for line in (log.get("lines") or []) if isinstance(line, dict)]
            if not 0 <= index < len(lines):
                return ""
            line = lines[index]
            return f"{line.get('at', '')} · {line.get('level', '')}\n{line.get('message', '')}"
        if category_id == "ejecuciones":
            runs = [run for run in (data.get("runs") or []) if isinstance(run, dict)]
            if not 0 <= index < len(runs):
                return ""
            run = runs[index]
            parts = [
                f"{run.get('job_id', '')} · {run.get('kind', '')}",
                f"Estado: {run.get('status', '')}",
            ]
            if run.get("objective"):
                parts.append(f"Objetivo: {run['objective']}")
            if run.get("model"):
                parts.append(f"Modelo: {run['model']}")
            if run.get("tokens") is not None:
                parts.append(f"Tokens estimados: {run['tokens']}")
            parts.append(f"Creada: {run.get('created_at', '')} · Actualizada: {run.get('updated_at', '')}")
            return "\n".join(parts)
        if category_id == "red":
            egress = [item for item in (data.get("egress") or []) if isinstance(item, dict)]
            if not 0 <= index < len(egress):
                return ""
            item = egress[index]
            parts = [f"{item.get('kind', '')} · {item.get('event', '')}", f"Destino: {item.get('target', '')}"]
            if item.get("at"):
                parts.append(f"Fecha: {item['at']}")
            if item.get("detail"):
                parts.append(f"Detalle: {item['detail']}")
            scope = data.get("provider_egress_scope")
            if scope:
                parts.append(f"Alcance del egreso a proveedores: {scope}")
            return "\n".join(parts)
        if category_id == "bloqueos":
            locks = [lock for lock in (data.get("locks") or []) if isinstance(lock, dict)]
            if not 0 <= index < len(locks):
                return ""
            lock = locks[index]
            parts = [
                f"{lock.get('target', '')}",
                f"Modo: {lock.get('mode', '')} · Estado: {lock.get('state', '')}"
                + (" · expirado" if lock.get("expired") else ""),
            ]
            if lock.get("owner_job_id"):
                parts.append(f"Dueno: {lock['owner_job_id']}")
            if lock.get("expires_at"):
                parts.append(f"Vence: {lock['expires_at']}")
            return "\n".join(parts)
        # metricas: el detalle ya vive en la propia fila.
        return ""

    # -- estados ---------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool = False, ok: bool = False) -> None:
        status = self.query_one("#activity-status", Static)
        status.update(terminal_literal(text))
        status.set_class(error, "activity-error")
        status.set_class(ok, "activity-ok")
        status.display = bool(text)

    def _table_state(self, text: str, *, error: bool = False) -> None:
        widget = self.query_one("#activity-table-state", Static)
        widget.update(terminal_literal(text))
        widget.set_class(error, "activity-error")
        widget.display = bool(text)


def _register_palette_command() -> None:
    """Destino de paleta: abrir Actividad desde Ctrl+K."""
    from nexo.terminal.palette import registrar_comando

    registrar_comando("abrir-actividad", "Actividad", "Abrir Actividad", lambda app: app.shell.select("activity"))


_register_palette_command()
