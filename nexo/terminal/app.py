"""App Textual de la cara terminal unificada (rediseno de 2 columnas).

Paquete ``nexo.terminal`` (F0 del plan CLI/TUI): widgets, modales, tema y
refresco viven en modulos hermanos. El lanzador importa este modulo bajo demanda.

Shell de nueve secciones registradas, panel de contexto reactivo y entrada de
conversacion. Modelos y Ajustes usan los servicios del bridge. Este modulo SOLO
se importa cuando Textual esta instalado (lo decide ``terminal_face.run_terminal_face``);
por eso puede importar ``textual``/``rich`` al tope sin guard. Es el UNICO modulo de UI
donde se permite importar ``rich`` para resaltar codigo.

Los controles de conversacion y los comandos tecleados se envian al bridge
in-process. Ningun widget llama a ApprovalGate, ``approve_job`` ni a la capa de
seguridad directamente. El token de confirmacion estricta lo teclea el humano.

El bridge ejecuta los turnos sincronamente en sus workers; Textual recibe los
eventos en el hilo de UI.
"""

# pyright: reportMissingImports=false

from __future__ import annotations

import io
import logging
import os
import sys
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

from textual import events, on
from textual.actions import SkipAction
from textual.app import App, ComposeResult, ScreenStackError
from textual.binding import Binding
from textual.command import CommandPalette
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import (
    Button,
    Static,
)

from nexo.credentials import scrub_secret_arguments
from nexo.redaction import redact_sensitive_text
from nexo.terminal.bridge_approvals import BridgeApprovalsMixin
from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory
from nexo.terminal.bridge_mode import BridgeTurnsMixin, TerminalBridgeEvent
from nexo.terminal.conversation_state import ConversationState
from nexo.terminal.limits import (
    _CHAT_SCROLLBACK_MAX_NODES,
    _EFFORT_CYCLE,
    _TURN_WATCHDOG_SECONDS,
)
from nexo.terminal.palette import _NexoCommandProvider
from nexo.terminal.recovery import route_recovery_event
from nexo.terminal.screens.conversations import CONVERSATIONS_CSS, ConversationModeModal, ConversationsModal
from nexo.terminal.screens.extensions import composer_actions
from nexo.terminal.screens.home import HOME_CSS
from nexo.terminal.screens.modals import ConfirmExitModal
from nexo.terminal.screens.shell import TerminalShell
from nexo.terminal.theme import _FACE_THEME, APP_CSS, _css_vars
from nexo.terminal.turn_control import TurnControlMixin
from nexo.terminal.widgets.approval_inline import InlineApprovalCard
from nexo.terminal.widgets.chat import ChatMessage, PhasePill, WelcomeCard
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from nexo.terminal_theme import DARK, LIGHT, TerminalTheme, current_theme

LOGGER = logging.getLogger(__name__)


class TerminalFaceApp(TurnControlMixin, BridgeTurnsMixin, BridgeApprovalsMixin, App):
    """Cara terminal unificada con secciones y contexto reactivo del bridge."""

    CSS = (
        APP_CSS
        + CONVERSATIONS_CSS
        + HOME_CSS
        + """
    #approval-dock { height: auto; display: none; }
    #approval-dock InlineApprovalCard { margin: 0; }
    .inline-approval-heading { height: 1; }
    .inline-approval-heading .inline-approval-title { width: 1fr; height: 1; }
    .inline-approval-next { width: 3; min-width: 3; height: 1; border: none; padding: 0; }
    .inline-approval-details { height: auto; max-height: 6; }
    .inline-approval-details DiffView { height: auto; }
    #approval-dock .inline-approval-actions { padding: 0; height: 3; }
    #approval-dock .inline-approval-actions Button { padding: 0 1; }
    #approval-dock .inline-approval-summary { height: 1; padding: 0; }
    #approval-dock .inline-approval-note, #approval-dock .inline-approval-error {
        padding: 0; max-height: 2;
    }
    #approval-dock .compact .inline-approval-details { display: none; }
    #approval-diff-box {
        width: 95%; height: 90%; border: round $orange;
        background: $panel; color: $text; padding: 0 1;
    }
    #approval-diff-body { height: 1fr; }
    #approval-diff-body Static { height: auto; }
    #approval-diff-body DiffView { height: auto; }
    #approval-diff-close { height: 3; }
    """
    )

    BINDINGS = [
        Binding("f1", "help", "ayuda"),
        Binding("f3", "inbox", "bandeja"),
        Binding("ctrl+b", "context_panel", "panel", priority=True),
        Binding("ctrl+o", "sessions", "conversaciones", priority=True),
        Binding("f2", "model", "modelo"),
        # Ctrl+E en lugar de F3: la F3 queda libre para la navegacion de
        # pantallas del rediseno (3 = Bandeja, NEXO-7d6 F4). Con priority:
        # Input consume ctrl+e (cursor a fin de linea) si el foco esta en el
        # prompt (#0265 enseno que las teclas globales deben ir primero).
        Binding("ctrl+e", "effort_key", "effort", priority=True),
        Binding("f4", "activity", "actividad"),
        Binding("f5", "diagnostics", "diagnostico"),
        Binding("escape", "escape", "detener/cerrar"),
        Binding("ctrl+c", "interrupt", "detener/salir"),
    ]

    # Las acciones de Nexo conservan las guardas del producto, incluida la salida.
    COMMAND_PALETTE_BINDING = "ctrl+k"
    COMMANDS = {_NexoCommandProvider}

    def __init__(
        self,
        engine: Any = None,
        *,
        engine_factory: Any = None,
        bridge: Any = None,
        conversation_startup: bool = False,
        conversation: str | None = None,
        new: bool = False,
    ) -> None:
        super().__init__()
        self.demo_mode = os.environ.get("NEXO_TUI_DEMO") == "1"
        if self.demo_mode:
            from nexo.terminal.screens.demo import demo_bridge

            bridge = demo_bridge()
            engine = None
            engine_factory = None
        self._init_bridge_state(bridge)
        self._init_turn_control()
        if bridge is not None and engine is None and engine_factory is None:
            # El cliente entrega la referencia hospedada al terminar el arranque.
            engine_factory = bridge.wait_ready
        if engine is None and engine_factory is None:
            raise ValueError("TerminalFaceApp necesita engine o engine_factory")
        self._engine = engine
        self._engine_factory = engine_factory
        self._welcome_card: WelcomeCard | None = None
        self._resize_watch_timer: Any = None
        self._busy = False
        self._effort_level = "none"
        self._phase_pill: PhasePill | None = None  # pildora de fase del turno en vuelo
        # Estado del turno en vuelo.
        self._turn_deadline = 0.0  # time.monotonic() limite del watchdog
        self._queued_turn: str | None = None  # UN mensaje encolado durante _busy
        self._progress_seen = False  # el turno emite fases reales (manda sobre el heartbeat)
        # Borrador en vivo (streaming): un unico widget estable por turno; los
        # tokens llegan en el hilo del worker y se acumulan bajo lock hasta que
        # el hilo UI los vuelca (un flush por rafaga, no por token).
        self._draft_widget: MarkdownMessage | None = None
        self._draft_text = ""
        self._pending_tokens: list[str] = []
        self._tokens_lock = threading.Lock()
        self._flush_scheduled = False
        self._theme_preference = "light" if current_theme().name == "light" else "dark"
        self._conversation_startup = conversation_startup and not self.demo_mode
        self.conversations = ConversationState(
            self, startup=self._conversation_startup, conversation=conversation, new=new
        )
        self._model_targets_by_conv: dict[str, str] = {}
        self.shell = TerminalShell(self)

    # -- composicion ------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield from self.shell.compose()

    def on_mount(self) -> None:
        self.shell.mount()
        if self._conversation_startup:
            self.shell.select("home", focus=False)
        self.query_one("#prompt", Composer).focus()
        chat = self._chat()
        if chat is not None:
            welcome = WelcomeCard()
            self._welcome_card = welcome
            chat.mount(welcome)
        if self.bridge_mode:
            self._start_bridge()
        if self._engine is None:
            # Arranque progresivo: la cara pinta YA y el motor se construye en
            # un hilo propio NO-daemon (el cold-load de torres como torch es
            # hostil a daemon threads). El input queda ACTIVO: el primer mensaje
            # se encola (pseudo-turno de carga, reusa la cola del turno).
            self._set_busy(True)
            self._turn_deadline = 0.0  # la carga no la vigila el watchdog del turno
            self._set_welcome_estado("cargando motor...")
            try:
                pill = self.query_one("#provider-pill", Static)
                pill.update("· conectando...")
                pill.set_class(True, "connecting")
                pill.set_class(False, "offline")
            except NoMatches:
                pass
            threading.Thread(target=self._load_engine, name="nexo-face-engine-load", daemon=False).start()
            return
        self._apply_engine_identity()
        self._set_welcome_estado("listo · escribe tu objetivo")
        self._start_terminal_watch()

    def _start_terminal_watch(self) -> None:
        if self._resize_watch_timer is None:
            self._resize_watch_timer = self.set_interval(1.0, self._maintain_terminal)

    def _maintain_terminal(self) -> None:
        self._resync_terminal_size()
        self._check_turn_watchdog()

    def on_unmount(self) -> None:
        self.conversations.close()
        self.shell.close()
        if self.bridge_mode:
            # El engine pertenece al bridge: cerrar el bridge cierra sus sesiones.
            self._bridge.close()
            return
        close = getattr(self._engine, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:
                LOGGER.warning("Fallo al cerrar conexiones MCP durante teardown: %s", type(exc).__name__)

    def _apply_engine_identity(self) -> None:
        profile = getattr(getattr(self._engine, "project_context", None), "profile", None)
        workspace = str(getattr(profile, "project_name", "") or "")
        override = str(getattr(self._engine, "reasoning_effort_override", "") or "").lower()
        self._effort_level = override if override in _EFFORT_CYCLE else "none"
        scope = getattr(self._engine, "conversation_scope", None)
        target = getattr(scope, "model_target_id", "")
        if isinstance(target, str) and target:
            self.shell.identity.setdefault("model", target)
        self.title = f"Nexo · {workspace}" if workspace else "Nexo"
        if self.screen_stack:
            try:
                self.screen_stack[0].query_one("#workspace", Static).update(workspace)
            except NoMatches:
                pass
        self.shell.paint_identity()

    def _set_welcome_estado(self, estado: str) -> None:
        if self._welcome_card is not None:
            self._welcome_card.set_estado(estado)

    # -- carga del motor en segundo plano (arranque progresivo) ------------

    def _load_engine(self) -> None:
        # Hilo propio: cualquier print del arranque (avisos de config, warnings)
        # corromperia el display de Textual; se captura y se vuelca al chat.
        buffer = io.StringIO()
        try:
            with redirect_stdout(buffer), redirect_stderr(buffer):
                engine = self._engine_factory()
                self._warmup_semantic_backend(engine)
        except Exception as exc:
            self.call_from_thread(self._on_engine_failed, exc)
            return
        self.call_from_thread(self._on_engine_ready, engine, buffer.getvalue())

    @staticmethod
    def _warmup_semantic_backend(engine: Any) -> None:
        """Precalienta el backend de embeddings ANTES de senalar "listo".

        Medido: el cold-load de sentence-transformers (~4s) triplica el coste de
        construir el engine y se disparaba OCULTO dentro del primer turno con
        retrieval (via embedding_store.status()). Absorberlo aqui, donde el
        usuario ya ve "cargando motor...", lo saca de la latencia del primer
        mensaje. Defensivo y plug-and-play: sin backend semantico no falla
        (fallback hash) y un error de warmup jamas tumba la carga del motor.
        """
        try:
            store = getattr(engine, "embedding_store", None)
            status = getattr(store, "status", None)
            if callable(status):
                status()
        except Exception:
            LOGGER.debug("No se pudo consultar estado de embeddings para diagnostico", exc_info=True)
            pass

    def _on_engine_ready(self, engine: Any, boot_output: str) -> None:
        self._engine = engine
        self._set_busy(False)
        self._apply_engine_identity()
        self._set_welcome_estado("listo · escribe tu objetivo")
        if boot_output.strip():
            self._append_assistant(redact_sensitive_text(boot_output.strip()))
        self._start_terminal_watch()
        if self.demo_mode:
            if self._welcome_card is not None:
                self._welcome_card.display = False
            self._append_user("Arregla el login y agrega pruebas")
            self._append_assistant("DEMO · Encontre el fallo. La correccion propuesta espera revision.")
        self._refresh_approvals()
        self.conversations.start()
        try:
            self.query_one("#prompt", Composer).focus()
        except NoMatches:
            return
        queued = self._queued_turn
        self._queued_turn = None
        if queued:
            self._append_user(scrub_secret_arguments(queued))
            self._begin_turn(queued)

    def _on_engine_failed(self, exc: Exception) -> None:
        self._set_busy(False)
        self.shell.boot_failed()
        self._set_welcome_estado("el motor no pudo arrancar")
        self._append_assistant(
            redact_sensitive_text(f"[error] el motor no pudo arrancar: {exc.__class__.__name__}: {exc}")
        )
        try:
            pill = self.query_one("#provider-pill", Static)
            pill.update("● no disponible")
            pill.set_class(False, "connecting")
            pill.set_class(True, "offline")
            # Unica excepcion legitima al "input siempre activo": sin motor no
            # hay a quien enviar el turno.
            self.query_one("#prompt", Composer).disabled = True
        except NoMatches:
            pass
        self.notify("el motor no pudo arrancar", severity="error", timeout=10)

    def on_resize(self, event: events.Resize) -> None:
        if self.query("#root"):
            self.shell.resize()
        for card in self._approval_cards.values():
            card.set_class(event.size.width <= 80 or event.size.height <= 24, "compact")

    def _resync_terminal_size(self) -> None:
        """Mitigacion Windows: el WINDOW_BUFFER_SIZE_EVENT de la consola puede no
        llegar, o llegar con el tamano incorrecto tras maximizar (Textual en
        Windows no activa ENABLE_WINDOW_INPUT en el modo de consola; ademas
        ConPTY tiene un bug documentado que envia el primer evento de resize
        tras restaurar/maximizar con el tamano viejo — microsoft/terminal#1765).
        El layout ya pintado (self.screen.size) queda desincronizado hasta que
        llega un Resize valido.

        OJO (verificado en site-packages/textual/app.py): ``self.console`` es un
        ``rich.Console`` construido con ``file=_NullFile()`` — su ``.size`` NUNCA
        lee el terminal real, solo el default estatico de Rich (80x25). Usar
        ``self.console.size`` aqui forzaria el layout a 80x25 cada segundo.

        NO usar ``shutil.get_terminal_size()`` aqui: la stdlib prioriza
        ``os.environ['COLUMNS']``/``['LINES']`` sobre la consulta real al tty
        cuando esas vars estan presentes (git-bash/MSYS2 -- el shell primario de
        este entorno --, WSL, tmux las exportan congeladas al tamano de
        lanzamiento). Con ``shutil``, cada resize REAL del usuario quedaba
        revertido ~1s despues al tamano de lanzamiento (self-sabotage,
        verificado). ``os.get_terminal_size(sys.__stdout__.fileno())`` consulta
        el descriptor real del tty, ignora esas vars, y es igual de inmune al
        ``redirect_stdout`` global que usa ``_load_engine`` durante la carga
        (ese redirect reasigna el atributo Python ``sys.stdout``, no el
        descriptor de archivo del sistema operativo). Si el tty no es
        detectable (``sys.__stdout__`` ausente, o ``os.get_terminal_size``
        lanza), no hacemos nada: mejor inaccion que forzar un tamano inventado.
        """
        try:
            cached = self.screen.size
        except ScreenStackError:
            # El timer puede entregar un ultimo tick mientras run_test/app.exit
            # desmonta la pantalla. El teardown no necesita resincronizacion.
            return
        try:
            stdout = sys.__stdout__
            if stdout is None:
                return
            live = os.get_terminal_size(stdout.fileno())
        except (AttributeError, ValueError, OSError):
            return
        if live.columns > 0 and live.lines > 0 and (live.columns, live.lines) != (cached.width, cached.height):
            self.post_message(events.Resize.from_dimensions((live.columns, live.lines), None))

    def _set_busy(self, value: bool) -> None:
        """Unico punto de escritura de self._busy: ademas alterna la clase CSS
        "busy" en #root para atenuar (opacity, ver CSS) los controles que
        RECHAZAN con _notify_busy() durante un turno (model-btn, effort-bar,
        approve/reject, panel Config) -- proactivo en vez de solo reactivo:
        antes el unico feedback de "ocupado" era el notify() DESPUES del
        click, sin ninguna senal visual previa. el compositor quedan FUERA
        (encolan durante busy, no rechazan; serian una senal enganosa)."""
        self._busy = value
        if self.screen_stack and isinstance(self.screen, ConversationsModal):
            self.screen.refresh_rows()
        self.shell.chat.controls.refresh_chips()
        if not value:
            self._reset_turn_control()  # sin turno en vuelo no queda nada por detener
        try:
            self.query_one("#root", Vertical).set_class(value, "busy")
        except NoMatches:
            pass

    # -- embudo de comandos ----------------------------------------------

    def _chat(self) -> VerticalScroll | None:
        """Contenedor de chat, o None si el DOM ya no existe (p.ej. en shutdown).

        Una respuesta puede llegar por ``call_from_thread`` justo cuando la app se
        esta cerrando; querer montar en un DOM desmontado no debe tumbar la app
        (mismo principio que _apply_refresh: un callback de UI nunca tumba la app).
        """
        try:
            return self.query_one("#chat", VerticalScroll)
        except NoMatches:
            return None

    def _prune_chat(self, chat: VerticalScroll) -> None:
        """Poda los mensajes mas antiguos al superar el limite de scrollback.

        Sin limite, el layout del VerticalScroll crece con cada mensaje y una
        sesion larga degrada progresivamente todo el render. La pildora de fase
        en vuelo y las aprobaciones pendientes nunca se podan.
        """
        excess = len(chat.children) - _CHAT_SCROLLBACK_MAX_NODES
        if excess <= 0:
            return
        for child in list(chat.children[:excess]):
            if child is self._phase_pill or child is self._draft_widget or isinstance(child, InlineApprovalCard):
                continue
            try:
                child.remove()
            except Exception:
                LOGGER.debug("No se pudo retirar widget durante teardown", exc_info=True)
                pass

    def _scroll_chat_end(self, chat: VerticalScroll) -> None:
        # El mount de un widget se completa tras el proximo refresh: hacer scroll
        # inmediato deja el ultimo mensaje fuera de vista (autoscroll no fiable).
        self.call_after_refresh(chat.scroll_end, animate=False)

    def _append_user(self, text: str) -> None:
        chat = self._chat()
        if chat is None:
            return
        chat.mount(ChatMessage(f"tu > {text}", classes="user"))
        self._prune_chat(chat)
        self._scroll_chat_end(chat)

    def _mount_phase_pill(self) -> None:
        """Monta la pildora de fase del turno en vuelo (se retira con la respuesta).

        Arranca en 'procesando...'; el heartbeat (fuera del hilo UI) actualiza el
        texto con la fase real. No lee el runtime aqui para no bloquear el hilo UI.
        """
        chat = self._chat()
        if chat is None:
            return
        pill = PhasePill("● procesando...", classes="phase")
        self._phase_pill = pill
        chat.mount(pill)
        self._scroll_chat_end(chat)

    def _remove_phase_pill(self) -> None:
        pill = self._phase_pill
        self._phase_pill = None
        if pill is not None:
            try:
                pill.remove()
            except Exception:
                LOGGER.debug("No se pudo retirar indicador durante teardown", exc_info=True)
                pass

    def _notify_busy(self) -> None:
        # Feedback SIEMPRE: un control ignorado en silencio parece un boton roto.
        self.notify("hay un turno en curso", severity="warning", timeout=3)

    def _run_command(self, cmd: str, *, show_chat: bool = True) -> None:
        """Embudo unico de controles: eco como turno de usuario y procesa.

        Boton y texto tecleado son indistinguibles para el backend: ambos terminan
        al bridge via _begin_turn. Se hace scrub del eco por si el comando
        llevara argumentos sensibles.
        """
        if self._handle_credential_input(cmd):
            return
        if self._busy:
            self._notify_busy()
            return
        if not self.conversations.may_send:
            self.notify("Abre una conversacion antes de enviar", severity="warning")
            return
        if show_chat:
            self.shell.select("chat", focus=False)
        self._append_user(scrub_secret_arguments(cmd))
        self._begin_turn(cmd)

    def submit_chat_text(self, value: str) -> bool:
        """Acepta un texto para un turno o la cola; False conserva el borrador."""
        text = value.strip()
        if not text:
            return False
        if self._handle_credential_input(text):
            return True
        if self._turn_in_flight() and self._is_stop_command(text):
            self.request_stop_turn()
            return True
        if text == "/sessions":
            self.action_sessions()
            return True
        if text == "/new":
            if self._busy or self.conversations.pending or not self.conversations.catalog_ready:
                self.notify("Espera a que la conversacion y el catalogo esten listos", severity="warning")
                return False
            return self.conversations.create()
        if not self.conversations.may_send:
            self.notify("Abre una conversacion antes de enviar", severity="warning")
            return False
        if self.shell.active == "home" and self.conversations.manages_chat:
            return self.conversations.create(first_message=text)
        if self._busy:
            if self._queued_turn is not None:
                self.notify("ya hay un mensaje en cola", severity="warning", timeout=3)
                return False
            self._queued_turn = text
            self.shell.select("chat", focus=False)
            self.notify("mensaje en cola para el siguiente turno", timeout=3)
            return True
        self.shell.select("chat", focus=False)
        self._append_user(scrub_secret_arguments(text))
        self._begin_turn(text)
        return True

    def _handle_credential_input(self, text: str) -> bool:
        parts = text.split(maxsplit=3)
        if len(parts) < 2 or parts[0].lower() != "/keys" or parts[1].lower() not in {"set", "add", "edit", "update"}:
            return False
        if len(parts) > 3:
            self.notify(
                "Valores inline retirados. Usa Ajustes > Credenciales para guardar el secreto.", severity="warning"
            )
        else:
            self._open_credential_editor(parts[2] if len(parts) == 3 else "")
        return True

    def _open_credential_editor(self, name: str) -> None:
        """Pide la clave en un modal oculto y envia credentials.set fuera del chat."""
        if self.demo_mode:
            self.notify("Credenciales no disponibles en demo")
            return
        if self._busy:
            self._notify_busy()
            return
        if self._bridge is None:
            self.notify("Bridge no disponible para guardar credenciales", severity="error", timeout=4)
            return
        from nexo.terminal.credentials_ui import CredentialSecretModal

        def _handle(payload: tuple[str, str] | None) -> None:
            if payload is None:
                self.notify("Gestion de credencial cancelada", timeout=3)
                return
            cred_name, secret = payload
            try:
                scope = str(self._bridge.active_conversation_id)
                self._bridge.send(
                    "credentials.set",
                    conversation_id=scope,
                    credential_name=cred_name,
                    secret=secret,
                )
            except Exception as exc:  # noqa: BLE001
                del secret
                self.notify(f"No se pudo guardar {cred_name}: {type(exc).__name__}", severity="error", timeout=4)
                return
            del secret
            self.notify(f"Credencial {cred_name} enviada de forma segura", timeout=3)

        self.push_screen(CredentialSecretModal(initial_name=name, lock_name=True), _handle)

    def _start_turn_ui(self) -> None:
        """Arranque visual y de cancelacion compartido por chats y decisiones de job."""
        self._set_busy(True)
        self._begin_turn_control()
        self._turn_deadline = time.monotonic() + _TURN_WATCHDOG_SECONDS
        self._progress_seen = False
        with self._tokens_lock:
            self._pending_tokens.clear()
            self._flush_scheduled = False
        self._mount_phase_pill()

    def _begin_turn(self, text: str) -> None:
        # Serializa los turnos con _busy (el runtime no es reentrante), pero el
        # input queda ACTIVO: lo tecleado durante el turno se encola (1 slot).
        # Deshabilitar la entrada dejaba la cara muerta si un turno se colgaba.
        self._start_turn_ui()
        self._bridge_send_chat(text)

    # -- borrador en vivo (streaming) --------------------------------------

    def _flush_draft(self) -> None:
        # Hilo UI: vuelca la rafaga de tokens acumulada al widget del borrador.
        with self._tokens_lock:
            chunk = "".join(self._pending_tokens)
            self._pending_tokens.clear()
            self._flush_scheduled = False
        if not chunk:
            return
        chat = self._chat()
        if chat is None:
            return
        if self._draft_widget is None:
            draft = MarkdownMessage("", classes="assistant draft")
            self._draft_widget = draft
            chat.mount(draft)
        self._draft_text += chunk
        self._draft_widget.update_text(self._draft_text)
        self._scroll_chat_end(chat)

    def _reset_draft(self, *, keep_widget: bool = False) -> None:
        with self._tokens_lock:
            self._pending_tokens.clear()
        self._draft_text = ""
        widget = self._draft_widget
        if keep_widget and widget is not None:
            widget.update_text("")
            return
        self._draft_widget = None
        if widget is not None:
            try:
                widget.remove()
            except Exception:
                LOGGER.debug("No se pudo retirar borrador durante teardown", exc_info=True)
                pass

    def _on_progress_ui(self, stage: str, message: str, iteration: int) -> None:
        # Hilo UI: fase REAL del turno en la pildora. Manda sobre el heartbeat.
        self._progress_seen = True
        if self._stop_requested:
            return  # ya se esta deteniendo: la pildora se queda en "deteniendo el turno..."
        if self._phase_pill is not None:
            label = " · ".join(part for part in (stage, message) if part) or "procesando..."
            if iteration > 0:
                label = f"{label} [{iteration}]"
            self._phase_pill.update(f"● {label}")

    def _check_turn_watchdog(self) -> None:
        # Corre en el mantenimiento de la terminal (hilo UI). Pasado el limite solo AVISA: el
        # worker no puede matarse (hilo no-daemon) y liberar la cara dejaba lanzar un
        # segundo engine.process solapado con el primero (PJM#0252, NEXO-sv7.2). La
        # salida es DETENER el turno (Esc dos veces, /cancel o Ctrl+C), no soltarlo.
        if not self._busy or self._turn_deadline <= 0.0:
            return
        if time.monotonic() < self._turn_deadline:
            return
        self._watchdog_notice()

    # -- respuesta ----------------------------------------------------------

    def _append_assistant(self, response: str) -> None:
        chat = self._chat()
        if chat is None:
            return
        chat.mount(MarkdownMessage(response, classes="assistant"))
        self._prune_chat(chat)
        self._scroll_chat_end(chat)

    def _show_response(self, response: str) -> None:
        draft = self._draft_widget
        self._draft_widget = None
        self._reset_draft()
        self._remove_phase_pill()
        if draft is not None and response:
            draft.update_text(response)
            draft.remove_class("draft")
        else:
            if draft is not None:
                draft.remove()
            if response:
                self._append_assistant(response)
        chat = self._chat()
        if chat is not None:
            self._prune_chat(chat)
            self._scroll_chat_end(chat)
        self._set_busy(False)
        self._turn_deadline = 0.0
        self._apply_engine_identity()
        self.shell.paint_identity()
        try:
            prompt = self.query_one("#prompt", Composer)
        except NoMatches:
            return
        prompt.focus()
        queued = self._queued_turn
        self._queued_turn = None
        if queued:
            self._append_user(scrub_secret_arguments(queued))
            self._begin_turn(queued)

    # -- controles del sidebar / topbar ----------------------------------

    @on(Button.Pressed, "#model-btn")
    def _on_model_button(self, event: Button.Pressed) -> None:
        self.action_model()

    @on(Button.Pressed, "#effort-bar")
    def _on_effort_button(self, event: Button.Pressed) -> None:
        self.action_effort()

    def on_terminal_bridge_event(self, message: TerminalBridgeEvent) -> None:
        message.prevent_default()
        event = message.event
        if self.conversations.receive(event):
            return
        if event.get("conversation_id") and self._bridge is not None:
            try:
                current = self.conversations.active or self._bridge.active_conversation_id
                if event["conversation_id"] != current:
                    return
            except RuntimeError:
                return
        if self.shell.chat.controls.consume_catalog_error(event):
            return
        request_id = str(event.get("id", ""))
        if request_id in self.shell.requests.retired_ids:
            return
        if request_id not in self.shell.requests.pending:
            BridgeTurnsMixin.on_terminal_bridge_event(self, message)
        self.shell.handle_event(event)
        route_recovery_event(self, event)
        from nexo.terminal.screens.models import notify_models

        notify_models(self, event)

    def on_key(self, event: events.Key) -> None:
        if self.shell.navigate_number(event.key):
            event.prevent_default()
            event.stop()

    @on(Button.Pressed, ".nav-item")
    def _on_section(self, event: Button.Pressed) -> None:
        self.shell.select((event.button.id or "")[4:])

    @on(Button.Pressed, "#inbox-count")
    def _on_inbox(self) -> None:
        self.action_inbox()

    @on(Button.Pressed, "#composer-actions Button")
    def _on_composer_action(self, event: Button.Pressed) -> None:
        for action in composer_actions():
            if event.button.id == f"composer-{action.id}" and action.enabled(self):
                action.action(self)

    def action_inbox(self) -> None:
        self.shell.select("inbox")

    def action_sessions(self) -> None:
        if len(self.screen_stack) == 1:
            self.push_screen(ConversationsModal())

    def bind_active_conversation(self, conversation_id: str) -> None:
        engine = getattr(self._bridge, "bind_chat", lambda _: None)(conversation_id)
        if engine is not None:
            self._engine = engine
        self._bridge_turn_id = ""
        self._bridge_final_text = ""
        self._bridge_draft_seq = 0
        self._bridge_chat_pending = False
        self._welcome_card = None
        self.shell.chat.render_history([], reset=True)
        self._approval_inventory_invalid = False
        self._approval_tracker.apply_list(())
        self._approval_decisions.clear()
        self._approval_open_key = ""
        self._sync_approval_cards()
        self._apply_engine_identity()
        self.shell.paint_identity()
        self._refresh_approvals()

    def show_open_conversation(self) -> None:
        if isinstance(self.screen, ConversationsModal):
            self.screen.dismiss()
        self.shell.select("chat", focus=False)
        self.shell.chat.controls.editor.focus()

    def action_response_mode(self) -> None:
        if self.conversations.modes_enabled and self.conversations.ready and not self._busy:
            self.push_screen(
                ConversationModeModal(),
                lambda mode: self.conversations.set_mode(mode) if mode is not None else None,
            )

    def action_context_panel(self) -> None:
        self.shell.toggle_panel()

    # -- acciones (teclas / paleta) --------------------------------------

    def action_command_palette(self) -> None:
        if self.use_command_palette and not CommandPalette.is_open(self):
            self.push_screen(
                CommandPalette(placeholder="Buscar pantallas, acciones y comandos...", id="--command-palette")
            )

    def action_help(self) -> None:
        self._run_command("/help")

    def action_model(self) -> None:
        from nexo.terminal.screens.models import open_models

        open_models(self)

    def get_css_variables(self) -> dict[str, str]:
        """Expone los tokens Nexo a DEFAULT_CSS de pantallas y modales."""
        variables = super().get_css_variables()
        pref = getattr(self, "_theme_preference", None)
        theme: TerminalTheme = LIGHT if pref == "light" else (DARK if pref in {"dark", "system"} else current_theme())
        variables.update(
            {
                "bg": theme.bg,
                "panel": theme.panel,
                "panel2": theme.panel2,
                "panel3": theme.panel3,
                "line": theme.line,
                "line2": theme.line2,
                "text": theme.text,
                "muted": theme.muted,
                "dim": theme.dim,
                "accent": theme.accent,
                "green": theme.ok,
                "orange": theme.warn,
                "red": theme.bad,
                "main": theme.main,
                "s3": theme.s3,
                "accw": theme.accw,
                "accf": theme.accf,
                "onf": theme.onf,
                "okw": theme.okw,
                "warnw": theme.warnw,
                "badw": theme.badw,
                "add": theme.add,
                "del": theme.delete_bg,
                "scrim": theme.scrim,
            }
        )
        return variables

    def apply_terminal_theme(self, mode: str) -> str:
        """Cambia en vivo entre el tema oscuro y claro usando los tokens Nexo."""
        normalized = mode.strip().lower()
        if normalized not in {"dark", "light", "system"}:
            normalized = "dark"
        self._theme_preference = normalized
        target_theme = LIGHT if normalized == "light" else DARK
        self.theme = "textual-light" if target_theme is LIGHT else "textual-dark"
        prefix = _css_vars(_FACE_THEME)
        css_body = APP_CSS[len(prefix) :] if APP_CSS.startswith(prefix) else APP_CSS
        for key, source in list(self.stylesheet.source.items()):
            if "TerminalFaceApp.CSS" in key:
                self.stylesheet.add_source(
                    _css_vars(target_theme) + css_body,
                    read_from=key,
                    is_default_css=source.is_defaults,
                    tie_breaker=source.tie_breaker,
                    scope=source.scope,
                )
        self.stylesheet.reparse()
        self.refresh_css(animate=False)
        return target_theme.name

    def action_effort_key(self) -> None:
        # Ctrl+E es prioritario para ganarle al Input del prompt. Con un modal abierto
        # (p. ej. la clave de una credencial) vuelve a ser tecla de edicion: se salta la
        # accion y sigue su camino hacia el modal en vez de lanzar un /effort por detras.
        if len(self.screen_stack) > 1:
            raise SkipAction
        self.action_effort()

    def action_effort(self) -> None:
        if self.conversations.manages_chat:
            self.conversations.cycle_effort()
            return
        if self._busy:
            self._notify_busy()
            return
        try:
            index = _EFFORT_CYCLE.index(self._effort_level)
        except ValueError:
            index = 0
        nivel = _EFFORT_CYCLE[(index + 1) % len(_EFFORT_CYCLE)]
        self._run_command(f"/effort {nivel}")

    def action_activity(self) -> None:
        self.shell.select("activity")

    def action_diagnostics(self) -> None:
        from nexo.terminal.screens.diagnostics import open_diagnostics

        open_diagnostics(self)

    def action_escape(self) -> None:
        # Esc cierra modales y, con un turno en vuelo, dos Esc seguidos lo detienen
        # (el primero solo avisa). Nunca sale de la app: un Esc reflejo (limpiar el
        # input, cancelar un menu) no debe tirar la sesion entera.
        if len(self.screen_stack) > 1:
            self.pop_screen()
            return
        self.shell.chat.controls.close_completion()
        if self._turn_in_flight():
            self._escape_stop_turn()
            return
        try:
            self.query_one("#prompt", Composer).focus()
        except NoMatches:
            pass

    def action_interrupt(self) -> None:
        # Ctrl+C: con un turno en vuelo la primera pulsacion lo DETIENE; la segunda
        # (el turno aun parandose) cae en la salida, que pide confirmacion. Sin turno
        # es salir. Ctrl+Q sigue siendo salir sin detener nada (action_quit).
        if self._turn_in_flight() and not self._stop_requested:
            self.request_stop_turn()
            return
        self.action_quit()

    def action_quit(self) -> None:  # type: ignore[override]
        # Salida. Con un turno en vuelo pide confirmacion: el worker del turno es un
        # hilo no-daemon y bloquea el cierre real.
        if isinstance(self.screen, ConfirmExitModal):
            return  # ya se esta pidiendo la confirmacion: no apilar otra
        if not self._busy:
            self.exit()
            return

        def _handle(confirmed: bool | None) -> None:
            if confirmed:
                self.exit()

        self.push_screen(ConfirmExitModal(), _handle)


def run_textual_face(*, conversation: str | None = None, new: bool = False) -> int:
    """Lanza Textual con el bridge in-process y carga progresiva del motor."""
    bridge = TerminalBridgeClient(production_multiplexer_factory())
    TerminalFaceApp(bridge=bridge, conversation_startup=True, conversation=conversation, new=new).run()
    return 0
