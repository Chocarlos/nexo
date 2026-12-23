"""Composicion y estado reactivo del shell, separado del ciclo de turnos."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Button, ContentSwitcher, Input, Static, TextArea

from nexo.terminal.screens.chat import ChatSection
from nexo.terminal.screens.extensions import BridgeRequests, composer_actions
from nexo.terminal.screens.registry import registered_sections
from nexo.terminal_theme import terminal_literal

if TYPE_CHECKING:
    from nexo.terminal.app import TerminalFaceApp


class TerminalShell:
    def __init__(self, app: TerminalFaceApp) -> None:
        self.app = app
        self.sections = {item.section_id: item() for item in registered_sections()}
        chat = self.sections["chat"]
        if not isinstance(chat, ChatSection):
            raise TypeError("La seccion chat debe proporcionar un compositor")
        self.chat = chat
        self.active = "chat"
        self.panel_open = False
        self.wide_panel_open = True
        self.scope = ""
        self.runtime = "conectando"
        self.requests = BridgeRequests(app, app._bridge)
        self.closed = False
        self.identity: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="root"):
            with Horizontal(id="topbar"):
                yield Static("NEXO", id="brand")
                yield Static("", id="workspace", markup=False)
                yield Static("Conversacion", id="conversation-title", markup=False)
                yield Button("modelo ▾", id="model-btn")
                yield Button("esfuerzo", id="effort-bar")
                yield Static("● conectando", id="provider-pill", classes="connecting", markup=False)
                yield Button("Bandeja 0", id="inbox-count")
            with Horizontal(id="navigation"):
                for section in self.sections.values():
                    yield Button(
                        f"{section.navigation_number} {section.title}",
                        id=f"nav-{section.section_id}",
                        classes="nav-item",
                    )
                yield Static("1-9 Secciones · Ctrl+B Panel", id="compact-navigation")
            with Horizontal(id="body"):
                with ContentSwitcher(initial="section-chat", id="sections"):
                    yield from self.sections.values()
                with Vertical(id="sidebar"):
                    yield Static("MISION ACTIVA", id="mission-heading", classes="context-heading")
                    yield Static("Cargando...", id="context-mission", markup=False)
                    yield Static("APROBACION PENDIENTE", classes="context-heading")
                    yield Static("Sin pendientes", id="context-approval", markup=False)
                    yield Static("PROCESOS", classes="context-heading")
                    yield Static("Cargando...", id="context-processes", markup=False)
            with Vertical(id="bottom"):
                yield Vertical(id="approval-dock")
                yield self.chat.controls
                with Horizontal(id="composer-actions"):
                    for action in composer_actions():
                        yield Button(
                            Text(terminal_literal(action.label(self.app))),
                            id=f"composer-{action.id}",
                            disabled=not action.enabled(self.app),
                        )
                with Horizontal(id="shell-footer"):
                    yield Static("", id="context-shortcuts", markup=False)
                    yield Static("● conectando", id="runtime-state", markup=False)

    def mount(self) -> None:
        self.select("chat", focus=False)
        self.resize()
        try:
            self.scope = str(self.app._bridge.active_conversation_id)
        except (AttributeError, RuntimeError):
            self.scope = ""
        if self.scope:
            self.chat.controls.set_scope(self.scope)
        if self.app._bridge is None:
            self._text("context-mission", "Sin bridge conectado")
            self._text("context-processes", "Sin bridge conectado")

    def select(self, section_id: str, *, focus: bool = True) -> None:
        if section_id not in self.sections or len(self.app.screen_stack) > 1:
            return
        previous = self.active
        if previous != section_id:
            self.sections[previous].on_hide()
        self.active = section_id
        notice = self.app.query("#mission-background-notice")
        if notice:
            notice.first().display = section_id in {"chat", "missions"}
        self.app.query_one("#sections", ContentSwitcher).current = f"section-{section_id}"
        for key in self.sections:
            self.app.query_one(f"#nav-{key}").set_class(key == section_id, "selected")
        self._text("context-shortcuts", self.sections[section_id].shortcuts)
        self.resize()
        if focus:
            self.app.query_one(f"#nav-{section_id}").focus()
        if previous != section_id:
            self.sections[section_id].on_show()

    def navigate_number(self, key: str) -> bool:
        control = getattr(self.sections["missions"], "handle_control_key", None)
        if callable(control) and control(key):
            return True
        if len(self.app.screen_stack) > 1 or isinstance(self.app.focused, (Input, TextArea)):
            return False
        section = next((item for item in self.sections.values() if str(item.navigation_number) == key), None)
        if section is None:
            return False
        self.select(section.section_id)
        return True

    def toggle_panel(self) -> None:
        if len(self.app.screen_stack) > 1:
            return
        if self.app.size.width >= 120:
            self.wide_panel_open = not self.wide_panel_open
        else:
            self.panel_open = not self.panel_open
        self.resize()

    def resize(self) -> None:
        width = self.app.size.width
        root = self.app.query_one("#root")
        root.set_class(width < 120, "overlay-layout")
        root.set_class(width < 84, "narrow-layout")
        panel = self.app.query_one("#sidebar")
        panel.display = self.wide_panel_open if width >= 120 else self.panel_open
        for key, section in self.sections.items():
            button = self.app.query_one(f"#nav-{key}", Button)
            button.display = width >= 84 or key == self.active
            title = section.title
            if 84 <= width < 94 and len(title) > 6:
                title = title[:5] + "…"
            label = f"{section.navigation_number} {title}"
            button.label = Text(label)
            button.styles.line_pad = 0
            button.styles.width = cell_len(label) + (1 if width < 120 else 2)

    def _text(self, widget_id: str, value: str) -> None:
        self.app.screen_stack[0].query_one(f"#{widget_id}", Static).update(terminal_literal(value))

    def handle_event(self, event: dict[str, Any]) -> None:
        if self.closed or not self.app.screen_stack or not self.app.screen_stack[0].query("#topbar"):
            return
        try:
            current = self.app._bridge.active_conversation_id
        except (AttributeError, RuntimeError):
            return
        scope_changed = self.scope != current
        if scope_changed:
            self.scope = current
            self.chat.controls.set_scope(current)
            self.requests.retain_scope(current)
            self.runtime = "conectando"
            self.identity.clear()
        if event.get("conversation_id", current) != current:
            return
        self.requests.receive(event)
        etype = str(event.get("type", ""))
        if etype == "ready" and self.runtime == "conectando":
            self.runtime = "listo"
        elif etype == "runtime.status":
            self.runtime = str(event.get("status", "desconocido"))
        elif etype == "conversation.catalog":
            for conversation in event.get("conversations", []):
                if conversation.get("conversation_id") == current:
                    if self.runtime in {"conectando", "listo"} and conversation.get("runtime_status"):
                        self.runtime = str(conversation["runtime_status"])
                    break
        elif etype == "model.changed":
            model = event.get("model") or {}
            self.identity["model"] = str(model.get("display_name") or model.get("model") or "sin modelo")
            self.identity["provider"] = str(model.get("provider") or "desconocido")
        elif etype == "effort.changed":
            self.identity["effort"] = str(event.get("effort") or "none")
        try:
            if scope_changed:
                self._text("conversation-title", "Conversacion")
                self._text("context-mission", "Cargando...")
                self._text("context-processes", "Cargando...")
            if etype == "conversation.changed":
                conversation = event.get("conversation") or {}
                self._text("conversation-title", str(conversation.get("title") or "Conversacion"))
            elif etype == "conversation.catalog":
                for conversation in event.get("conversations", []):
                    if conversation.get("conversation_id") == current:
                        self._text("conversation-title", str(conversation.get("title") or "Conversacion"))
                        break
            elif etype == "mission.snapshot":
                self.show_mission(event)
            elif etype == "mission.extras.snapshot" and event.get("extras", {}).get("kind") == "processes":
                self.show_processes(event)
            self.paint_identity()
            self._text("runtime-state", f"● {self.runtime}")
            pending = self.app._approval_tracker.pending()
            self.app.screen_stack[0].query_one("#inbox-count", Button).label = f"Bandeja {len(pending)}"
            self._text("context-approval", "\n".join(item.summary for item in pending[:3]) or "Sin pendientes")
            for section in self.sections.values():
                if any(
                    etype == pattern or (pattern.endswith("*") and etype.startswith(pattern[:-1]))
                    for pattern in section.event_types
                ):
                    section.on_bridge_event(event)
            for action in composer_actions():
                button = self.app.screen_stack[0].query_one(f"#composer-{action.id}", Button)
                button.label = Text(terminal_literal(action.label(self.app)))
                button.disabled = not action.enabled(self.app)
        except NoMatches:
            # Un evento rezagado puede llegar mientras Textual monta o desmonta los widgets del shell.
            return

    def paint_identity(self) -> None:
        if self.closed or not self.app.screen_stack:
            return
        base = self.app.screen_stack[0]
        try:
            if "model" in self.identity:
                base.query_one("#model-btn", Button).label = Text(terminal_literal(self.identity["model"]) + " ▾")
            self._text("provider-pill", "● " + self.identity.get("provider", self.runtime))
            if "effort" in self.identity:
                self.app._effort_level = self.identity["effort"]
            base.query_one("#effort-bar", Button).label = Text("esfuerzo " + terminal_literal(self.app._effort_level))
            self.chat.controls.refresh_chips()
        except NoMatches:
            # Un worker de salud puede entregar su ultimo snapshot durante el desmontaje.
            return

    def show_mission(self, event: dict[str, Any]) -> None:
        if event.get("type") == "error":
            self._text("context-mission", "No se pudo consultar la mision")
            return
        mission = event.get("mission")
        if not isinstance(mission, dict):
            self._text("mission-heading", "MISION ACTIVA")
            self._text("context-mission", "Sin mision activa")
            return
        self._text("mission-heading", "MISION ACTIVA" if mission.get("active") else "ULTIMA MISION")
        lines = [
            str(mission.get("goal", "")),
            str(mission.get("status", "desconocido")),
            f"Etapa: {mission.get('phase') or 'sin etapa'}",
            f"Pasos completados: {mission.get('steps_done', 0)}",
        ]
        if mission.get("blocked_reason"):
            lines.append(str(mission["blocked_reason"]))
        self._text("context-mission", "\n".join(lines))

    def show_processes(self, event: dict[str, Any]) -> None:
        extras = event.get("extras") or {}
        if event.get("type") == "error" or not extras.get("available", False):
            text = "Procesos no disponibles"
        else:
            text = (
                "\n".join(
                    f"{row.get('command', '')} · {row.get('state', 'desconocido')}" for row in extras.get("rows", [])
                )
                or "Sin procesos"
            )
        self._text("context-processes", text)

    def close(self) -> None:
        for section in self.sections.values():
            section.on_hide()
        self.closed = True
        self.requests.close()

    def boot_failed(self) -> None:
        self.close()
        self.runtime = "no disponible"
        if not self.app.screen_stack or not self.app.screen_stack[0].query("#topbar"):
            return
        self._text("runtime-state", "● no disponible")
        self._text("context-mission", "No se pudo conectar al runtime")
        self._text("context-processes", "No se pudo conectar al runtime")
