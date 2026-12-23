"""Grafo de codigo S15: listas de texto paginadas, consulta inerte y rebuild gobernado.

Pantalla dedicada (modal) abierta desde la paleta. Todas las operaciones viajan
por el bridge con los mismos requests que Desktop; ninguna respuesta se pinta
como markup y los nombres de nodo son texto inerte. El listado nunca dibuja el
grafo completo: pagina el snapshot y cada subgrafo esta acotado por el backend.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Button, Input, ListItem, ListView, Static

from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.theme.styles import _FACE_THEME as _T
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp

#: Tope del snapshot (mismo limite que valida el handler) y pagina del listado.
SNAPSHOT_CAP = 2000
PAGE_SIZE = 50
#: La reconstruccion relee el inventario completo: mismo orden de magnitud que
#: el timeout de Desktop (120 s), rearmado por fase para no caducar a medias.
REQUEST_TIMEOUT = 30.0
REBUILD_TIMEOUT = 120.0

_REBUILD_RESPONSES = ("graph.progress", "graph.snapshot", "busy")

_PANES = (
    ("nodes", "Nodos"),
    ("relations", "Relaciones"),
    ("impact", "Impacto"),
    ("ask", "Preguntar"),
)
_PANE_LABELS = dict(_PANES)

_NODE_FIELDS = (
    ("path", "Ruta"),
    ("name", "Nombre"),
    ("kind", "Tipo"),
    ("lineno", "Linea"),
    ("riskScore", "Riesgo"),
    ("testCoverage", "Cobertura"),
    ("loc", "Lineas"),
    ("locCeiling", "Techo"),
    ("community", "Comunidad"),
    ("description", "Descripcion"),
)

_IMPACT_GROUPS = (
    ("changed_paths", "Cambiados", None),
    ("direct_dependents", "Dependen directamente", "direct_dependents_count"),
    ("transitive_risk", "Riesgo transitivo", "transitive_risk_count"),
    ("affected_tests", "Tests afectados", "affected_tests_count"),
)

_SCREEN_CSS = f"""
#gr-frame {{ height: 1fr; background: {_T.bg}; }}
#gr-title {{ height: 1; color: {_T.text}; text-style: bold; }}
#gr-status {{ height: 1; color: {_T.muted}; }}
#gr-status.gr-warn {{ color: {_T.warn}; }}
#gr-status.gr-bad {{ color: {_T.bad}; }}
#gr-status.gr-ok {{ color: {_T.ok}; }}
#gr-columns {{ height: 1fr; }}
#gr-rail {{ width: 22; background: {_T.panel}; padding: 0; }}
#gr-rail Button {{ height: 1; min-height: 1; width: 1fr; border: none; padding: 0 1; margin: 0 0 1 0;
    background: {_T.panel3}; color: {_T.text}; text-align: left; }}
#gr-rail Button.selected {{ background: {_T.accw}; color: {_T.accent}; text-style: bold; }}
#gr-rail Button:focus {{ background: {_T.accw}; color: {_T.accent}; text-style: bold; }}
#gr-rail Button:disabled {{ opacity: 1; color: {_T.muted}; }}
#gr-work {{ width: 1fr; background: {_T.main}; }}
#gr-list-label {{ height: 1; color: {_T.muted}; }}
#gr-list {{ height: 11; background: {_T.main}; border: none; padding: 0; }}
#gr-list ListItem {{ height: 1; background: {_T.main}; }}
#gr-list ListItem Static {{ height: 1; width: 1fr; background: {_T.main}; color: {_T.text}; }}
#gr-list:focus ListItem.-highlight {{ background: {_T.accw}; }}
#gr-list:focus ListItem.-highlight Static {{ background: {_T.accw}; color: {_T.accent}; text-style: bold; }}
#gr-detail-scroll {{ height: 1fr; background: {_T.main}; }}
#gr-detail-title {{ height: 1; color: {_T.text}; text-style: bold; }}
#gr-detail {{ color: {_T.text}; }}
#gr-ask {{ height: auto; background: {_T.panel}; border-top: solid {_T.line}; padding: 0 1; }}
#gr-ask-heading {{ height: 1; color: {_T.muted}; text-style: bold; }}
#gr-ask-input {{ height: 3; }}
#gr-answer-scroll {{ height: auto; max-height: 10; }}
#gr-answer-meta {{ color: {_T.dim}; }}
#gr-answer {{ margin: 0; }}
#gr-actions {{ height: 1; }}
#gr-actions Button {{
    height: 1; min-height: 1; width: auto; min-width: 5; border: none; padding: 0 1;
    background: {_T.panel3}; color: {_T.text};
}}
#gr-actions Button:disabled {{ opacity: 1; color: {_T.muted}; }}
#gr-actions Button:focus {{ background: {_T.accent}; color: {_T.bg}; text-style: bold; }}
#gr-footer {{ height: 1; color: {_T.muted}; }}
/* El DEFAULT_CSS de la pantalla no ve las variables de la app: los anchos
   responsivos se gobiernan con clases propias desde on_resize. */
#gr-frame.gr-compact #gr-rail {{ width: 13; }}
#gr-frame.gr-narrow #gr-list {{ height: 7; }}
#gr-frame.gr-narrow #gr-answer-scroll {{ max-height: 5; }}
/* En estrecho el area de consulta solo ocupa filas cuando es el panel activo. */
#gr-frame.gr-narrow #gr-ask {{ display: none; }}
#gr-frame.gr-narrow #gr-work.with-ask #gr-ask {{ display: block; }}
#gr-frame.gr-narrow #gr-work.with-ask #gr-list {{ display: none; }}
#gr-frame.gr-narrow #gr-work.with-ask #gr-detail-scroll {{ display: none; }}
"""


def node_label(node: dict[str, Any]) -> str:
    """Etiqueta corta e inerte para una fila de nodo."""
    path = str(node.get("path") or "")
    name = str(node.get("name") or "")
    if path and name and name not in {path, path.rsplit("/", 1)[-1].removesuffix(".py")}:
        return f"{path}::{name}"
    return str(path or name or node.get("id") or "?")


def node_detail_text(node: dict[str, Any], communities: dict[str, str]) -> str:
    """Campos del nodo como texto plano; los valores del bridge nunca son markup."""
    lines = []
    for key, label in _NODE_FIELDS:
        if key == "community":
            community = str(node.get("community") or "")
            value = communities.get(community, community) if community else None
        else:
            value = node.get(key)
        if value is None or value == "":
            continue
        lines.append(f"{label}: {str(value)}")
    lines.append("Id: " + str(node.get("id") or "?"))
    return terminal_literal("\n".join(lines))


def impact_report_text(impact: dict[str, Any]) -> str:
    """Informe de impacto en listas agrupadas, acotadas por el propio bridge."""
    lines = ["Riesgo: " + str(impact.get("risk_level") or "sin dato")]
    for key, label, count_key in _IMPACT_GROUPS:
        items = [str(item) for item in impact.get(key, []) if str(item).strip()]
        header = f"{label} ({len(items)})"
        total = impact.get(count_key) if count_key else None
        if isinstance(total, int) and total > len(items):
            header += f" de {total}"
        lines.append(header)
        if items:
            lines.extend("  " + item for item in items)
        else:
            lines.append("  (sin entradas)")
    if impact.get("recommendation"):
        lines.append("Recomendacion: " + str(impact["recommendation"]))
    if impact.get("truncated"):
        lines.append("Informe truncado por el limite del indice")
    return terminal_literal("\n".join(lines))


class GraphScreen(ModalScreen[None]):
    """Vista textual del grafo: nodos, relaciones, impacto y pregunta."""

    DEFAULT_CSS = _SCREEN_CSS
    BINDINGS = [
        Binding("escape", "close_screen", "Volver"),
        Binding("i", "impact_selected", "Impacto"),
        Binding("r", "refresh", "Refrescar"),
        Binding("ctrl+p", "prev_page", "Pagina anterior"),
        Binding("ctrl+n", "next_page", "Pagina siguiente"),
    ]

    def __init__(self, app_ref: TerminalFaceApp) -> None:
        super().__init__()
        self._app = app_ref
        self._scope = self._current_scope()
        self._closing = False
        self._dialog = False
        self._pane = "nodes"
        self._page = 0
        self._snapshot: dict[str, Any] = {}
        self._graph_nodes: list[dict[str, Any]] = []
        self._communities: dict[str, str] = {}
        self._pending: dict[str, str] = {}
        self._rebuilding = False
        self._selected: dict[str, Any] | None = None
        self._subgraph: dict[str, Any] | None = None
        self._impact: dict[str, Any] | None = None
        self._impact_path: str = ""
        self._answer: dict[str, Any] | None = None
        self._scope_timer: Timer | None = None

    # -- ciclo de vida ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="gr-frame"):
            yield Static("Grafo de codigo", id="gr-title", markup=False)
            yield Static("Cargando indice...", id="gr-status", markup=False)
            with Horizontal(id="gr-columns"):
                with Vertical(id="gr-rail"):
                    for index, (pane, label) in enumerate(_PANES):
                        yield Button(
                            label,
                            id=f"gr-nav-{pane}",
                            classes="gr-rail-btn selected" if index == 0 else "gr-rail-btn",
                        )
                    yield Button("Volver a Ajustes", id="gr-back", classes="gr-rail-btn")
                with Vertical(id="gr-work"):
                    yield Static("Nodos", id="gr-list-label", markup=False)
                    yield ListView(id="gr-list")
                    with VerticalScroll(id="gr-detail-scroll", can_focus=True):
                        yield Static("Selecciona un nodo", id="gr-detail-title", markup=False)
                        yield Static("Sin elementos todavia", id="gr-detail", markup=False)
                    with Vertical(id="gr-ask"):
                        yield Static("PREGUNTAR", id="gr-ask-heading", markup=False)
                        yield Input(placeholder="¿Que usa este proyecto? (Enter envia)", id="gr-ask-input")
                        with VerticalScroll(id="gr-answer-scroll", can_focus=True):
                            yield Static("", id="gr-answer-meta", markup=False)
                            yield MarkdownMessage("", id="gr-answer")
            with Horizontal(id="gr-actions"):
                yield Button("Refrescar", id="gr-refresh")
                yield Button("Reconstruir...", id="gr-rebuild")
                yield Button("Anterior", id="gr-prev", disabled=True)
                yield Button("Siguiente", id="gr-next", disabled=True)
                yield Button("Cancelar espera", id="gr-cancel", disabled=True)
            yield Static(
                "Esc Volver · Tab Riel/Lista/Consulta · Enter Relaciones o enviar · i Impacto · Ctrl+P/N Pagina",
                id="gr-footer",
                markup=False,
            )

    def on_mount(self) -> None:
        self._apply_responsive()
        self._update_actions()
        if not self._scope:
            self._set_status("Bridge no conectado; no se puede consultar el grafo.", bad=True)
            self._update_actions()
            return
        self._scope_timer = self.set_interval(0.25, self._scope_current)
        self._begin_when_ready()

    def _begin_when_ready(self, attempt: int = 0) -> None:
        """Espera a que el shell fije su conversacion activa antes de encolar.

        El host inicializa ``shell.scope`` con el primer evento que procesa; un
        request anterior a esa inicializacion se retira sin callback cuando el
        shell la fija (mismo caso que CatalogSection en S14). Reintento ligero.
        """
        if self._closing or not self._scope:
            return
        if self._app.shell.scope == self._scope:
            self._load_snapshot()
            return
        if attempt >= 80:
            self._set_status("El host no termino de inicializar la conversacion; vuelve a abrir el grafo.", bad=True)
            return
        self.set_timer(0.25, lambda: self._begin_when_ready(attempt + 1))

    def on_unmount(self) -> None:
        self._closing = True
        if self._scope_timer is not None:
            self._scope_timer.stop()
        self._retire_pending()

    def on_resize(self, _event: events.Resize) -> None:
        self._apply_responsive()

    def _apply_responsive(self) -> None:
        try:
            frame = self.query_one("#gr-frame", Vertical)
        except Exception:  # noqa: BLE001 - durante el montaje aun no existe
            return
        width = self.app.size.width
        frame.set_class(width < 100, "gr-compact")
        frame.set_class(width < 84, "gr-narrow")
        frame.query_one("#gr-back", Button).label = "Volver" if width < 100 else "Volver a Ajustes"
        for button_id, compact, full in (
            ("gr-rebuild", "Rehacer...", "Reconstruir..."),
            ("gr-prev", "Ant.", "Anterior"),
            ("gr-next", "Sig.", "Siguiente"),
            ("gr-cancel", "Cancelar", "Cancelar espera"),
        ):
            frame.query_one(f"#{button_id}", Button).label = compact if width < 84 else full
        frame.query_one("#gr-footer", Static).update(
            "Esc Volver · Tab Mover · Enter Abrir · i Impacto"
            if width < 84
            else "Esc Volver · Tab Riel/Lista/Consulta · Enter Relaciones o enviar · i Impacto · Ctrl+P/N Pagina"
        )

    # -- alcance y estado ------------------------------------------------------

    def _current_scope(self) -> str:
        bridge = getattr(self._app, "_bridge", None)
        if bridge is None:
            return ""
        try:
            return str(bridge.active_conversation_id)
        except Exception:  # noqa: BLE001 - bridge aun arrancando
            return ""

    def _scope_current(self) -> bool:
        if self._closing or not self._scope:
            return False
        current = self._current_scope()
        if not current or current != self._scope:
            self._scope = ""
            self._retire_pending()
            self._snapshot = {}
            self._graph_nodes = []
            self._communities = {}
            self._selected = None
            self._subgraph = None
            self._impact = None
            self._impact_path = ""
            self._answer = None
            self.query_one("#gr-answer", MarkdownMessage).update_text("")
            self.query_one("#gr-answer-meta", Static).update("")
            self._paint_pane()
            self._set_status("La conversacion activa cambio; cierra y vuelve a abrir el grafo.", bad=True)
            return False
        return True

    def _set_status(self, text: str, *, warn: bool = False, bad: bool = False, ok: bool = False) -> None:
        widget = self.query_one("#gr-status", Static)
        widget.update(terminal_literal(text))
        widget.set_classes("gr-warn" if warn else "gr-bad" if bad else "gr-ok" if ok else "")

    def _retire_pending(self) -> None:
        hub = self._app.shell.requests
        for request_id in list(self._pending):
            hub.retire(request_id)
        self._pending.clear()
        self._rebuilding = False
        self._update_actions()

    def _update_actions(self) -> None:
        if self._closing:
            return
        blocked = bool(self._pending) or self._dialog or not self._scope or self._app.shell.scope != self._scope
        available = self._snapshot.get("available") is True
        for pane, _label in _PANES:
            self.query_one(f"#gr-nav-{pane}", Button).disabled = blocked or (pane != "nodes" and not available)
        self.query_one("#gr-ask-input", Input).disabled = blocked or not available
        for button_id in ("gr-refresh", "gr-rebuild"):
            self.query_one(f"#{button_id}", Button).disabled = blocked
        total = len(self._pane_rows())
        last = max(0, (total - 1) // PAGE_SIZE)
        self.query_one("#gr-prev", Button).disabled = blocked or self._page <= 0
        self.query_one("#gr-next", Button).disabled = blocked or self._page >= last
        self.query_one("#gr-cancel", Button).disabled = not self._pending

    # -- envio de requests -----------------------------------------------------

    def _submit(
        self,
        enqueue: Callable[[], str],
        responses: tuple[str, ...],
        kind: str,
        callback: Callable[[dict[str, Any]], None],
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        """Correlaciona una respuesta terminal; progress se rearma por fase.

        Cada llamador construye su ``send`` con el tipo como literal: el
        detector de paridad exige tipos resolubles en el punto de envio.
        """
        if not self._scope_current():
            return

        def done(event: dict[str, Any]) -> None:
            if event.get("type") in {"busy", "error"}:
                self._pending.pop(str(event.get("id", "")), None)
                if kind == "rebuild":
                    self._rebuilding = False
            # El bridge es in-process: la respuesta puede llegar dentro del propio
            # montaje, cuando is_mounted aun es False; on_unmount fija _closing.
            if self._closing or not self._scope_current():
                return
            if event.get("type") == "busy":
                self._set_status("La conversacion esta ocupada; intentalo al terminar el turno.", warn=True)
                self._update_actions()
                return
            if event.get("type") == "error":
                self._set_status(str(event.get("message", "Error del bridge")), bad=True)
                self._update_actions()
                return
            callback(event)
            self._update_actions()

        try:
            request_id = self._app.shell.requests.submit(enqueue, done, responses=responses, timeout=timeout)
        except (RuntimeError, AttributeError) as exc:
            self._set_status(f"Bridge no disponible: {exc}", bad=True)
            self._update_actions()
            return
        self._pending[request_id] = kind
        self._update_actions()

    def _load_snapshot(self) -> None:
        if not self._scope_current():
            return
        scope = self._scope
        self._set_status("Cargando indice del grafo...")
        self._submit(
            lambda: self._app._bridge.send("graph.get", conversation_id=scope, max_nodes=SNAPSHOT_CAP),
            ("graph.snapshot",),
            "get",
            self._snapshot_arrived,
        )

    def _snapshot_arrived(self, event: dict[str, Any]) -> None:
        self._pending.pop(str(event.get("id", "")), None)
        snapshot = event.get("snapshot")
        if not isinstance(snapshot, dict):
            self._set_status("Respuesta del grafo invalida", bad=True)
            return
        self._snapshot = snapshot
        self._graph_nodes = [dict(node) for node in snapshot.get("nodes", []) if isinstance(node, dict)]
        self._communities = {
            str(item.get("id")): str(item.get("title") or item.get("id"))
            for item in snapshot.get("communities", [])
            if isinstance(item, dict)
        }
        self._page = 0
        if snapshot.get("available") is not True:
            self._set_status("Indice sin datos: " + str(snapshot.get("reason") or "grafo no disponible"), warn=True)
        elif not self._graph_nodes:
            self._set_status("Indice vacio: 0 nodos en el proyecto", warn=True)
        else:
            summary = (
                f"{snapshot.get('node_count', len(self._graph_nodes))} nodos · "
                f"{snapshot.get('edge_count', 0)} relaciones"
            )
            if self._communities:
                summary += f" · {len(self._communities)} comunidades"
            if snapshot.get("truncated"):
                summary += " · recorte por tamano"
            self._set_status(summary, ok=True)
        self._paint_pane()

    def _open_relations(self, node: dict[str, Any]) -> None:
        """Vecinos del nodo elegido: el subgrafo vive acotado en el backend."""
        root = str(node.get("id") or node.get("path") or "").strip()
        if not root:
            self._set_status("El nodo elegido no tiene identificador para consultar relaciones", bad=True)
            return
        self._selected = node
        self._select_pane("relations")
        self._subgraph = None
        self._set_status("Consultando relaciones de " + node_label(node) + "...")
        self._paint_pane()
        scope = self._scope
        self._submit(
            lambda: self._app._bridge.send("graph.subgraph", conversation_id=scope, root=root, max_nodes=50),
            ("graph.subgraph.result",),
            "subgraph",
            self._subgraph_arrived,
        )

    def _subgraph_arrived(self, event: dict[str, Any]) -> None:
        self._pending.pop(str(event.get("id", "")), None)
        subgraph = event.get("subgraph")
        if not isinstance(subgraph, dict):
            self._set_status("Respuesta de relaciones invalida", bad=True)
            return
        self._subgraph = subgraph
        if subgraph.get("ready") is not True:
            self._set_status(
                "Relaciones no disponibles: " + str(subgraph.get("reason") or subgraph.get("error") or "sin detalle"),
                warn=True,
            )
        else:
            nodes = [dict(node) for node in subgraph.get("nodes", []) if isinstance(node, dict)]
            note = " · recortado" if subgraph.get("truncated") else ""
            self._set_status(f"Subgrafo de {subgraph.get('root')}: {len(nodes)} nodos{note}", ok=True)
        self._page = 0
        self._paint_pane()

    def _impact_selected(self, node: dict[str, Any] | None = None) -> None:
        target = node if isinstance(node, dict) else self._selected_node()
        if not isinstance(target, dict):
            self._set_status("Selecciona un nodo para consultar su impacto", warn=True)
            return
        path = str(target.get("path") or "").strip()
        if not path:
            self._set_status("El nodo elegido no tiene ruta para consultar impacto", warn=True)
            return
        self._selected = target
        self._select_pane("impact")
        self._impact = None
        self._impact_path = path
        self._set_status("Consultando impacto de " + path + "...")
        self._paint_pane()
        scope = self._scope
        self._submit(
            lambda: self._app._bridge.send("graph.impact", conversation_id=scope, paths=[path]),
            ("graph.impact.result",),
            "impact",
            self._impact_arrived,
        )

    def _impact_arrived(self, event: dict[str, Any]) -> None:
        self._pending.pop(str(event.get("id", "")), None)
        payload = event.get("impact")
        if not isinstance(payload, dict):
            self._set_status("Respuesta de impacto invalida", bad=True)
            return
        self._impact = payload
        if payload.get("ready") is not True:
            self._set_status(
                "Impacto no disponible: " + str(payload.get("reason") or payload.get("error") or "sin detalle"),
                warn=True,
            )
        else:
            report = payload.get("impact")
            if isinstance(report, dict):
                self._set_status(
                    "Impacto de "
                    + self._impact_path
                    + f" · dependen {report.get('direct_dependents_count', 0)}"
                    + f" · tests {report.get('affected_tests_count', 0)}",
                    ok=True,
                )
            else:
                self._set_status("Impacto sin informe", warn=True)
        self._page = 0
        self._paint_pane()

    def _ask(self, question: str) -> None:
        text = question.strip()
        if not text or len(text) > 2000:
            self._set_status("Escribe una pregunta de hasta 2000 caracteres", warn=True)
            return
        if not self._scope_current():
            return
        selected = self._selected_node() if self._pane in {"nodes", "relations"} else self._selected
        selected_id = str(selected.get("id") or "") if isinstance(selected, dict) else ""
        scope = self._scope
        fields: dict[str, Any] = {"question": text}
        if selected_id:
            fields["selected_id"] = selected_id
        self._set_status("Preguntando al grafo...")
        self._submit(
            lambda: self._app._bridge.send("graph.ask", conversation_id=scope, **fields),
            ("graph.answer",),
            "ask",
            self._answer_arrived,
        )

    def _answer_arrived(self, event: dict[str, Any]) -> None:
        self._pending.pop(str(event.get("id", "")), None)
        answer = event.get("answer")
        if not isinstance(answer, dict):
            self._set_status("Respuesta de la consulta invalida", bad=True)
            return
        self._answer = answer
        self._select_pane("ask")
        meta = str(answer.get("kind") or "sin tipo")
        if answer.get("usesModel") is False:
            meta += " · respuesta estructural, sin modelo"
        if answer.get("truncated"):
            meta += " · recortada"
        node_ids = [str(item) for item in answer.get("nodeIds", [])][:20]
        if node_ids:
            meta += " · nodos: " + ", ".join(node_ids)
        self.query_one("#gr-answer-meta", Static).update(terminal_literal(meta))
        self.query_one("#gr-answer", MarkdownMessage).update_text(str(answer.get("text") or ""))
        self._set_status("Consulta respondida", ok=True)
        self._paint_pane()

    # -- reconstruccion gobernada ------------------------------------------------

    def _rebuild_pressed(self) -> None:
        if self._pending or self._dialog or self._closing or not self._scope:
            return
        if not self._scope_current():
            return
        scope = self._scope
        self._dialog = True
        self._update_actions()

        def confirmed(accepted: bool | None) -> None:
            self._dialog = False
            if accepted is True and not self._closing and scope == self._current_scope() and not self._pending:
                self._send_rebuild()
            self._update_actions()

        self._app.push_screen(
            ConfirmActionModal(
                "Reconstruir grafo",
                "Se relee el inventario del proyecto y se reconstruye el indice; puede tardar. "
                "El grafo actual se sustituye al terminar.",
            ),
            confirmed,
        )

    def _send_rebuild(self) -> None:
        scope = self._scope
        self._rebuilding = True
        self._set_status("Reconstruyendo el grafo... (puede tardar)")
        self._submit(
            lambda: self._app._bridge.send("graph.rebuild", conversation_id=scope, max_nodes=SNAPSHOT_CAP),
            _REBUILD_RESPONSES,
            "rebuild",
            lambda event: self._rebuild_event(event, scope),
            timeout=REBUILD_TIMEOUT,
        )

    def _rebuild_event(self, event: dict[str, Any], scope: str) -> None:
        """Progreso por fases: cada evento rearma la espera del mismo request."""
        if event.get("type") == "graph.progress":
            phase = str(event.get("phase") or "")
            if phase == "started":
                self._set_status("Releyendo inventario y reconstruyendo nodos...")
            elif phase == "completed":
                self._set_status("Construccion terminada; preparando el indice...")
            request_id = str(event.get("id") or "")
            if request_id in self._pending and not self._closing and scope == self._current_scope():
                self._rearm(request_id, scope)
            return
        self._rebuilding = False
        self._snapshot_arrived(event)

    def _rearm(self, request_id: str, scope: str) -> None:
        """Vuelve a esperar la siguiente fase sin enviar un request nuevo."""
        hub = self._app.shell.requests
        self._submit(
            lambda: request_id,
            _REBUILD_RESPONSES,
            "rebuild",
            lambda event: self._rebuild_event(event, scope),
            timeout=REBUILD_TIMEOUT,
        )
        # La espera de este id vuelve a estar viva: sacarlo de la ventana de
        # descarte del host para que las fases siguientes lleguen al pendiente.
        if request_id in hub.retired_ids:
            hub.retired_ids.remove(request_id)

    def _cancel_pending(self) -> None:
        if not self._pending:
            return
        was_rebuild = self._rebuilding
        self._retire_pending()
        if was_rebuild:
            self._set_status(
                "Reconstruccion cancelada en la vista: se descarta el resultado si llega; "
                "el bridge puede seguir trabajando en segundo plano.",
                warn=True,
            )
        else:
            self._set_status("Consulta cancelada; el resultado tardio se descarta.", warn=True)

    # -- pintado ---------------------------------------------------------------

    def _pane_rows(self) -> list[dict[str, Any]]:
        """Filas del panel activo; NUNCA el grafo completo, solo la pagina."""
        if self._pane == "nodes":
            return self._graph_nodes
        if self._pane == "relations":
            payload = self._subgraph or {}
            return [dict(node) for node in payload.get("nodes", []) if isinstance(node, dict)]
        if self._pane == "impact":
            report = (self._impact or {}).get("impact")
            if not isinstance(report, dict):
                return []
            return [
                {"path": str(item), "kind": label, "id": str(item)}
                for key, label, _count in _IMPACT_GROUPS
                for item in report.get(key, [])
                if str(item).strip()
            ]
        return []

    def _paint_pane(self) -> None:
        rows = self._pane_rows()
        total = len(rows)
        last = max(0, (total - 1) // PAGE_SIZE)
        self._page = min(self._page, last)
        start = self._page * PAGE_SIZE
        visible = rows[start : start + PAGE_SIZE]
        label = _PANE_LABELS.get(self._pane, self._pane)
        if self._pane == "nodes" and self._snapshot:
            label += " · proyecto " + ("truncado" if self._snapshot.get("truncated") else "completo")
        if total:
            label += f" · {start + 1}-{start + len(visible)} de {total}"
        self.query_one("#gr-list-label", Static).update(terminal_literal(label))
        view = self.query_one("#gr-list", ListView)
        view.clear()
        if self._pane == "impact":
            view.extend(
                ListItem(Static(terminal_literal(f"{row['kind']}: {row['path']}"), markup=False)) for row in visible
            )
        elif self._pane == "relations" and self._subgraph is not None:
            root_id = str(self._subgraph.get("root") or "")
            view.extend(
                ListItem(
                    Static(
                        terminal_literal(("▸ " if str(row.get("id")) == root_id else "  ") + node_label(row)),
                        markup=False,
                    )
                )
                for row in visible
            )
        else:
            view.extend(ListItem(Static(terminal_literal(node_label(row)), markup=False)) for row in visible)
        view.index = 0 if visible else None
        self._paint_detail()
        self._update_actions()
        self._refresh_ask_placeholder()

    def _node_at_index(self) -> dict[str, Any] | None:
        view = self.query_one("#gr-list", ListView)
        index = view.index
        if index is None:
            return None
        rows = self._pane_rows()
        position = self._page * PAGE_SIZE + index
        return rows[position] if 0 <= position < len(rows) else None

    def _selected_node(self) -> dict[str, Any] | None:
        return self._node_at_index() or self._selected

    def _paint_detail(self) -> None:
        title = self.query_one("#gr-detail-title", Static)
        body = self.query_one("#gr-detail", Static)
        if self._pane == "nodes":
            node = self._node_at_index()
            if isinstance(node, dict):
                title.update(terminal_literal("Detalle · " + node_label(node)))
                body.update(node_detail_text(node, self._communities))
                self._selected = node
            else:
                title.update(terminal_literal("Detalle"))
                body.update(
                    terminal_literal(
                        "Sin nodos; el indice esta vacio o no disponible.\nRefresca o reconstruye el grafo."
                    )
                )
        elif self._pane == "relations":
            title.update(terminal_literal("Relaciones del nodo elegido"))
            if self._subgraph is None:
                body.update(terminal_literal("Enter sobre un nodo de Nodos carga sus relaciones (subgrafo acotado)."))
            elif self._subgraph.get("ready") is not True:
                body.update(
                    terminal_literal(
                        "Relaciones no disponibles: "
                        + str(self._subgraph.get("reason") or self._subgraph.get("error") or "sin detalle")
                    )
                )
            else:
                edges = [dict(edge) for edge in self._subgraph.get("edges", []) if isinstance(edge, dict)]
                lines = ["Aristas del subgrafo (" + str(len(edges)) + "):"]
                lines.extend(
                    f"  {edge.get('src')} -> {edge.get('dst')} · {edge.get('kind')}" for edge in edges[:PAGE_SIZE]
                )
                if len(edges) > PAGE_SIZE:
                    lines.append(f"  ... y {len(edges) - PAGE_SIZE} mas")
                body.update(terminal_literal("\n".join(lines)))
        elif self._pane == "impact":
            title.update(terminal_literal("Impacto · " + (self._impact_path or "sin nodo")))
            payload = self._impact
            if payload is None:
                body.update(terminal_literal("Pulsa i con un nodo seleccionado para consultar su impacto."))
            elif payload.get("ready") is not True:
                body.update(
                    terminal_literal(
                        "Impacto no disponible: " + str(payload.get("reason") or payload.get("error") or "sin detalle")
                    )
                )
            else:
                report = payload.get("impact")
                body.update(impact_report_text(report if isinstance(report, dict) else {}))
        else:
            title.update(terminal_literal("Preguntar al grafo"))
            if self._answer is None:
                body.update(
                    terminal_literal(
                        "Escribe una pregunta (rutas, simbolos, caminos, hubs o impacto);\n"
                        "la respuesta es estructural: no usa el modelo y se muestra inerte."
                    )
                )
            else:
                body.update(terminal_literal("Respuesta en el area PREGUNTAR (texto Markdown inerte)."))

    def _refresh_ask_placeholder(self) -> None:
        node = self._selected if isinstance(self._selected, dict) else None
        name = node_label(node) if node else "este proyecto"
        self.query_one("#gr-ask-input", Input).placeholder = f"¿Que usa {name}? (Enter envia)"

    def _select_pane(self, pane: str) -> None:
        self._pane = pane
        self._page = 0
        for name, _label in _PANES:
            self.query_one(f"#gr-nav-{name}", Button).set_class(name == pane, "selected")
        # En estrecho el area PREGUNTAR solo es visible como panel activo.
        self.query_one("#gr-work").set_class(pane == "ask", "with-ask")
        if pane == "ask":
            self.query_one("#gr-ask-input", Input).focus()
        else:
            self.query_one("#gr-list", ListView).focus()
        self._paint_pane()

    # -- eventos de widgets ------------------------------------------------------

    @on(Button.Pressed, "#gr-refresh")
    def refresh_pressed(self) -> None:
        if not self._pending and self._scope_current():
            self._load_snapshot()

    @on(Button.Pressed, "#gr-rebuild")
    def rebuild_pressed(self) -> None:
        self._rebuild_pressed()

    @on(Button.Pressed, "#gr-prev")
    def prev_pressed(self) -> None:
        self.action_prev_page()

    @on(Button.Pressed, "#gr-next")
    def next_pressed(self) -> None:
        self.action_next_page()

    @on(Button.Pressed, "#gr-cancel")
    def cancel_pressed(self) -> None:
        self._cancel_pending()

    @on(Button.Pressed, "#gr-back")
    def back_pressed(self) -> None:
        self.dismiss(None)
        self._app.call_after_refresh(lambda: self._app.shell.select("settings"))

    @on(Button.Pressed, "#gr-rail Button")
    def rail_pressed(self, event: Button.Pressed) -> None:
        pane = (event.button.id or "").removeprefix("gr-nav-")
        if pane in _PANE_LABELS and not self._pending:
            self._select_pane(pane)
            self._paint_pane()

    @on(ListView.Highlighted, "#gr-list")
    def list_highlighted(self, event: ListView.Highlighted) -> None:
        if event.list_view.index is not None:
            self._paint_detail()

    @on(ListView.Selected, "#gr-list")
    def list_selected(self, _event: ListView.Selected) -> None:
        node = self._selected_node()
        if not isinstance(node, dict):
            return
        if self._pane in {"nodes", "relations"} and not self._pending:
            self._open_relations(node)
        else:
            self.query_one("#gr-detail-scroll").focus()

    @on(Input.Submitted, "#gr-ask-input")
    def ask_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if self._pending or self._dialog:
            return
        question = event.value
        event.input.value = ""
        self._ask(question)

    # -- acciones de teclado -------------------------------------------------------

    def action_close_screen(self) -> None:
        if self._pending:
            self._cancel_pending()
            return
        self.dismiss(None)

    def action_impact_selected(self) -> None:
        if not self._pending:
            self._impact_selected()

    def action_refresh(self) -> None:
        if not self._pending and self._scope_current():
            self._load_snapshot()

    def action_prev_page(self) -> None:
        if self._page > 0 and not self._pending:
            self._page -= 1
            self._paint_pane()

    def action_next_page(self) -> None:
        rows = self._pane_rows()
        if self._page < max(0, (len(rows) - 1) // PAGE_SIZE) and not self._pending:
            self._page += 1
            self._paint_pane()


def open_graph(app: TerminalFaceApp) -> GraphScreen | None:
    """Abre la pantalla del grafo evitando duplicados si ya esta activa."""
    if isinstance(app.screen, GraphScreen):
        return app.screen
    screen = GraphScreen(app)
    app.push_screen(screen)
    return screen


def _register_palette_command() -> None:
    from nexo.terminal.palette import registrar_comando

    registrar_comando(
        "abrir-grafo",
        "Grafo de codigo",
        "Abrir pantalla Grafo (nodos, relaciones, impacto y consulta)",
        lambda app: open_graph(app),
    )


_register_palette_command()
