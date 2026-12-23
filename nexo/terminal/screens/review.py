"""Revision (seccion 4): cambios, puntos de restauracion y worktrees de la conversacion.

Cliente de ``review.get`` y ``review.worktree.remove`` (nexo/terminal/review_client
normaliza el evento). El diff de un punto se pinta inerte con el DiffView del kit;
el borrado de un worktree es destructivo: pide el plan al runtime, muestra el
comando y lo que se pierde, y solo ejecuta si el humano teclea el token exacto.
Ante estado desconocido (worktree con cambios no consultables) no se ofrece la
accion y se explica el motivo. Ver tui-preview-spec seccion 6.3 y §8.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, ListItem, ListView, Static

from nexo.terminal.review_client import (
    ReviewChange,
    ReviewData,
    ReviewRemovalPlan,
    ReviewRestorePlan,
    ReviewRestorePoint,
    ReviewWorktreeRow,
    removal_outcome_text,
    removal_plan_from_result,
    restore_outcome_text,
    restore_plan_from_event,
)
from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal.theme.styles import _FACE_THEME
from nexo.terminal.widgets.diff_view import DiffView
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from textual.timer import Timer

    from nexo.terminal.app import TerminalFaceApp

#: Segundos que espera la pantalla por un snapshot (Desktop usa 30) y por el borrado.
SNAPSHOT_TIMEOUT = 30.0
REMOVAL_TIMEOUT = 60.0
#: Debounce de refresco tras eventos que cambian git (turnos, runtime).
REFRESH_DEBOUNCE = 0.3

_GROUP_LETTERS = {"staged": "C", "unstaged": "M", "untracked": "?"}
_STYLE_STAGED = Style(color=_FACE_THEME.ok, bold=True)
_STYLE_UNSTAGED = Style(color=_FACE_THEME.warn, bold=True)
_STYLE_UNTRACKED = Style(color=_FACE_THEME.muted, bold=True)
_STYLE_COUNT_ADD = Style(color=_FACE_THEME.ok)
_STYLE_COUNT_DEL = Style(color=_FACE_THEME.bad)
_STYLE_CURRENT = Style(color=_FACE_THEME.accent)
_STYLE_DIM = Style(color=_FACE_THEME.muted)

_LIST_IDS = ("review-files", "review-points", "review-worktrees")

# Los estilos viven aqui (y no en theme/kit_styles.py) para no tocar archivos
# compartidos con otros carriles: se inyectan los MISMOS tokens del diseno
# (seccion 2 del spec) que _css_vars vuelca en la hoja de la app, resueltos
# al importar como el resto del tema.
_T = _FACE_THEME
_SECTION_CSS = f"""
#review-columns {{ height: 1fr; }}
#review-list {{ width: 44; min-width: 22; border-right: solid {_T.line}; }}
.review-group-title {{ height: 1; padding: 0 1; color: {_T.muted}; text-style: bold; }}
.review-group-state {{ height: auto; padding: 0 1; color: {_T.dim}; }}
.review-group-state.review-error {{ color: {_T.bad}; }}
#review-list ListView {{
    background: {_T.main}; border: none; height: 1fr; padding: 0; scrollbar-size-vertical: 1;
}}
#review-list ListView:focus {{ background-tint: transparent 0%; }}
#review-list ListItem {{ background: transparent; width: 1fr; height: auto; overflow: hidden hidden; }}
.review-row {{ background: {_T.main}; color: {_T.text}; width: 1fr; height: auto; padding: 0 1; }}
#review-list ListItem.-hovered .review-row {{ background: {_T.panel2}; }}
#review-list ListItem.-highlight .review-row {{ background: {_T.panel3}; color: {_T.text}; }}
#review-list ListView:focus ListItem.-highlight .review-row {{ background: {_T.accw}; color: {_T.accent}; text-style: bold; }}
#review-detail {{ width: 1fr; }}
#review-status {{ height: auto; min-height: 1; padding: 0 1; color: {_T.muted}; }}
#review-status.review-error {{ color: {_T.bad}; }}
#review-status.review-ok {{ color: {_T.ok}; }}
#review-detail-title {{ height: auto; padding: 0 1; color: {_T.text}; text-style: bold; }}
#review-detail-meta {{ height: auto; padding: 0 1; color: {_T.muted}; }}
#review-detail-body {{ height: 1fr; padding: 0 1; }}
#review-detail-body DiffView {{ height: auto; }}
#review-detail-note {{ height: auto; padding: 1 0 0 0; color: {_T.dim}; }}
#review-detail-actions {{ height: 3; padding: 0 1; }}
#review-detail-actions Button {{ margin: 0 1 0 0; }}
Screen #review-columns {{ height: 1fr; }}
/* El DEFAULT_CSS de un widget no alcanza a ancestros (p. ej. #root): la
   anchura responsiva se gobierna con clases propias desde on_resize. */
.review-compact #review-list {{ width: 36; }}
.review-narrow #review-list {{
    width: 1fr; border-right: none; border-bottom: solid {_T.line}; height: auto; max-height: 40%;
}}
.review-narrow #review-list ListView {{ height: auto; max-height: 8; }}
"""

_MODAL_CSS = f"""
#review-remove-box {{
    width: 72; max-width: 90%; height: auto; border: round {_T.bad};
    background: {_T.panel}; color: {_T.text}; padding: 1 2;
}}
#review-remove-title {{ color: {_T.bad}; text-style: bold; padding: 0 0 1 0; }}
#review-remove-consequence {{ color: {_T.text}; }}
#review-remove-command {{ color: {_T.muted}; }}
#review-remove-token {{ color: {_T.warn}; text-style: bold; padding: 1 0; }}
#review-remove-error {{ color: {_T.bad}; }}
#review-remove-hint {{ color: {_T.dim}; }}
#review-restore-box {{
    width: 72; max-width: 90%; height: auto; border: round {_T.warn};
    background: {_T.panel}; color: {_T.text}; padding: 1 2;
}}
#review-restore-title {{ color: {_T.warn}; text-style: bold; padding: 0 0 1 0; }}
#review-restore-consequence {{ color: {_T.text}; }}
#review-restore-drift {{ color: {_T.bad}; padding: 1 0 0 0; }}
#review-restore-token {{ color: {_T.warn}; text-style: bold; padding: 1 0; }}
#review-restore-error {{ color: {_T.bad}; }}
#review-restore-hint {{ color: {_T.dim}; }}
"""


class WorktreeRemoveModal(ModalScreen[str]):
    """Confirmacion estricta del borrado: muestra el plan y exige el token tecleado.

    No autoinyecta el token: el humano lo teclea y el modal solo devuelve lo
    tecleado cuando coincide EXACTAMENTE (el bridge compara la cadena literal).
    Escape o token distinto devuelven "" y no se envia nada: el grant de un solo
    uso permanece intacto.
    """

    BINDINGS = [("escape", "cancel", "Cancelar")]

    DEFAULT_CSS = _MODAL_CSS

    def __init__(self, plan: ReviewRemovalPlan, *, changes: int | None) -> None:
        super().__init__()
        self._plan = plan
        self._changes = changes

    def compose(self) -> ComposeResult:
        consequence = (
            f"Se borrara {self._plan.name}\n{self._plan.path}\n"
            "Se perderan los cambios sin confirmar y las ramas sin fusionar del worktree."
        )
        if self._changes is not None:
            consequence += f"\nCambios actuales: {self._changes}."
        if self._plan.expires_at:
            consequence += f"\nLa aprobacion vence: {self._plan.expires_at}."
        with Vertical(id="review-remove-box"):
            yield Static("Borrar worktree", id="review-remove-title")
            yield Static(terminal_literal(consequence), id="review-remove-consequence", markup=False)
            yield Static(terminal_literal(self._plan.command), id="review-remove-command", markup=False)
            yield Static(
                terminal_literal(f"Teclea exactamente para confirmar:  {self._plan.confirmation_token}"),
                id="review-remove-token",
                markup=False,
            )
            yield Input(placeholder="Escribe el token...", id="review-remove-input")
            yield Static("", id="review-remove-error", markup=False)
            yield Static("Enter confirma · Escape cancela sin enviar nada", id="review-remove-hint", markup=False)

    def on_mount(self) -> None:
        # Los hijos del modal pueden montarse despues de su propio on_mount
        # (visto con el bridge real): el foco se difiere un ciclo.
        self.app.call_after_refresh(self._focus_input)

    def _focus_input(self) -> None:
        try:
            self.query_one("#review-remove-input", Input).focus()
        except Exception:  # noqa: BLE001 - el modal puede estar desmontandose
            return

    @on(Input.Submitted, "#review-remove-input")
    def _confirm(self, event: Input.Submitted) -> None:
        typed = event.value
        if typed == self._plan.confirmation_token:
            self.dismiss(typed)
            return
        self.query_one("#review-remove-error", Static).update("El token no coincide. No se envio nada.")

    def action_cancel(self) -> None:
        self.dismiss("")


class PatchRestoreModal(ModalScreen[str]):
    """Confirmacion estricta para restaurar un punto (R): nunca autocompleta token."""

    BINDINGS = [("escape", "cancel", "Cancelar")]

    DEFAULT_CSS = _MODAL_CSS

    def __init__(self, point: ReviewRestorePoint, plan: ReviewRestorePlan) -> None:
        super().__init__()
        self._point = point
        self._plan = plan

    def compose(self) -> ComposeResult:
        paths = ", ".join(self._point.changed_paths[:6]) or self._point.patch_id
        if len(self._point.changed_paths) > 6:
            paths += f" (+{len(self._point.changed_paths) - 6})"
        consequence = (
            f"Se restaurara el punto {self._point.patch_id} (riesgo {self._point.risk_class or 'FILE_WRITE'}).\n"
            f"Archivos afectados: {paths}."
        )
        drift_warning = ""
        if self._point.modified_externally_after_patch:
            drifted = ", ".join(self._point.drifted_paths[:6])
            drift_warning = (
                "ADVERTENCIA (modified_externally_after_patch): "
                f"archivos modificados externamente tras el parche: {drifted}"
            )
            if self._point.subsequent_writer:
                drift_warning += f" (escritor={self._point.subsequent_writer})"
        with Vertical(id="review-restore-box"):
            yield Static("Restaurar punto", id="review-restore-title")
            yield Static(terminal_literal(consequence), id="review-restore-consequence", markup=False)
            if drift_warning:
                yield Static(terminal_literal(drift_warning), id="review-restore-drift", markup=False)
            yield Static(
                terminal_literal(f"Teclea exactamente para confirmar:  {self._plan.confirmation_token}"),
                id="review-restore-token",
                markup=False,
            )
            yield Input(value="", placeholder="Escribe el token exacto...", id="review-restore-input")
            yield Static("", id="review-restore-error", markup=False)
            yield Static("Enter confirma · Escape cancela sin enviar nada", id="review-restore-hint", markup=False)

    def on_mount(self) -> None:
        self.app.call_after_refresh(self._focus_input)

    def _focus_input(self) -> None:
        try:
            self.query_one("#review-restore-input", Input).focus()
        except Exception:  # noqa: BLE001 - el modal puede estar desmontandose
            return

    @on(Input.Submitted, "#review-restore-input")
    def _confirm(self, event: Input.Submitted) -> None:
        typed = event.value
        if typed == self._plan.confirmation_token:
            self.dismiss(typed)
            return
        self.query_one("#review-restore-error", Static).update("El token no coincide. No se envio nada.")

    def action_cancel(self) -> None:
        self.dismiss("")


@registrar_pantalla
class ReviewSection(TerminalSection):
    """Cambios por grupo git, puntos de restauracion con su diff y worktrees."""

    section_id = "review"
    title = "Revision"
    navigation_number = 4
    shortcuts = "↑↓ Item · Tab Grupo · r Refrescar · R Restaurar punto · d Borrar worktree · Enter Diff completo · Ctrl+K Comandos"
    # mission.snapshot llega con el latido del panel (cada 2,5 s): restaura el
    # foco de la seccion cuando el on_show de la reentrada no llega a
    # dispararse (visto en Textual 5.3) y reintenta lo pendiente.
    event_types = (
        "review.*",
        "conversation.catalog",
        "runtime.status",
        "turn.end",
        "turn.details",
        "mission.snapshot",
    )

    BINDINGS = [
        Binding("tab", "cycle_group", "Grupo siguiente", show=False),
        Binding("shift+tab", "cycle_group_back", "Grupo anterior", show=False),
        Binding("r", "reload", "Refrescar"),
        Binding("R", "restore_point", "Restaurar punto"),
        Binding("d", "remove_worktree", "Borrar worktree"),
    ]

    # Los estilos viven aqui (y no en theme/kit_styles.py) para no tocar archivos
    # compartidos con otros carriles: se inyectan los MISMOS tokens del diseno
    # (seccion 2 del spec) que _css_vars vuelca en la hoja de la app, resueltos
    # al importar como el resto del tema.
    DEFAULT_CSS = _SECTION_CSS

    def __init__(self) -> None:
        super().__init__()
        self._data: ReviewData | None = None
        self._conversation = ""
        self._loading = False
        self._stale = True
        self._group = 0
        self._rebuilding = False
        self._removing = False
        self._restoring = False
        self._plan: ReviewRemovalPlan | None = None
        # Fila que pidio el borrado: el modal describe ESA fila aunque la
        # seleccion cambie mientras llega la respuesta del plan.
        self._plan_row: ReviewWorktreeRow | None = None
        self._restore_plan: ReviewRestorePlan | None = None
        self._restore_point_row: ReviewRestorePoint | None = None
        self._restoring_patch_id = ""
        self._refresh_timer: Timer | None = None
        # Aviso de la ultima accion (p. ej. borrado): sobrevive al refresco
        # automatico que sigue; la siguiente accion del usuario lo limpia.
        self._notice = ""
        self._notice_ok = False
        # Watchdog del snapshot: si el shell barre los pendientes en su primer
        # evento (transicion de scope del arranque), la respuesta correlacionada
        # llega ya retirada y ni el callback ni la expiracion disparan.
        self._snapshot_timer: Timer | None = None

    # -- composicion -----------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="review-columns"):
            with Vertical(id="review-list"):
                yield Static("CAMBIOS", classes="review-group-title", markup=False)
                yield ListView(id="review-files")
                yield Static("", id="review-files-state", classes="review-group-state", markup=False)
                yield Static("PUNTOS DE RESTAURACION", classes="review-group-title", markup=False)
                yield ListView(id="review-points")
                yield Static("", id="review-points-state", classes="review-group-state", markup=False)
                yield Static("WORKTREES", classes="review-group-title", markup=False)
                yield ListView(id="review-worktrees")
                yield Static("", id="review-worktrees-state", classes="review-group-state", markup=False)
            with Vertical(id="review-detail"):
                yield Static("", id="review-status", markup=False)
                yield Static("", id="review-detail-title", markup=False)
                yield Static("", id="review-detail-meta", markup=False)
                with VerticalScroll(id="review-detail-body"):
                    yield DiffView(id="review-detail-diff", max_lines=12)
                    yield Static("", id="review-detail-note", markup=False)
                with Horizontal(id="review-detail-actions"):
                    yield Button("Restaurar punto", id="review-restore-btn", variant="warning")
                    yield Button("Borrar worktree", id="review-remove-btn", variant="error")
                    yield Button("Refrescar", id="review-reload-btn")

    def on_mount(self) -> None:
        self.query_one("#review-restore-btn", Button).display = False
        self.query_one("#review-remove-btn", Button).display = False

    def on_resize(self, event: events.Resize) -> None:
        # Clases propias de anchura: DEFAULT_CSS no puede seleccionar ancestros
        # (#root), asi que la seccion gobierna su propia disposicion.
        width = event.size.width
        self.set_class(width < 120, "review-compact")
        self.set_class(width < 84, "review-narrow")

    def on_show(self) -> None:
        if self._stale or self._data is None:
            self._load()
        # El shell enfoca el boton de navegacion al seleccionar la seccion;
        # los atajos de Revision viven en la seccion, asi que el foco cae en
        # la lista activa un ciclo despues.
        self.app.call_after_refresh(self._focus_active_list)

    def _focus_active_list(self) -> None:
        try:
            if self._app.shell.active == self.section_id and len(self.app.screen_stack) == 1:
                self._active_list().focus()
        except Exception:  # noqa: BLE001 - durante el desmontaje el arbol puede faltar
            return

    def on_hide(self) -> None:
        # Al volver a la seccion el snapshot podria estar anticuado.
        self._stale = True
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None

    # -- carga -----------------------------------------------------------------

    @property
    def _app(self) -> TerminalFaceApp:
        return self.app  # type: ignore[return-value]

    def _load(self) -> None:
        if self._loading:
            # Ya hay un snapshot en vuelo: se re-pedira al llegar la respuesta.
            self._stale = True
            return
        bridge = self._app._bridge
        if bridge is None:
            self._group_state("review-files-state", "Sin bridge conectado", error=True)
            self._group_state("review-points-state", "Sin bridge conectado", error=True)
            self._group_state("review-worktrees-state", "Sin bridge conectado", error=True)
            return
        self._loading = True
        self._stale = False
        scope = str(bridge.active_conversation_id)
        if not self._notice:
            self._set_status("Consultando revision...")
        self._group_state("review-files-state", "Cargando...")
        self._group_state("review-points-state", "Cargando...")
        self._group_state("review-worktrees-state", "Cargando...")
        try:
            self._app.shell.requests.submit(
                lambda: bridge.send("review.get", conversation_id=scope),
                self._on_snapshot,
                responses=("review.snapshot",),
                timeout=SNAPSHOT_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._loading = False
            self._stale = True
            self._set_status(f"No se pudo consultar la revision: {exc}", error=True)
            return
        if self._snapshot_timer is not None:
            self._snapshot_timer.stop()
        # Margen sobre la expiracion correlacionada: solo actua si esta ni si
        # quiera pudo disparar (pendiente barrido por el cambio de scope).
        self._snapshot_timer = self._app.set_timer(SNAPSHOT_TIMEOUT + 5, self._snapshot_lost)

    def _snapshot_lost(self) -> None:
        self._snapshot_timer = None
        if not self._loading:
            return
        self._loading = False
        self._stale = True
        self._set_status("La revision no llego; reintentando...", error=True)
        if self._app.shell.active == self.section_id:
            self._load()

    def _on_snapshot(self, event: dict[str, Any]) -> None:
        self._loading = False
        if self._snapshot_timer is not None:
            self._snapshot_timer.stop()
            self._snapshot_timer = None
        if event.get("type") == "error":
            # Reentrar a la seccion reconsulta: el fallo no deja la vista
            # atrapada con datos previos sin reintento.
            self._stale = True
            self._set_status(f"No se pudo consultar la revision: {event.get('message', '')}", error=True)
            self._group_state("review-files-state", "Error", error=True)
            self._group_state("review-points-state", "Error", error=True)
            self._group_state("review-worktrees-state", "Error", error=True)
            return
        self._data = ReviewData.from_event(event)
        self._conversation = self._data.conversation_id
        if self._notice:
            self._set_status(self._notice, error=not self._notice_ok, ok=self._notice_ok)
        else:
            self._set_status("")
        self._render_all()
        if self._stale:
            self._load()

    # -- eventos del bridge ----------------------------------------------------

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type", ""))
        request_id = str(event.get("id", ""))
        # Las respuestas a mis requests llegan por el callback correlacionado;
        # el broadcast de la misma respuesta no debe duplicar el render.
        if etype in {"review.snapshot", "review.worktree.result"} and (
            request_id in self._app.shell.requests.retired_ids
        ):
            return
        if etype == "review.snapshot":
            self._loading = False
            if self._snapshot_timer is not None:
                self._snapshot_timer.stop()
                self._snapshot_timer = None
            self._data = ReviewData.from_event(event)
            self._conversation = self._data.conversation_id
            self._render_all()
            return
        if etype == "review.worktree.result":
            # Un borrado disparado por otro cliente (p. ej. Desktop): refrescar.
            self._schedule_refresh()
            return
        if self._data is not None and self._conversation:
            try:
                current = str(self._app._bridge.active_conversation_id)
            except (AttributeError, RuntimeError):
                return
            if current != self._conversation:
                self._stale = True
                self._data = None
                self._notice = ""
                self._notice_ok = False
                self._render_all()
                if self._app.shell.active == self.section_id:
                    self._load()
                return
        if etype in {"runtime.status", "turn.end", "turn.details"} and self._data is not None:
            self._schedule_refresh()
        if etype == "mission.snapshot":
            self._heartbeat()

    def _heartbeat(self) -> None:
        """Latido del panel: si la seccion esta activa pero su on_show de
        reentrada no llego a dispararse, recupera carga y foco.

        El foco SOLO se recupera si es nulo o esta en el boton de navegacion de
        esta seccion: nunca se roba al prompt/compositor ni a ningun otro
        control que el usuario este usando mientras mira Revision."""

        try:
            if self._app.shell.active != self.section_id or len(self.app.screen_stack) > 1:
                return
            if self._stale and not self._loading:
                self._load()
            focused = self.app.focused
            if focused is None or focused.id == f"nav-{self.section_id}":
                self._active_list().focus()
        except Exception:  # noqa: BLE001 - durante el desmontaje el arbol puede faltar
            return

    def _schedule_refresh(self) -> None:
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
        self._refresh_timer = self._app.set_timer(REFRESH_DEBOUNCE, self._refresh_now)

    def _refresh_now(self) -> None:
        self._refresh_timer = None
        if self._app.shell.active == self.section_id:
            self._load()
        else:
            self._stale = True

    # -- render ----------------------------------------------------------------

    def _render_all(self) -> None:
        data = self._data
        if data is None:
            self._set_status("Sin datos de revision para esta conversacion.")
            for state_id in ("review-files-state", "review-points-state", "review-worktrees-state"):
                self._group_state(state_id, "Sin datos")
            self._render_detail()
            return
        self._rebuilding = True
        try:
            self._render_files(data)
            self._render_points(data)
            self._render_worktrees(data)
        finally:
            self._rebuilding = False
        self._render_detail()

    def _render_files(self, data: ReviewData) -> None:
        items = [
            ListItem(Static(self._change_text(change), markup=False, classes="review-row")) for change in data.changes
        ]
        self._fill_list("review-files", items)
        if data.git_available:
            summary = f"{len(data.changes)} archivos"
            if data.truncated:
                summary += " · lista truncada por el runtime"
            self._group_state("review-files-state", summary if items else "Sin cambios")
        else:
            reason = data.reason or "git no disponible"
            self._group_state("review-files-state", f"Git no disponible: {reason}", error=True)

    def _render_points(self, data: ReviewData) -> None:
        items = [
            ListItem(Static(self._point_text(point), markup=False, classes="review-row"))
            for point in data.restore_points
        ]
        self._fill_list("review-points", items)
        self._group_state(
            "review-points-state",
            f"{len(items)} puntos" if items else "Sin puntos de restauracion observados",
        )

    def _render_worktrees(self, data: ReviewData) -> None:
        items = [
            ListItem(Static(self._worktree_text(row), markup=False, classes="review-row")) for row in data.worktrees
        ]
        self._fill_list("review-worktrees", items)
        summary = f"{len(items)} worktrees" if items else "Sin worktrees"
        if data.worktrees_truncated:
            summary += " · lista truncada por el runtime"
        if data.conflicts_count:
            summary += f" · {data.conflicts_count} conflictos de bloqueo"
        self._group_state("review-worktrees-state", summary)

    def _fill_list(self, list_id: str, items: list[ListItem]) -> None:
        view = self.query_one(f"#{list_id}", ListView)
        # Solo la lista del grupo activo restaura su seleccion: el Highlighted
        # diferido de ese set reafirma el grupo activo, y las otras listas no
        # emiten eventos que lo desplacen tras una reconstruccion.
        previous = view.index if list_id == _LIST_IDS[self._group] and view.index is not None else 0
        view.clear()
        if items:
            view.extend(items)
            view.index = min(previous, len(items) - 1)

    def _change_text(self, change: ReviewChange) -> Text:
        row = Text()
        for group in ("staged", "unstaged", "untracked"):
            if group in change.groups:
                style = {"staged": _STYLE_STAGED, "unstaged": _STYLE_UNSTAGED, "untracked": _STYLE_UNTRACKED}[group]
                row.append(_GROUP_LETTERS[group], style)
            else:
                row.append(" ")
        row.append("  ")
        row.append(terminal_literal(change.path))
        return row

    def _point_text(self, point: ReviewRestorePoint) -> Text:
        row = Text()
        row.append(
            "◆ " if point.rollback_available else "◇ ", _STYLE_CURRENT if point.rollback_available else _STYLE_DIM
        )
        row.append(terminal_literal(point.patch_id))
        if point.created_at:
            row.append(f"  {terminal_literal(point.created_at)}", _STYLE_DIM)
        counts = point.counts
        if counts is not None:
            row.append(f"  +{counts[0]}", _STYLE_COUNT_ADD)
            row.append(" ")
            row.append(f"−{counts[1]}", _STYLE_COUNT_DEL)
        return row

    def _worktree_text(self, row_data: ReviewWorktreeRow) -> Text:
        text = Text()
        text.append("● " if row_data.current else "○ ", _STYLE_CURRENT if row_data.current else _STYLE_DIM)
        text.append(terminal_literal(row_data.name or row_data.path))
        text.append("  ", _STYLE_DIM)
        if row_data.current:
            text.append("actual", _STYLE_CURRENT)
        else:
            changes = row_data.changes
            if changes == 0:
                text.append("limpio", _STYLE_DIM)
            elif changes is None:
                text.append("cambios desconocidos", _STYLE_DIM)
            else:
                text.append(f"{changes} cambios sin confirmar", _STYLE_UNSTAGED)
        return text

    # -- detalle ---------------------------------------------------------------

    def _active_list(self) -> ListView:
        return self.query_one(f"#{_LIST_IDS[self._group]}", ListView)

    def _selected_change(self) -> ReviewChange | None:
        data = self._data
        if data is None or not data.changes:
            return None
        index = self.query_one("#review-files", ListView).index
        return data.changes[index] if index is not None and 0 <= index < len(data.changes) else None

    def _selected_point(self) -> ReviewRestorePoint | None:
        data = self._data
        if data is None or not data.restore_points:
            return None
        index = self.query_one("#review-points", ListView).index
        point = data.restore_points[index] if index is not None and 0 <= index < len(data.restore_points) else None
        return point

    def _selected_worktree(self) -> ReviewWorktreeRow | None:
        data = self._data
        if data is None or not data.worktrees:
            return None
        index = self.query_one("#review-worktrees", ListView).index
        return data.worktrees[index] if index is not None and 0 <= index < len(data.worktrees) else None

    def _render_detail(self) -> None:
        title = self.query_one("#review-detail-title", Static)
        meta = self.query_one("#review-detail-meta", Static)
        note = self.query_one("#review-detail-note", Static)
        diff = self.query_one("#review-detail-diff", DiffView)
        restore_button = self.query_one("#review-restore-btn", Button)
        button = self.query_one("#review-remove-btn", Button)
        if self._data is None:
            title.update("")
            meta.update("")
            note.update("")
            diff.display = False
            restore_button.display = False
            button.display = False
            return
        if self._group == 0:
            change = self._selected_change()
            restore_button.display = False
            button.display = False
            diff.display = False
            if change is None:
                title.update("Sin archivo seleccionado")
                meta.update("")
                note.update("")
                return
            title.update(terminal_literal(change.path))
            meta.update(terminal_literal(f"Rama: {self._data.branch or 'desconocida'} · Grupos: {change.label}"))
            note.update(
                "El contrato de revision entrega rutas por grupo, sin diff por archivo; "
                "los diffs disponibles son los de los puntos de restauracion."
            )
        elif self._group == 1:
            point = self._selected_point()
            button.display = False
            if point is None:
                restore_button.display = False
                title.update("Sin punto seleccionado")
                meta.update("")
                note.update("")
                diff.display = False
                return
            can_restore = point.rollback_available or point.modified_externally_after_patch
            restore_button.display = can_restore
            title.update(terminal_literal(point.patch_id))
            rollback = "restaurable" if point.rollback_available else point.rollback_status or "no restaurable"
            paths = "\n".join(point.changed_paths[:8])
            if len(point.changed_paths) > 8:
                paths += f"\n... y {len(point.changed_paths) - 8} rutas mas"
            lines = [
                f"Creado: {point.created_at or 'sin fecha'} · Riesgo: {point.risk_class or 'sin clase'} · {rollback}"
            ]
            if point.turn_id:
                lines.append(f"Turno: {point.turn_id}")
            if point.modified_externally_after_patch:
                drifted = ", ".join(point.drifted_paths[:6])
                lines.append(f"Advertencia (modified_externally_after_patch): {drifted}")
            if paths:
                lines.append(paths)
            meta.update(terminal_literal("\n".join(lines)))
            notes: list[str] = []
            if can_restore:
                notes.append("R o el boton abre la confirmacion estricta de restauracion.")
            elif point.rollback_status:
                notes.append(f"Estado de restauracion: {point.rollback_status}.")
            if point.diff:
                diff.display = True
                diff.set_diff(point.diff)
                notes.append("Enter sobre el diff alterna la vista completa.")
            else:
                diff.display = False
                notes.append("Diff no disponible para este punto.")
            note.update(terminal_literal(" ".join(notes)))
        else:
            restore_button.display = False
            row = self._selected_worktree()
            if row is None:
                title.update("Sin worktree seleccionado")
                meta.update("")
                note.update("")
                diff.display = False
                button.display = False
                return
            title.update(terminal_literal(row.name or row.path))
            mission = f"Mision: {row.mission} ({row.job_status})" if row.job_id else "Sin mision duena"
            changes = (
                f"{row.changes} cambios sin confirmar"
                if row.changes
                else "limpio"
                if row.changes == 0
                else "cambios desconocidos"
            )
            cleanup = f"\nLimpieza: {row.cleanup_status}" if row.cleanup_status else ""
            if row.cleanup_reason and row.cleanup_status:
                cleanup += f" · {row.cleanup_reason}"
            meta.update(
                terminal_literal(
                    "\n".join(
                        (
                            row.path,
                            f"Rama: {row.label}{' · actual' if row.current else ''} · {changes}",
                            mission + cleanup,
                        )
                    )
                )
            )
            diff.display = False
            if row.deletable == "ok":
                button.display = True
                note.update("d o el boton abre la confirmacion estricta del borrado.")
            else:
                button.display = False
                note.update(terminal_literal(row.deletable_blocked_reason))

    # -- estados ---------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool = False, ok: bool = False) -> None:
        status = self.query_one("#review-status", Static)
        status.update(terminal_literal(text))
        status.set_class(error, "review-error")
        status.set_class(ok, "review-ok")
        status.display = bool(text)

    def _group_state(self, state_id: str, text: str, *, error: bool = False) -> None:
        widget = self.query_one(f"#{state_id}", Static)
        widget.update(terminal_literal(text))
        widget.set_class(error, "review-error")
        widget.display = bool(text)

    # -- interaccion -----------------------------------------------------------

    @on(ListView.Highlighted)
    def _list_highlighted(self, event: ListView.Highlighted) -> None:
        control = event.control
        if self._rebuilding or control is None or control.id not in _LIST_IDS:
            return
        # Solo la lista con foco manda: el auto-highlight de un rebuild o el
        # hover de otra lista no desplazan el grupo activo.
        if not control.has_focus:
            return
        self._group = _LIST_IDS.index(str(control.id))
        self._render_detail()

    @on(Button.Pressed, "#review-reload-btn")
    def _reload_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._load()

    @on(Button.Pressed, "#review-restore-btn")
    def _restore_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_restore_point()

    @on(Button.Pressed, "#review-remove-btn")
    def _remove_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_remove_worktree()

    def action_reload(self) -> None:
        self._notice = ""
        self._notice_ok = False
        self._load()

    def action_cycle_group(self) -> None:
        self._cycle_group(+1)

    def action_cycle_group_back(self) -> None:
        self._cycle_group(-1)

    def _cycle_group(self, step: int) -> None:
        self._group = (self._group + step) % len(_LIST_IDS)
        self._active_list().focus()
        self._render_detail()

    # -- borrado de worktree ---------------------------------------------------

    def action_remove_worktree(self) -> None:
        self._notice = ""
        self._notice_ok = False
        # Solo desde el grupo Worktrees: en Cambios o Puntos la fila con el
        # mismo indice seria OTRO worktree invisible para el usuario.
        if self._group != 2:
            self._set_status("El borrado se pide en el grupo Worktrees (Tab para llegar).")
            return
        row = self._selected_worktree()
        if row is None or self._removing:
            return
        if row.deletable != "ok":
            self._set_status(row.deletable_blocked_reason)
            return
        bridge = self._app._bridge
        if bridge is None:
            self._set_status("Sin bridge conectado", error=True)
            return
        self._removing = True
        self._plan_row = row
        self._set_status(f"Pidiendo plan de borrado para {row.name}...")
        scope = str(bridge.active_conversation_id)
        target = row.path
        try:
            self._app.shell.requests.submit(
                lambda: bridge.send("review.worktree.remove", conversation_id=scope, target=target),
                self._on_removal_plan,
                responses=("review.worktree.result",),
                timeout=SNAPSHOT_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._removing = False
            self._plan_row = None
            self._set_status(f"No se pudo pedir el plan de borrado: {exc}", error=True)

    def _on_removal_plan(self, event: dict[str, Any]) -> None:
        self._removing = False
        if event.get("type") == "error":
            self._plan_row = None
            self._set_status(f"No se pudo pedir el plan de borrado: {event.get('message', '')}", error=True)
            return
        plan = removal_plan_from_result(event.get("result"))
        if plan is None:
            self._plan_row = None
            self._set_status("El runtime no devolvio un plan de borrado utilizable.", error=True)
            return
        row = self._plan_row
        self._plan = plan
        self._app.push_screen(
            WorktreeRemoveModal(plan, changes=row.changes if row is not None else None),
            self._on_remove_confirmed,
        )

    def _on_remove_confirmed(self, typed: str | None) -> None:
        plan = self._plan
        self._plan = None
        self._plan_row = None
        # El Input del modal ya no esta: devolver el foco a la lista activa
        # para que los atajos y la navegacion por digitos sigan vivos.
        self.app.call_after_refresh(self._focus_active_list)
        if not typed or plan is None:
            self._set_status("Borrado cancelado. No se envio nada.")
            return
        bridge = self._app._bridge
        if bridge is None:
            self._set_status("Sin bridge conectado", error=True)
            return
        self._removing = True
        self._set_status(f"Borrando {plan.name}...")
        scope = str(bridge.active_conversation_id)
        approval_id = plan.approval_id
        target = plan.target
        try:
            self._app.shell.requests.submit(
                lambda: bridge.send(
                    "review.worktree.remove",
                    conversation_id=scope,
                    target=target,
                    approval_id=approval_id,
                    confirmation_token=typed,
                ),
                self._on_removal_done,
                responses=("review.worktree.result",),
                timeout=REMOVAL_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._removing = False
            self._set_status(f"No se pudo enviar el borrado: {exc}", error=True)

    def _on_removal_done(self, event: dict[str, Any]) -> None:
        self._removing = False
        if event.get("type") == "error":
            self._notice = f"Borrado rechazado: {event.get('message', '')}"
            self._notice_ok = False
            self._set_status(self._notice, error=True)
        else:
            result = event.get("result")
            removed = isinstance(result, dict) and result.get("status") == "removed"
            self._notice = removal_outcome_text(result)
            self._notice_ok = removed
            self._set_status(self._notice, error=not removed, ok=removed)
        self._load()

    # -- restauracion de punto -------------------------------------------------

    def action_restore_point(self) -> None:
        self._notice = ""
        self._notice_ok = False
        if self._group != 1:
            self._set_status("La restauracion se pide en el grupo Puntos de restauracion (Tab para llegar).")
            return
        point = self._selected_point()
        if point is None or self._restoring:
            return
        if not point.rollback_available and not point.modified_externally_after_patch:
            self._set_status(
                f"El punto {point.patch_id} no esta disponible ({point.rollback_status or 'sin rollback'})."
            )
            return
        bridge = self._app._bridge
        if bridge is None:
            self._set_status("Sin bridge conectado", error=True)
            return
        self._restoring = True
        self._restore_point_row = point
        self._set_status(f"Pidiendo confirmacion de restauracion para {point.patch_id}...")
        scope = str(bridge.active_conversation_id)
        patch_id = point.patch_id
        try:
            self._app.shell.requests.submit(
                lambda: bridge.send(
                    "tool.run",
                    conversation_id=scope,
                    name="restore_patch",
                    args={"patch_id": patch_id},
                ),
                self._on_restore_plan,
                responses=("tool.result", "busy"),
                timeout=SNAPSHOT_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._restoring = False
            self._restore_point_row = None
            self._set_status(f"No se pudo pedir la restauracion: {exc}", error=True)

    def _on_restore_plan(self, event: dict[str, Any]) -> None:
        self._restoring = False
        point = self._restore_point_row
        if point is None:
            return
        if event.get("type") in {"error", "busy"}:
            self._restore_point_row = None
            msg = str(event.get("message") or "La conversacion esta ocupada.")
            self._set_status(f"No se pudo restaurar {point.patch_id}: {msg}", error=True)
            return
        plan = restore_plan_from_event(event, patch_id=point.patch_id)
        if plan is not None:
            self._restore_plan = plan
            self._app.push_screen(PatchRestoreModal(point, plan), self._on_restore_confirmed)
            return
        self._restore_point_row = None
        ok, text = restore_outcome_text(event.get("result"), patch_id=point.patch_id)
        self._notice = text
        self._notice_ok = ok
        self._set_status(text, error=not ok, ok=ok)
        self._load()

    def _on_restore_confirmed(self, typed: str | None) -> None:
        plan = self._restore_plan
        self._restore_plan = None
        self._restore_point_row = None
        self.app.call_after_refresh(self._focus_active_list)
        bridge = self._app._bridge
        if not typed or plan is None:
            if bridge is not None and plan is not None:
                try:
                    scope = str(bridge.active_conversation_id)
                    bridge.send("cancel", conversation_id=scope, turn_id=plan.turn_id)
                except (RuntimeError, AttributeError, ValueError):
                    pass
            self._set_status("Restauracion cancelada. No se envio nada.")
            return
        if bridge is None:
            self._set_status("Sin bridge conectado", error=True)
            return
        self._restoring = True
        self._restoring_patch_id = plan.patch_id
        self._set_status(f"Restaurando punto {plan.patch_id}...")
        scope = str(bridge.active_conversation_id)
        try:
            self._app.shell.requests.submit(
                lambda: bridge.send(
                    "tool.run",
                    conversation_id=scope,
                    name="restore_patch",
                    args={"patch_id": plan.patch_id},
                    approval_id=plan.approval_id,
                    confirmation_token=typed,
                    turn_id=plan.turn_id,
                ),
                self._on_restore_done,
                responses=("tool.result", "busy"),
                timeout=REMOVAL_TIMEOUT,
            )
        except (RuntimeError, AttributeError) as exc:
            self._restoring = False
            self._set_status(f"No se pudo enviar la restauracion: {exc}", error=True)

    def _on_restore_done(self, event: dict[str, Any]) -> None:
        self._restoring = False
        patch_id = self._restoring_patch_id
        self._restoring_patch_id = ""
        if event.get("type") in {"error", "busy"}:
            self._notice = f"Restauracion rechazada: {event.get('message') or 'ocupada'}"
            self._notice_ok = False
            self._set_status(self._notice, error=True)
        else:
            result = event.get("result")
            pid = str((result or {}).get("artifacts", {}).get("patch_id") or patch_id or "punto")
            ok, text = restore_outcome_text(result, patch_id=pid)
            self._notice = text
            self._notice_ok = ok
            self._set_status(text, error=not ok, ok=ok)
        self._load()

    # -- limpieza --------------------------------------------------------------

    def on_unmount(self) -> None:
        for timer in (self._refresh_timer, self._snapshot_timer):
            if timer is not None:
                timer.stop()
        self._refresh_timer = None
        self._snapshot_timer = None


def _register_palette_command() -> None:
    """Destino de paleta: abrir Revision desde Ctrl+K."""
    from nexo.terminal.palette import registrar_comando

    registrar_comando("abrir-revision", "Revision", "Abrir Revision", lambda app: app.shell.select("review"))


_register_palette_command()
