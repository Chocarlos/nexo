"""Destinos, acciones de la superficie y catalogo del bridge para Ctrl+K."""

# pyright: reportMissingImports=false
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, cast

from rich.markup import escape
from rich.text import Text
from textual.command import CommandPalette, DiscoveryHit, Hit, Hits, Provider
from textual.widgets import Button, OptionList

from nexo.terminal_theme import terminal_literal

Action = Callable[[Any], object]
_COMMAND_NAME = re.compile(r"/[a-z][a-z0-9_-]*\Z")


def _cancel_mission(app: Any) -> None:
    app.shell.select("missions")
    app.shell.sections["missions"].action_cancel()


def _processes(app: Any) -> None:
    app.shell.select("missions")
    app.call_after_refresh(app.shell.sections["missions"].processes.query_one(OptionList).focus)


def _doctor(app: Any) -> None:
    from nexo.terminal.screens.diagnostics import DiagnosticsScreen, open_diagnostics

    open_diagnostics(app)

    def run() -> None:
        if isinstance(app.screen, DiagnosticsScreen):
            app.screen.action_run_doctor()

    app.call_after_refresh(run)


_PALETTE_COMMANDS: tuple[tuple[str, str, Action], ...] = (
    ("Ayuda", "Comandos y ejemplos (F1)", lambda app: app.action_help()),
    ("Modelo", "Cambiar modelo por conversacion (F2)", lambda app: app.action_model()),
    ("Esfuerzo", "Cambiar esfuerzo por conversacion (Ctrl+E)", lambda app: app.action_effort()),
    ("Modo de respuesta", "Cambiar el modo de la conversacion", lambda app: app.action_response_mode()),
    ("Nueva conversacion", "Crear una conversacion (Ctrl+N)", lambda app: app.submit_chat_text("/new")),
    ("Conversaciones", "Buscar y gestionar conversaciones (Ctrl+O)", lambda app: app.action_sessions()),
    ("Estado", "Estado del runtime (/status)", lambda app: app._run_command("/status")),
    ("Detener turno", "Detener chat sin cancelar el fondo", lambda app: app.action_interrupt()),
    ("Cancelar mision seleccionada", "Confirmar la cancelacion de la seleccion", _cancel_mission),
    (
        "Cancelar trabajo de fondo",
        "Elegir trabajo y confirmar",
        lambda app: app.shell.sections["missions"].cancel_background(),
    ),
    ("Procesos", "Lista y logs de procesos en Misiones", _processes),
    ("Ejecutar diagnostico", "Abrir Diagnostico y ejecutar doctor", _doctor),
    ("Panel de contexto", "Mostrar u ocultar el panel (Ctrl+B)", lambda app: app.action_context_panel()),
    (
        "Cambiar tema",
        "Alternar claro y oscuro",
        lambda app: app.apply_terminal_theme("light" if app.theme == "nexo-dark" else "dark"),
    ),
    ("Salir", "Cerrar la TUI (Ctrl+Q)", lambda app: app.action_quit()),
)


@dataclass(frozen=True)
class PaletteCommand:
    id: str
    title: str
    help: str
    action: Action
    keywords: tuple[str, ...] = ()
    enabled: Callable[[Any], bool] | None = None
    scope: str | None = None

    def invoke(self, app: Any) -> None:
        if self.scope is not None and self.scope != app.shell.scope:
            app.notify("La conversacion cambio; abre la paleta de nuevo", severity="warning")
            return
        if self.enabled is not None and not self.enabled(app):
            app.notify("Accion no disponible en el estado actual", severity="warning")
            return
        self.action(app)


_REGISTERED_COMMANDS: dict[str, PaletteCommand] = {}


def registrar_comando(
    command_id: str,
    title: str,
    helptext: str,
    action: Action,
    *,
    enabled: Callable[[Any], bool] | None = None,
    keywords: tuple[str, ...] = (),
) -> None:
    """Registra el mismo callback de botones/teclas, con identificador unico."""
    if not command_id or command_id in _REGISTERED_COMMANDS:
        raise ValueError("Comando duplicado o id vacio")
    _REGISTERED_COMMANDS[command_id] = PaletteCommand(command_id, title, helptext, action, keywords, enabled)


def _prepare_command(app: Any, name: str, scope: str) -> None:
    controls = app.shell.chat.controls
    if scope != app.shell.scope or not any(row.get("name") == name for row in controls.command_catalog):
        app.notify("El catalogo cambio; abre la paleta de nuevo", severity="warning")
        return
    actions: dict[str, Action] = {
        "/model": lambda host: host.action_model(),
        "/effort": lambda host: host.action_effort(),
        "/sessions": lambda host: host.action_sessions(),
        "/new": lambda host: host.submit_chat_text("/new"),
        "/inbox": lambda host: host.action_inbox(),
        "/approve": lambda host: host.action_inbox(),
        "/deny": lambda host: host.action_inbox(),
    }
    if name == "/keys":
        from nexo.terminal.screens.models import open_models

        open_models(app, initial_pane="credentials")
    elif name in actions:
        actions[name](app)
    elif controls.editor.disabled or controls.editor.read_only:
        app.notify("Espera a que termine el turno", severity="warning")
    elif controls.editor.text.strip() and controls.editor.text.strip() != name:
        app.notify("Conserva o envia el borrador antes de preparar otro comando", severity="warning")
    else:
        app.shell.select("chat")
        controls.editor.text = name + " "
        controls.editor.move_cursor((0, len(name) + 1))
        controls.editor.focus()


def _button_command(button: Button, scope: str, title: str) -> PaletteCommand:
    def available(app: Any) -> bool:
        return (
            button.is_mounted
            and not button.disabled
            and button.screen is app.screen
            and all(node.visible and node.display for node in button.ancestors_with_self)
        )

    return PaletteCommand(
        f"button:{button.id or id(button)}",
        title,
        "Misma accion y confirmacion que el boton",
        lambda app: button.press(),
        enabled=available,
        scope=scope,
    )


def command_entries(app: Any) -> tuple[PaletteCommand, ...]:
    """Vista fresca del registro, ligada al contexto donde se abre la paleta."""
    scope = app.shell.scope
    entries = [
        PaletteCommand(f"global:{title}", title, helptext, action, scope=scope)
        for title, helptext, action in _PALETTE_COMMANDS
    ]
    entries = [
        replace(entry, enabled=lambda host: host._busy) if entry.id == "global:Detener turno" else entry
        for entry in entries
    ]
    for section in app.shell.sections.values():
        section_id, number = section.section_id, section.navigation_number
        entries.append(
            PaletteCommand(
                f"section:{section_id}",
                f"{section.title} ({number})",
                f"Abrir seccion {number}",
                lambda host, section_id=section_id: host.shell.select(section_id),
            )
        )
    entries.extend(replace(entry, scope=scope) for entry in _REGISTERED_COMMANDS.values())
    screen = next((screen for screen in reversed(app.screen_stack) if not isinstance(screen, CommandPalette)), None)
    if screen is not None:
        if screen is app.screen_stack[0]:
            roots = (app.shell.sections[app.shell.active], app.query_one("#sidebar"))
            context = app.shell.sections[app.shell.active].title
        else:
            roots = (screen,)
            context = "Dialogo"
        for root in roots:
            for button in root.query(Button):
                if button.visible and button.display and button.region.width and button.region.height:
                    label = terminal_literal(str(button.label)).strip()
                    if label:
                        entries.append(_button_command(button, scope, f"{context}: {label}"))
    for row in app.shell.chat.controls.command_catalog:
        name = row.get("name")
        if not isinstance(name, str) or not _COMMAND_NAME.fullmatch(name) or row.get("available") is not True:
            continue
        usage = terminal_literal(str(row.get("usage") or name))[:500]
        description = terminal_literal(str(row.get("description") or ""))[:500]
        keywords = row.get("keywords")
        entries.append(
            PaletteCommand(
                f"catalog:{name}",
                f"Comando {name}",
                f"{usage} · {description} · Preparar sin enviar",
                lambda host, name=name, scope=scope: _prepare_command(host, name, scope),
                tuple(str(word)[:80] for word in keywords if isinstance(word, str))
                if isinstance(keywords, list)
                else (),
                scope=scope,
            )
        )
    return tuple(entries)


def palette_commands() -> tuple[tuple[str, str, Action], ...]:
    """Registro estatico compatible con las extensiones de secciones."""
    return _PALETTE_COMMANDS + tuple((entry.title, entry.help, entry.action) for entry in _REGISTERED_COMMANDS.values())


class _NexoCommandProvider(Provider):
    """Combina destinos, acciones, controles y catalogo sin saltarse sus guardas."""

    async def startup(self) -> None:
        cast(Any, self.app).shell.chat.controls.ensure_command_catalog()

    async def discover(self) -> Hits:
        for entry in command_entries(self.app):
            yield DiscoveryHit(
                Text(terminal_literal(entry.title)),
                partial(entry.invoke, self.app),
                text=entry.title,
                help=escape(entry.help),
            )

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for entry in command_entries(self.app):
            score = matcher.match(" ".join((entry.title, entry.help, *entry.keywords)))
            if score > 0:
                yield Hit(
                    score,
                    Text(terminal_literal(entry.title)),
                    partial(entry.invoke, self.app),
                    text=entry.title,
                    help=escape(entry.help),
                )
