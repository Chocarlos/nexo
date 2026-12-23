"""Biblioteca S14: catalogos inertes y revision completa antes de confirmar."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from textual import events, on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, ListItem, ListView, Select, Static

from nexo.terminal.screens.base import TerminalSection
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.modals import ApprovalStrictModal
from nexo.terminal.screens.registry import registrar_pantalla
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp


def literal_json(value: Any) -> str:
    return terminal_literal(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def record_text(row: dict[str, Any]) -> str:
    labels = {
        "name": "Nombre",
        "module": "Modulo",
        "signature": "Firma",
        "change": "Cambio",
        "status": "Estado",
        "version": "Version",
        "source": "Origen",
        "enabled": "Habilitada",
        "confidence": "Confianza",
        "observations": "Observaciones",
        "fix": "Reparacion",
        "tests_passed": "Pruebas aprobadas",
        "stable": "Estable",
        "last_seen": "Ultima vez",
        "description": "Descripcion",
        "available": "Fuente disponible",
        "file_count": "Archivos",
        "chunk_count": "Fragmentos",
        "updated_at": "Actualizado",
        "truncated": "Indice truncado",
        "score": "Riesgo",
        "key": "Preferencia",
        "value": "Valor",
        "tools": "Herramientas",
        "origin": "Origen",
        "phase": "Fase",
        "digest_sha256": "SHA-256",
        "authorization": "Autorizacion",
        "approved": "Aprobado",
        "on_failure": "Politica de error",
        "last_status": "Ultimo resultado",
        "last_reason": "Motivo",
        "last_output": "Salida",
        "last_run_at": "Ultima ejecucion",
    }
    lines = []
    for key in (*labels, *(key for key in row if key not in labels)):
        if key not in row:
            continue
        value = row[key]
        text = (
            literal_json(value)
            if isinstance(value, (dict, list))
            else ("si" if value is True else "no" if value is False else "sin dato" if value is None else str(value))
        )
        lines.append(f"{labels.get(key, key)}: {text}")
    return terminal_literal("\n".join(lines))


def complete_review(value: Any) -> bool:
    if not isinstance(value, dict) or value.get("source") not in {"local_zip", "installed"}:
        return False
    if not all(isinstance(value.get(key), str) and value[key] for key in ("origin", "destination")):
        return False
    if not isinstance(value.get("permissions"), dict):
        return False
    return all(
        isinstance(value.get(key), list)
        and len(value[key]) <= 20_000
        and all(isinstance(item, str) and item for item in value[key])
        for key in ("files", "archive_files", "state_files")
    )


class PlanReviewModal(ModalScreen[bool]):
    """Todo el plan es desplazable, literal y sin enlaces ni acciones externas."""

    DEFAULT_CSS = """
    PlanReviewModal { align: center middle; background: $scrim; }
    #plan-box { width: 94%; height: 90%; background: $main; color: $text; border: round $accent; }
    #plan-title { height: 1; color: $text; text-style: bold; }
    #plan-scroll { height: 1fr; }
    #plan-content { height: auto; color: $text; background: $main; }
    #plan-buttons { height: 1; }
    #plan-buttons Button { height: 1; min-height: 1; border: none; width: 1fr; background: $panel3; color: $text; }
    #plan-buttons Button:focus { background: $accent; color: $bg; text-style: bold; }
    """
    BINDINGS = [("escape", "cancel", "Cancelar")]

    def __init__(self, title: str, plan: dict[str, Any]) -> None:
        super().__init__()
        self.heading = terminal_literal(title)
        self.plan_text = literal_json(plan)

    def compose(self) -> ComposeResult:
        with Vertical(id="plan-box"):
            yield Static(self.heading, id="plan-title", markup=False)
            with VerticalScroll(id="plan-scroll", can_focus=True):
                yield Static(self.plan_text, id="plan-content", markup=False)
            with Horizontal(id="plan-buttons"):
                yield Button("Cancelar", id="plan-cancel")
                yield Button("Revisado; continuar", id="plan-continue")

    def on_mount(self) -> None:
        self.query_one("#plan-cancel", Button).focus()

    @on(Button.Pressed)
    def decide(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "plan-continue")

    def action_cancel(self) -> None:
        self.dismiss(False)


class PackageSourceModal(ModalScreen[tuple[str, str] | None]):
    DEFAULT_CSS = """
    PackageSourceModal { align: center middle; background: $scrim; }
    #package-source { width: 70; max-width: 94%; height: auto; background: $main; color: $text; border: round $line2; padding: 1; }
    #package-source Static { height: auto; color: $text; }
    #package-source Horizontal { height: 3; }
    #package-source Button { width: 1fr; }
    """
    BINDINGS = [("escape", "cancel", "Cancelar")]

    def compose(self) -> ComposeResult:
        with Vertical(id="package-source"):
            yield Static("ZIP local: solo se prepara una vista previa.", markup=False)
            yield Select(
                [("Skill", "skill"), ("Extra", "extra"), ("Plugin", "plugin")],
                value="skill",
                allow_blank=False,
                id="package-kind",
            )
            yield Input(placeholder="Ruta completa al ZIP local", id="package-path")
            with Horizontal():
                yield Button("Cancelar", id="package-cancel")
                yield Button("Preparar", id="package-prepare")

    def on_mount(self) -> None:
        self.query_one("#package-path", Input).focus()

    @on(Button.Pressed)
    def decide(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id != "package-prepare":
            self.dismiss(None)
            return
        path = self.query_one("#package-path", Input).value.strip()
        if path:
            self.dismiss((str(self.query_one("#package-kind", Select).value), path))

    def action_cancel(self) -> None:
        self.dismiss(None)


class CatalogSection(TerminalSection):
    """Riel/lista/detalle compartidos; recursos y confirmaciones ligados al scope."""

    DEFAULT_CSS = """
    CatalogSection { background: $main; color: $text; }
    .catalog-title, .catalog-state { height: 1; color: $text; }
    .catalog-state.error { color: $red; }
    .catalog-columns { height: 1fr; }
    .catalog-rail { width: 22; height: 1fr; background: $panel; color: $text; }
    CatalogSection.compact .catalog-rail { width: 13; }
    .catalog-work { width: 1fr; height: 1fr; }
    .catalog-items { height: 35%; min-height: 2; max-height: 6; background: $main; color: $text; }
    CatalogSection ListItem { height: 1; background: $main; color: $text; }
    CatalogSection ListItem Static { height: 1; background: $main; color: $text; }
    CatalogSection ListItem.-highlight Static { background: $accw; color: $text; }
    CatalogSection ListView:focus ListItem.-highlight Static { background: $accent; color: $bg; text-style: bold; }
    CatalogSection ListView:focus { border: none; }
    .catalog-detail-scroll { height: 1fr; }
    .catalog-detail { height: auto; background: $main; color: $text; }
    .catalog-actions { height: 1; }
    .catalog-actions Button { height: 1; min-height: 1; width: auto; min-width: 5; border: none; padding: 0 1; background: $panel3; color: $text; }
    .catalog-actions Button:disabled { opacity: 1; color: $muted; }
    .catalog-actions Button:focus { background: $accent; color: $bg; text-style: bold; }
    """
    categories: tuple[tuple[str, str], ...] = ()
    event_types = ("ready", "conversation.changed", "runtime.status", "turn.end")

    def __init__(self) -> None:
        super().__init__()
        self.add_class("catalog-section")
        self.scope = ""
        self.epoch = 0
        self.category = self.categories[0][0]
        self.rows: list[dict[str, Any]] = []
        self.snapshot: dict[str, Any] = {}
        self.request_ids: set[str] = set()
        self.busy = False
        self.dialog = False
        self.closed = False
        self.notice = ""
        self.rows_revision = 0

    @property
    def host(self) -> TerminalFaceApp:
        return cast("TerminalFaceApp", self.app)

    def compose(self) -> ComposeResult:
        yield Static(self.title, classes="catalog-title", markup=False)
        yield Static("Cargando...", classes="catalog-state", markup=False)
        with Horizontal(classes="catalog-columns"):
            yield ListView(
                *(ListItem(Static(label, markup=False)) for _, label in self.categories),
                classes="catalog-rail",
                id=f"{self.section_id}-rail",
            )
            with Vertical(classes="catalog-work"):
                yield ListView(classes="catalog-items", id=f"{self.section_id}-items")
                with VerticalScroll(classes="catalog-detail-scroll", can_focus=True):
                    yield Static("Selecciona un elemento", classes="catalog-detail", markup=False)
        with Horizontal(classes="catalog-actions"):
            yield Button("Actualizar", id=f"{self.section_id}-refresh")
            yield from self.action_buttons()

    def action_buttons(self) -> ComposeResult:
        yield from ()

    def on_resize(self, _event: events.Resize) -> None:
        self.set_class(self.app.size.width < 100, "compact")
        self.call_after_refresh(self.keep_selection_visible)

    def keep_selection_visible(self) -> None:
        if self.closed or not self.is_mounted:
            return
        views = self.query(".catalog-items")
        if views:
            selected = cast(ListView, views.first()).highlighted_child
            if selected is not None and selected.is_mounted:
                selected.scroll_visible(animate=False, force=True)

    def on_show(self) -> None:
        if self.is_mounted:
            self.load()

    def active_scope(self) -> str:
        try:
            return str(self.host._bridge.active_conversation_id)
        except (AttributeError, RuntimeError):
            return ""

    def _scope(self) -> str:
        current = self.active_scope()
        if current != self.scope:
            self.epoch += 1
            self.retire()
            self.scope = current
            self.snapshot = {}
            self.rows = []
            self.busy = self.dialog = False
            self.notice = ""
        return current

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        if not self.is_mounted or self.closed:
            return
        changed = self.scope != self.active_scope()
        self._scope()
        if changed:
            self.paint_rows([])
        if self.host.shell.active == self.section_id and (
            changed or event.get("type") in {"ready", "conversation.changed"}
        ):
            self.load()

    def retire(self) -> None:
        for request_id in self.request_ids:
            self.host.shell.requests.retire(request_id)
        self.request_ids.clear()

    def on_unmount(self) -> None:
        self.closed = True
        self.epoch += 1
        self.retire()

    def state(self, text: str, *, error: bool = False) -> None:
        widget = self.query_one(".catalog-state", Static)
        widget.update(terminal_literal(text))
        widget.set_class(error, "error")

    def enqueue(self, send: Callable[[], str], response: str, callback: Callable[[dict[str, Any]], None]) -> None:
        scope, epoch = self._scope(), self.epoch
        if not scope or self.host.shell.scope != scope:
            self.state("Conectando con la conversacion...")
            return
        self.busy = True
        self.update_actions()
        request_id = ""

        def done(event: dict[str, Any]) -> None:
            self.request_ids.discard(request_id)
            if self.closed or not self.is_mounted or epoch != self.epoch or scope != self.active_scope():
                return
            self.busy = False
            if event.get("type") == "error":
                self.state(str(event.get("message", "Error del bridge")) + "; actualiza o prepara de nuevo", error=True)
            else:
                callback(event)
            self.update_actions()

        try:
            request_id = self.host.shell.requests.submit(send, done, responses=(response,), timeout=30)
            self.request_ids.add(request_id)
        except (RuntimeError, AttributeError):
            self.busy = False
            self.state("Bridge no disponible", error=True)
            self.update_actions()

    def paint_rows(self, rows: list[dict[str, Any]]) -> None:
        self.rows_revision += 1
        self.rows = rows
        view = self.query_one(".catalog-items", ListView)
        view.clear()
        view.extend(
            ListItem(
                Static(
                    terminal_literal(
                        str(row.get("name") or row.get("module") or row.get("key") or row.get("id") or "Estado")
                        + " · "
                        + str(
                            row.get("status")
                            or row.get("signature")
                            or row.get("change")
                            or row.get("value")
                            or row.get("score")
                            or ""
                        )
                    ),
                    markup=False,
                )
            )
            for row in rows
        )
        epoch, category, revision = self.epoch, self.category, self.rows_revision

        def settle() -> None:
            if (
                self.closed
                or not self.is_mounted
                or epoch != self.epoch
                or category != self.category
                or revision != self.rows_revision
            ):
                return
            if len(view.children) != len(rows) or any(not child.is_mounted for child in view.children):
                self.call_after_refresh(settle)
                return
            if not rows:
                view.index = None
            elif view.index is None or not 0 <= view.index < len(rows):
                view.index = 0
            self.paint_detail()
            self.keep_selection_visible()

        self.call_after_refresh(settle)

    def selected(self) -> dict[str, Any] | None:
        index = self.query_one(".catalog-items", ListView).index
        return self.rows[index] if index is not None and 0 <= index < len(self.rows) else None

    def paint_detail(self) -> None:
        row = self.selected()
        self.query_one(".catalog-detail", Static).update(
            record_text(row) if row else "Sin elementos; fuente vacia o no disponible"
        )
        self.update_actions()

    @on(ListView.Highlighted)
    def highlighted(self, event: ListView.Highlighted) -> None:
        if event.list_view.has_class("catalog-rail"):
            index = event.list_view.index
            if index is not None:
                self.category = self.categories[index][0]
                self.show_category()
        else:
            self.paint_detail()

    @on(ListView.Selected)
    def show_detail(self, event: ListView.Selected) -> None:
        if event.list_view.has_class("catalog-items"):
            self.query_one(".catalog-detail-scroll").focus()

    @on(Button.Pressed)
    def refresh_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == f"{self.section_id}-refresh":
            event.stop()
            self.load()

    def update_actions(self) -> None:
        self.query_one(f"#{self.section_id}-refresh", Button).disabled = self.busy or self.dialog or not self.scope

    def load(self) -> None:
        raise NotImplementedError

    def show_category(self) -> None:
        raise NotImplementedError

    def confirm_plan(self, title: str, plan: dict[str, Any], commit: Callable[[str], None]) -> None:
        """El grant y el scope no se reconstruyen desde una seleccion posterior."""
        scope, epoch = self.scope, self.epoch
        grant, token = plan.get("approval_id"), plan.get("confirmation_token")
        if not isinstance(grant, str) or not isinstance(token, str) or not grant or not token:
            self.state("Plan incompleto; prepara de nuevo", error=True)
            return
        self.dialog = True
        self.update_actions()

        def valid() -> bool:
            return not self.closed and self.is_mounted and self.epoch == epoch and self.active_scope() == scope

        def typed(value: str | None) -> None:
            self.dialog = False
            if valid():
                if isinstance(value, str) and value.startswith(f"/approve {grant} "):
                    commit(value.removeprefix(f"/approve {grant} "))
                else:
                    self.state("Operacion cancelada sin cambios")
                self.update_actions()
            elif not self.closed and self.is_mounted:
                self.state("La conversacion cambio; prepara de nuevo", error=True)
                self.update_actions()

        def reviewed(accepted: bool | None) -> None:
            if not valid():
                self.dialog = False
                if not self.closed and self.is_mounted:
                    self.state("La conversacion cambio; prepara de nuevo", error=True)
                    self.update_actions()
                return
            if accepted is True:
                self.host.push_screen(ApprovalStrictModal(grant, token), typed)
            else:
                typed(None)

        self.host.push_screen(PlanReviewModal(title, plan), reviewed)


@registrar_pantalla
class LibrarySection(CatalogSection):
    section_id = "library"
    title = "Biblioteca"
    navigation_number = 6
    categories = (
        ("skills", "Skills"),
        ("plugins", "Plugins"),
        ("mcp", "MCP"),
        ("extras", "Extras"),
        ("commands", "Comandos"),
        ("hooks", "Hooks"),
    )
    event_types = (*CatalogSection.event_types, "commands.catalog")
    BINDINGS = [("space", "toggle_skill", "Cambiar skill")]
    shortcuts = "Tab Riel/Lista/Detalle · Enter Detalle · Espacio Skill · 6 Biblioteca"

    def __init__(self) -> None:
        super().__init__()
        self.commands: list[dict[str, Any]] = []
        self.commands_loaded = False

    def action_buttons(self) -> ComposeResult:
        yield Button("Skill", id="library-toggle", disabled=True)
        yield Button("ZIP...", id="library-install")
        yield Button("Retirar", id="library-remove", disabled=True)
        yield Button("Plugin", id="library-plugin", disabled=True)

    def on_bridge_event(self, event: dict[str, Any]) -> None:
        previous = self.scope
        super().on_bridge_event(event)
        if previous != self.scope:
            self.commands = []
            self.commands_loaded = False
        if event.get("type") == "commands.catalog" and self.is_mounted:
            self.commands_loaded = True
            self.commands = [dict(row) for row in event.get("commands", []) if isinstance(row, dict)]
            if self.category == "commands":
                self.show_category()

    def load(self) -> None:
        self._scope()
        if self.busy or self.dialog or self.closed or not self.scope:
            return
        self.state("Cargando biblioteca...")

        def done(event: dict[str, Any]) -> None:
            raw = event.get("library")
            if not isinstance(raw, dict):
                self.snapshot = {}
                self.state("Biblioteca no disponible", error=True)
            else:
                self.snapshot = raw
                self.state(self.notice or "Catalogo del proyecto; contenido no confiable")
            self.show_category()

        self.enqueue(
            lambda: self.host._bridge.send("library.get", conversation_id=self.scope), "library.snapshot", done
        )

    def show_category(self) -> None:
        raw = self.snapshot.get(self.category, {})
        if self.category == "commands":
            rows = self.commands
            if not self.commands_loaded and self.scope:
                self.commands_loaded = True
                self.host._bridge.send("commands.list", conversation_id=self.scope)
        elif self.category == "mcp":
            rows = [{"name": "Estado MCP (sin iniciar servidores)", **raw}] if isinstance(raw, dict) and raw else []
        elif self.category == "hooks" and isinstance(raw, dict):
            rows = raw.get("entries", [])
            if raw.get("error"):
                self.state(str(raw["error"]), error=True)
            elif raw.get("truncated"):
                self.state("Mostrando los primeros 60 hooks. Usa /hooks para ver el registro.")
            else:
                self.state("Usa /hooks para gestionar el registro.")
        elif self.category == "extras":
            installed = {row["id"]: row for row in raw.get("installed", [])}
            rows = [
                dict(
                    row,
                    installed=row.get("id") in installed,
                    **(
                        {"status": installed[row["id"]].get("status"), "version": installed[row["id"]].get("version")}
                        if row.get("id") in installed
                        else {}
                    ),
                )
                for row in raw.get("catalog", [])
            ]
            rows += [
                dict(row, installed=True) for key, row in installed.items() if not any(r.get("id") == key for r in rows)
            ]
        else:
            rows = raw.get("entries", []) if isinstance(raw, dict) else []
        self.paint_rows([dict(row) for row in rows if isinstance(row, dict)])

    def update_actions(self) -> None:
        super().update_actions()
        row = self.selected() or {}
        blocked = self.busy or self.dialog or not row
        self.query_one("#library-install", Button).disabled = self.busy or self.dialog or not self.scope
        self.query_one("#library-toggle", Button).disabled = (
            blocked or self.category != "skills" or row.get("status") != "available"
        )
        removable = row.get("status") in {
            "available",
            "installed",
            "enabled",
            "disabled",
            "load_enabled",
            "discovered_disabled",
            "quarantined",
            "quarantined_by_allowlist",
        } and (
            (self.category == "skills" and row.get("source") == "workspace")
            or (self.category == "plugins" and row.get("source") == "managed")
            or (self.category == "extras" and row.get("installed") is True)
        )
        self.query_one("#library-remove", Button).disabled = blocked or not removable
        self.query_one("#library-plugin", Button).disabled = (
            blocked
            or self.category != "plugins"
            or row.get("source") != "managed"
            or row.get("status") not in {"enabled", "discovered_disabled", "disabled", "load_enabled"}
        )

    @on(Button.Pressed, "#library-toggle")
    def action_toggle_skill(self) -> None:
        row = self.selected()
        if self.busy or self.dialog or self.category != "skills" or not row or row.get("status") != "available":
            return
        scope, epoch, skill_id, enabled = self.scope, self.epoch, str(row["id"]), not row.get("enabled", False)
        self.dialog = True
        self.update_actions()

        def confirmed(accepted: bool | None) -> None:
            self.dialog = False
            if accepted is True and epoch == self.epoch and scope == self.active_scope() and not self.closed:
                self.enqueue(
                    lambda: self.host._bridge.send(
                        "library.skill.set", conversation_id=scope, skill_id=skill_id, enabled=enabled
                    ),
                    "library.snapshot",
                    self._skill_changed,
                )
            self.update_actions()

        self.host.push_screen(
            ConfirmActionModal(
                "Cambiar skill " + skill_id,
                "Se " + ("activara" if enabled else "desactivara") + " para los siguientes turnos del proyecto.",
            ),
            confirmed,
        )

    def _skill_changed(self, event: dict[str, Any]) -> None:
        self.snapshot = event.get("library", {})
        self.state("Habilitacion confirmada por el bridge")
        self.show_category()

    @on(Button.Pressed, "#library-install")
    def install(self) -> None:
        if self.busy or self.dialog or not self.scope:
            return
        scope, epoch = self.scope, self.epoch
        self.dialog = True
        self.update_actions()

        def chosen(value: tuple[str, str] | None) -> None:
            self.dialog = False
            if value and not self.closed and epoch == self.epoch and scope == self.active_scope():
                kind, path = value
                self.prepare("install_" + kind, archive_path=path)
            self.update_actions()

        self.host.push_screen(PackageSourceModal(), chosen)

    @on(Button.Pressed, "#library-remove")
    def remove_package(self) -> None:
        row = self.selected()
        if row and not self.query_one("#library-remove", Button).disabled:
            self.prepare(
                {"skills": "remove_skill", "plugins": "remove_plugin", "extras": "remove_extra"}[self.category],
                item_id=str(row["id"]),
            )

    @on(Button.Pressed, "#library-plugin")
    def toggle_plugin(self) -> None:
        row = self.selected()
        if row and not self.query_one("#library-plugin", Button).disabled:
            self.prepare(
                "disable_plugin" if row.get("status") in {"enabled", "load_enabled"} else "enable_plugin",
                item_id=str(row["id"]),
            )

    def prepare(self, action: str, **fields: str) -> None:
        if self.busy or self.dialog or not self.scope:
            return
        scope = self.scope

        def prepared(event: dict[str, Any]) -> None:
            result = event.get("result")
            if (
                not isinstance(result, dict)
                or result.get("status") != "approval_required"
                or not complete_review(result.get("review"))
            ):
                self.state("Plan incompleto; prepara de nuevo", error=True)
                return
            frozen = json.loads(json.dumps(result))

            def commit(typed: str) -> None:
                self.enqueue(
                    lambda: self.host._bridge.send(
                        "library.action.commit",
                        conversation_id=scope,
                        approval_id=frozen["approval_id"],
                        confirmation_token=typed,
                        approved=True,
                    ),
                    "library.action.result",
                    self._committed,
                )

            self.confirm_plan("Origen, permisos y archivos completos", frozen, commit)

        self.enqueue(
            lambda: self.host._bridge.send("library.action.prepare", conversation_id=scope, action=action, **fields),
            "library.action.result",
            prepared,
        )

    def _committed(self, event: dict[str, Any]) -> None:
        result = event.get("result", {})
        status = result.get("status")
        if status not in {"installed", "removed", "enabled", "disabled", "cancelled"}:
            self.state("Resultado desconocido; actualiza y prepara de nuevo", error=True)
            return
        self.notice = "Resultado confirmado: " + str(status)
        self.load()
