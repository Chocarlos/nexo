"""Catalogo y controles de misiones; cliente del bridge, sin acceso al job store."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static

from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.processes import ProcessesPane
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal.theme import _FACE_THEME as T
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp

NOTICE = "Esc/Ctrl+C: turno. Fondo: /cancel o Cancelar fondo..."
KNOWN_STATES = frozenset(
    {
        "planning",
        "executing",
        "running",
        "validating",
        "repairing",
        "queued",
        "awaiting_approval",
        "awaiting_user_decision",
        "blocked",
        "interrupted",
        "completed",
        "failed",
        "cancelled",
    }
)
RESUME_STATES = frozenset({"blocked", "interrupted"})
CANCEL_STATES = KNOWN_STATES - {"completed", "failed", "cancelled"}


def age(value: object) -> str:
    """El contrato ofrece updated_at; nunca inventar duraciones por etapa."""
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
        seconds = max(0, int((datetime.now(timezone.utc) - stamp).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return "fecha no disponible"
    return f"hace {seconds // 86400} d" if seconds >= 86400 else f"hace {seconds // 60} min"


class MissionReportModal(ModalScreen[None]):
    BINDINGS = [("escape", "close", "Cerrar")]
    DEFAULT_CSS = f"""
    MissionReportModal {{ align: center middle; background: {T.scrim}; }}
    MissionReportModal > Vertical {{ width: 90%; height: 85%; background: {T.main}; color: {T.text}; }}
    MissionReportModal VerticalScroll {{ height: 1fr; padding: 1; }}
    MissionReportModal MarkdownMessage {{ height: auto; color: {T.text}; background: {T.main}; }}
    MissionReportModal Button {{ height: 1; min-height: 1; border: none;
        color: {T.text}; background: {T.panel2}; }}
    """

    def __init__(self, content: str) -> None:
        super().__init__()
        self.content = content[:49000]

    def compose(self) -> ComposeResult:
        with Vertical():
            with VerticalScroll():
                yield MarkdownMessage(self.content, id="mission-report-content")
            yield Button("Cerrar informe", id="mission-report-close")

    @on(Button.Pressed, "#mission-report-close")
    def action_close(self) -> None:
        self.dismiss(None)


class BackgroundCancelButton(Button):
    """Accion de contexto; nunca convierte Esc/Ctrl+C en cancelacion del job."""

    DEFAULT_CSS = f"""
    BackgroundCancelButton {{ height: 1; min-height: 1; border: none; padding: 0 1;
        width: auto; color: {T.text}; background: {T.panel2}; }}
    BackgroundCancelButton:focus {{ color: {T.bg}; background: {T.accent}; }}
    """

    def __init__(self, owner: MissionsSection) -> None:
        super().__init__("Cancelar fondo...", id="context-mission-cancel", disabled=True)
        self.owner = owner

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.owner.cancel_background()


@registrar_pantalla
class MissionsSection(TerminalSection):
    section_id = "missions"
    title = "Misiones"
    navigation_number = 5
    context_events_only = True
    event_types = (
        "ready",
        "conversation.changed",
        "conversation.scope",
        "runtime.status",
        "mission.*",
        "proc.*",
        "turn.end",
    )
    shortcuts = "Enter Detalle · r Reanudar · i Informe · c Cancelar · Tab Procesos"
    BINDINGS = [("r", "resume", "Reanudar"), ("i", "report", "Informe"), ("c", "cancel", "Cancelar")]
    DEFAULT_CSS = f"""
    MissionsSection {{ background: {T.main}; color: {T.text}; }}
    MissionsSection .section-title {{ height: 1; padding: 0; color: {T.text}; }}
    MissionsSection .section-state {{ height: auto; max-height: 2; padding: 0; color: {T.muted}; }}
    MissionsSection > Horizontal {{ height: 1; }}
    MissionsSection Button {{ height: 1; min-height: 1; border: none; min-width: 0;
        width: auto; padding: 0 1; color: {T.text}; background: {T.panel2}; }}
    MissionsSection Button:focus {{ color: {T.bg}; background: {T.accent}; }}
    MissionsSection #mission-list {{ height: 4; min-height: 2; padding: 0; border: none;
        color: {T.text}; background: {T.main}; }}
    MissionsSection OptionList:focus {{ border: none; padding: 0; background-tint: transparent; }}
    MissionsSection OptionList > .option-list--option-highlighted,
    MissionsSection OptionList:focus > .option-list--option-highlighted {{ color: {T.text}; background: {T.accw}; }}
    MissionsSection #mission-lower {{ height: 1fr; min-height: 3; }}
    MissionsSection #mission-detail-pane {{ width: 1fr; height: 1fr; }}
    MissionsSection #mission-detail-scroll {{ height: 1fr; }}
    MissionsSection #mission-detail, MissionsSection #mission-subagents {{ height: auto;
        color: {T.text}; background: {T.main}; }}
    MissionsSection #mission-actions {{ height: 1; }}
    MissionsSection.compact #mission-list {{ height: 2; }}
    MissionsSection.compact #mission-actions Button {{ padding: 0; }}
    """

    def __init__(self) -> None:
        super().__init__()
        self.scope = ""
        self.rows: list[dict[str, Any]] = []
        self.selected: dict[str, Any] | None = None
        self.current: dict[str, Any] | None = None
        self.pending: set[str] = set()
        self.next_offset: int | None = None
        self.selection_version = 0
        self.ready = False
        self.background_jobs: set[str] = set()
        self._processes = ProcessesPane()

    @property
    def host(self) -> TerminalFaceApp:
        return cast("TerminalFaceApp", self.app)

    @property
    def processes(self) -> ProcessesPane:
        return self._processes

    def compose(self) -> ComposeResult:
        yield Static("Misiones · estado · ultima actualizacion", classes="section-title", markup=False)
        with Horizontal():
            yield Button("Actualizar", id="mission-refresh")
            yield Button("Mas", id="mission-more", disabled=True)
            yield Button("Abrir chat", id="mission-open", disabled=True)
            yield Button("Nueva", id="mission-new")
        yield Static("Cargando...", classes="section-state", markup=False)
        yield OptionList(id="mission-list", markup=False)
        with Horizontal(id="mission-lower"):
            with Vertical(id="mission-detail-pane"):
                with VerticalScroll(id="mission-detail-scroll"):
                    yield Static("Sin mision seleccionada", id="mission-detail", markup=False)
                    yield Static("", id="mission-subagents", markup=False)
                with Horizontal(id="mission-actions"):
                    yield Button("Reanudar", id="mission-resume", disabled=True)
                    yield Button("Informe", id="mission-report", disabled=True)
                    yield Button("Cancelar...", id="mission-cancel", disabled=True)
            yield self._processes

    def on_mount(self) -> None:
        # Extension S4: widgets de contexto persistentes, alimentados por eventos.
        base = self.host.screen_stack[0]
        base.query_one("#sidebar").mount(BackgroundCancelButton(self), after="#context-mission")
        notice = Static(NOTICE, id="mission-background-notice", markup=False)
        notice.styles.height = 1
        notice.styles.color = T.text
        notice.styles.background = T.main
        notice.display = self.host.shell.active in {"chat", "missions"}
        base.query_one("#bottom").mount(notice, before="#shell-footer")
        self.on_resize()

    def on_resize(self) -> None:
        compact = self.host.size.width < 84
        self.set_class(compact, "compact")
        if self.query("#mission-cancel"):
            self.query_one("#mission-cancel", Button).label = "Cancelar" if compact else "Cancelar..."

    def on_show(self) -> None:
        if self.is_mounted and self.scope and self.host.shell.active == "missions":
            self.refresh_catalog()
            self.processes.refresh_list()

    def on_hide(self) -> None:
        if self.is_mounted:
            self.processes.close_log()

    def on_unmount(self) -> None:
        self.on_hide()

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        if not self.is_mounted:
            return
        scope = str(self.host._bridge.active_conversation_id)
        if event.get("conversation_id", scope) != scope:
            return
        changed = scope != self.scope
        if changed:
            self.scope = scope
            self.pending.clear()
            self.rows = []
            self.background_jobs.clear()
            self.selected = self.current = None
            self.selection_version += 1
            self.processes.set_scope(scope)
            self.paint_catalog()
            self.paint_detail()
        kind = event.get("type")
        if kind == "runtime.status" and str(event.get("operation_id", "")).startswith("mission:"):
            job_id = str(event["operation_id"])
            if event.get("status") in {"idle", "failed"}:
                self.background_jobs.discard(job_id)
            else:
                self.background_jobs.add(job_id)
        if kind in {"ready", "conversation.changed", "runtime.status", "turn.end"}:
            self.ready = True
            self.read_current()
            self.processes.refresh_list()
            if self.host.shell.active == "missions":
                self.refresh_catalog()
        elif kind == "mission.snapshot":
            self.accept_current(event)
            if "id" not in event and self.host.shell.active == "missions":
                self.refresh_catalog()
            if self.current:
                for row in self.rows:
                    if row["mission_id"] == self.current.get("mission_id") and row["conversation_id"] == scope:
                        row.update(
                            {
                                key: self.current[key]
                                for key in ("status", "updated_at", "active")
                                if key in self.current
                            }
                        )
                self.paint_detail()
        elif kind == "mission.extras.snapshot":
            self.processes.accept_snapshot(event)
        elif kind == "proc.output":
            self.processes.receive_output(event)
        if changed and kind not in {"ready", "conversation.changed", "runtime.status", "turn.end"}:
            self.read_current()
            self.processes.refresh_list()
        button = self.host.screen_stack[0].query("#context-mission-cancel")
        if button:
            cast(Button, button.first()).disabled = not self.ready or self.host._busy

    def enqueue(
        self, key: str, enqueue: Callable[[], str], callback: Callable[[dict[str, Any]], None], response: str
    ) -> None:
        if key in self.pending or not self.scope:
            return
        scope = self.scope
        self.pending.add(key)

        def done(event: dict[str, Any]) -> None:
            if self.scope != scope or not self.is_mounted:
                return
            self.pending.discard(key)
            callback(event)

        try:
            self.host.shell.requests.submit(enqueue, done, responses=(response,))
        except RuntimeError:
            self.pending.discard(key)
            callback({"type": "error", "message": "Bridge no disponible"})

    def refresh_catalog(self, *, more: bool = False) -> None:
        offset = self.next_offset if more else 0
        if offset is None:
            return

        def done(event: dict[str, Any]) -> None:
            catalog = event.get("catalog")
            if (
                event.get("type") == "error"
                or not isinstance(catalog, dict)
                or not isinstance(catalog.get("missions"), list)
            ):
                self.rows = []
                self.selected = None
                self.paint_catalog()
                self.set_state("error", str(event.get("message") or "Catalogo no disponible"))
                return
            raw = [
                r
                for r in catalog["missions"]
                if isinstance(r, dict)
                and isinstance(r.get("mission_id"), str)
                and isinstance(r.get("conversation_id"), str)
            ]
            previous = (self.selected or {}).get("mission_id")
            self.rows = (self.rows + raw if more else raw)[:500]
            self.next_offset = catalog.get("next_offset") if type(catalog.get("next_offset")) is int else None
            self.query_one("#mission-more", Button).disabled = self.next_offset is None or len(self.rows) >= 500
            self.paint_catalog()
            self.set_state("empty" if not self.rows else "ready", "Sin misiones registradas" if not self.rows else "")
            selected = next((r for r in self.rows if r["mission_id"] == previous), None)
            self.select_row(selected or (self.rows[0] if self.rows else None))
            home = self.host.shell.sections.get("home")
            show_missions = getattr(home, "show_missions", None)
            if callable(show_missions):
                show_missions([str(r.get("goal", "")) for r in self.rows if r.get("active") is True])

        self.enqueue(
            "catalog",
            lambda: self.host._bridge.send("mission.list", conversation_id=self.scope, offset=offset, limit=50),
            done,
            "mission.catalog",
        )

    def paint_catalog(self) -> None:
        self.query_one("#mission-list", OptionList).clear_options().add_options(
            Text(terminal_literal(f"{r.get('goal', '')} · {r.get('status', 'unknown')} · {age(r.get('updated_at'))}"))
            for r in self.rows
        )
        self.update_actions()

    def selected_here(self) -> bool:
        return bool(self.selected and self.selected.get("conversation_id") == self.scope)

    def select_row(self, row: dict[str, Any] | None) -> None:
        self.selected = row
        self.selection_version += 1
        self.query_one("#mission-subagents", Static).update("")
        self.paint_detail()
        if self.selected_here():
            self.read_current()
            self.read_subagents()

    def read_current(self) -> None:
        self.enqueue(
            "current",
            lambda: self.host._bridge.send("mission.get", conversation_id=self.scope),
            self.accept_current,
            "mission.snapshot",
        )

    def accept_current(self, event: dict[str, Any]) -> None:
        if event.get("type") == "error":
            self.current = None
            self.set_state("error", "Detalle no disponible: " + str(event.get("message", "")))
        else:
            raw = event.get("mission")
            self.current = raw if isinstance(raw, dict) and isinstance(raw.get("mission_id"), str) else None
        self.host.shell.show_mission(event)
        self.paint_detail()

    def paint_detail(self) -> None:
        row = self.selected
        if row is None:
            text = "Sin mision seleccionada"
        else:
            text = f"{row.get('goal', '')}\nEstado: {row.get('status', 'unknown')}\n{age(row.get('updated_at'))}"
            if row.get("status") not in KNOWN_STATES:
                text += "\nEstado desconocido; acciones deshabilitadas."
            current = self.current
            if self.selected_here() and current and current.get("mission_id") == row["mission_id"]:
                text += f"\nEtapa: {current.get('phase', '')}\nPasos completados: {current.get('steps_done', 0)}"
                if current.get("step_limit") is not None:
                    text += f" · presupuesto {current['step_limit']}"
                for step in current.get("steps", [])[:24]:
                    if isinstance(step, dict):
                        text += f"\n{step.get('state', '')} · {step.get('title', '')}"
                if current.get("blocked_reason"):
                    text += "\n" + str(current["blocked_reason"])
            elif self.selected_here():
                text += "\nMision historica: consulta su informe."
            else:
                text += "\nAbre su conversacion para consultar detalles."
        self.query_one("#mission-detail", Static).update(terminal_literal(text))
        self.update_actions()

    def update_actions(self) -> None:
        row = self.selected or {}
        here = self.selected_here()
        known = row.get("status") in KNOWN_STATES
        busy = "control" in self.pending
        for name, enabled in {
            "open": bool(row),
            "report": here and known,
            "resume": here and row.get("status") in RESUME_STATES,
            "cancel": here and row.get("status") in CANCEL_STATES,
        }.items():
            self.query_one(f"#mission-{name}", Button).disabled = not enabled or busy

    def read_subagents(self) -> None:
        row = self.selected
        if not row or not self.selected_here():
            return
        mission_id, version = row["mission_id"], self.selection_version

        def done(event: dict[str, Any]) -> None:
            if version != self.selection_version:
                return
            extra = event.get("extras", {})
            if event.get("type") == "error" or not isinstance(extra, dict) or not extra.get("available"):
                text = "Subagentes no disponibles"
            else:
                text = "SUBAGENTES\n" + (
                    "\n".join(
                        f"{r.get('role', '')} · {r.get('state', '')} · {r.get('summary', '')}"
                        for r in extra.get("rows", [])[:24]
                        if isinstance(r, dict)
                    )
                    or "Sin subagentes"
                )
            self.query_one("#mission-subagents", Static).update(terminal_literal(text))

        self.enqueue(
            "subagents-" + str(version),
            lambda: self.host._bridge.send("mission.subagents.get", conversation_id=self.scope, mission_id=mission_id),
            done,
            "mission.extras.snapshot",
        )

    def action_report(self) -> None:
        if not self.selected_here() or self.query_one("#mission-report", Button).disabled:
            return
        mission_id = (self.selected or {})["mission_id"]
        version = self.selection_version

        def done(event: dict[str, Any]) -> None:
            if version != self.selection_version:
                return
            report = event.get("report")
            if (
                event.get("type") == "error"
                or not isinstance(report, dict)
                or not isinstance(report.get("content"), str)
            ):
                self.set_state("error", "Informe no disponible: " + str(event.get("message", "")))
                return
            self.host.push_screen(MissionReportModal(report["content"]))

        self.enqueue(
            "report",
            lambda: self.host._bridge.send("mission.report.get", conversation_id=self.scope, mission_id=mission_id),
            done,
            "mission.report",
        )

    def action_resume(self) -> None:
        if self.query_one("#mission-resume", Button).disabled:
            return
        mission_id = (self.selected or {})["mission_id"]
        self.enqueue(
            "control",
            lambda: self.host._bridge.send("mission.resume", conversation_id=self.scope, mission_id=mission_id),
            self.control_result,
            "mission.resume.result",
        )
        self.update_actions()

    def action_cancel(self) -> None:
        if self.query_one("#mission-cancel", Button).disabled:
            return
        identity = (self.scope, (self.selected or {}).get("mission_id"))

        def confirmed(accepted: bool | None) -> None:
            if accepted is not True:
                return
            if (
                identity != (self.scope, (self.selected or {}).get("mission_id"))
                or (self.selected or {}).get("status") not in CANCEL_STATES
            ):
                self.host.notify("La seleccion o su estado cambio; vuelve a confirmar", severity="warning")
                return
            self.enqueue(
                "control",
                lambda: self.host._bridge.send("mission.cancel", conversation_id=self.scope, mission_id=identity[1]),
                self.control_result,
                "mission.cancel.result",
            )
            self.update_actions()

        self.host.push_screen(
            ConfirmActionModal(
                "Cancelar mision", "Se detendra la mision seleccionada. El trabajo aplicado se conserva."
            ),
            confirmed,
        )

    def cancel_background(self) -> None:
        scope = self.scope
        if not self.ready or self.host._busy:
            return

        def confirmed(accepted: bool | None) -> None:
            if accepted is True and scope == self.scope and not self.host._busy:
                # /cancel es la ruta existente para jobs de fondo sin MissionProjection.
                if not self.host.submit_chat_text("/cancel"):
                    self.host.notify("No se pudo enviar /cancel; revisa el turno activo", severity="warning")

        self.host.push_screen(
            ConfirmActionModal(
                "Cancelar trabajo de fondo",
                "Se enviara /cancel al runtime activo. Se detendra su trabajo pendiente; lo aplicado se conserva.",
            ),
            confirmed,
        )

    def handle_control_key(self, key: str) -> bool:
        if (
            key not in {"escape", "ctrl+c"}
            or not self.background_jobs
            or (self.host._turn_in_flight() and (key != "ctrl+c" or not self.host._stop_requested))
            or (len(self.host.screen_stack) > 1 and key == "escape")
        ):
            return False
        self.host.notify("La mision de fondo sigue activa. Cancelar fondo... o /cancel; Ctrl+Q para salir.", timeout=5)
        return True

    def control_result(self, event: dict[str, Any]) -> None:
        self.set_state(
            "error" if event.get("type") == "error" else "ready",
            str(event.get("message") or f"Runtime: {event.get('status', 'sin confirmar')}"),
        )
        self.refresh_catalog()
        self.read_current()
        self.update_actions()

    @on(OptionList.OptionSelected, "#mission-list")
    def choose(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option_index < len(self.rows):
            self.select_row(self.rows[event.option_index])

    @on(Button.Pressed)
    def buttons(self, event: Button.Pressed) -> None:
        key = event.button.id
        if key == "mission-refresh":
            self.refresh_catalog()
            self.read_current()
            self.processes.refresh_list()
        elif key == "mission-more":
            self.refresh_catalog(more=True)
        elif key == "mission-report":
            self.action_report()
        elif key == "mission-resume":
            self.action_resume()
        elif key == "mission-cancel":
            self.action_cancel()
        elif key == "mission-open" and self.selected:
            self.host.conversations.open(str(self.selected["conversation_id"]))
        elif key == "mission-new":
            self.host.shell.select("chat")
            self.host.query_one(Composer).focus()
            self.host.notify("Escribe /mission new seguido del objetivo")
        else:
            return
        event.stop()
