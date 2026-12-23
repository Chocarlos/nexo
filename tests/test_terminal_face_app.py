"""Cara Textual de 2 columnas: helpers puros + flujos reales via Pilot.

Textual esta siempre presente en dev/CI y ``nexo.terminal.app`` SOLO se importa
con Textual instalado (``terminal_face.run_terminal_face`` lo carga perezosamente),
asi que estos tests corren Pilot real (``App.run_test``) sin stubs fragiles de
``sys.modules``. Los helpers de los modulos propios se prueban como
unidades puras (no necesitan Textual).

Preservan la intencion de la suite anterior: montar sin error, enviar input ->
engine.process, input vacio ignorado, secret modal + reenvio inline, scrub/redaccion
del eco, _busy como no-op, y error del worker que no tumba la app. Anaden la
superficie nueva: aprobacion no-strict / strict (sin bypass del token), rechazo,
selector de modelo, ciclado de effort y cambio de pestana sin backend.
"""

from __future__ import annotations

import asyncio
import importlib.util
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from nexo.terminal.widgets.composer import Composer
from tests.textual_pilot_utils import PilotTestCase, chat_texts

_HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _fake_engine() -> MagicMock:
    """Engine mock con la superficie que la cara consume en vivo."""
    engine = MagicMock()
    engine.event_bus = None
    engine.mode = "programacion"
    engine.pending_action = None
    engine.pending_patch = None
    engine.turn_count = 0
    engine.settings = None
    engine.reasoning_effort_override = "none"
    engine.project_context.profile = SimpleNamespace(
        project_name="demo",
        root_path="/tmp/demo",
        data_dir=None,
    )
    engine.model_caller.runtime_snapshot.return_value = {
        "active": {"alias": "local_default", "provider": "ollama"},
        "providers": [{"provider": "ollama", "available": True}],
        "selection": {"mode": "auto"},
    }
    engine.model_registry.aliases.return_value = ("local_default", "cloud_big")
    engine.agent_runtime = None
    engine.process.return_value = "hecho"
    return engine


def _bridge_test_app(engine=None, *, engine_factory=None):
    """Usa el despachador de produccion con un engine controlado por la prueba."""
    from pathlib import Path

    from nexo.bridge.multiplexer import BridgeMultiplexer
    from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScope
    from nexo.terminal.app import TerminalFaceApp
    from nexo.terminal.bridge_client import TerminalBridgeClient, _Started

    def factory(emit):
        selected = engine
        if selected is None:
            assert engine_factory is not None
            selected = engine_factory()
        selected.pending_plan = None
        selected.conversation_scope = ConversationScope(CLI_CONVERSATION_ID, Path.cwd())
        selected.conversation_scope_store = None
        mux = BridgeMultiplexer(lambda _: selected, emit, initial_conversation_id=CLI_CONVERSATION_ID)
        return _Started(mux, selected)

    return TerminalFaceApp(engine, bridge=TerminalBridgeClient(factory))


async def _wait_for_screen(app, pilot, screen_type, *, timeout: float = 10.0) -> None:
    """Espera (con plazo) a que el screen activo sea ``screen_type``.

    ``push_screen`` es asincrono: tras ``Button.press()`` el mensaje del boton y el
    push del modal pueden necesitar varios ciclos del bucle, mas aun con la maquina
    cargada (ProjectMem #0011). Se espera por tiempo, no por numero de pausas.
    """
    deadline = time.monotonic() + timeout
    while not isinstance(app.screen, screen_type) and time.monotonic() < deadline:
        await pilot.pause(0.02)


async def _wait_for_selector(app, pilot, selector: str, *, timeout: float = 10.0) -> None:
    """Espera (con plazo) a que ``selector`` exista en el screen activo.

    Que el modal ya sea el screen activo no garantiza que sus hijos esten
    montados: bajo carga ``compose`` puede tardar mas (ProjectMem #0011).
    """
    deadline = time.monotonic() + timeout
    while not app.screen.query(selector) and time.monotonic() < deadline:
        await pilot.pause(0.02)


async def _wait_until(pilot, predicate, *, timeout: float = 20.0) -> None:
    """Espera (con plazo) a que ``predicate()`` sea verdadero (sync de paneles en carga)."""
    deadline = time.monotonic() + timeout
    await pilot.pause(0.02)
    while True:
        try:
            if predicate():
                return
        except Exception:  # noqa: BLE001 - el widget puede no estar listo aun
            pass
        if time.monotonic() >= deadline:
            raise AssertionError("La condicion observable de la UI no llego antes del plazo")
        await pilot.pause(0.02)


# Tope de seguridad de la factory lenta controlada por el test (no es una espera).
_FACTORY_RELEASE_SAFETY_SECONDS = 120.0


def _deadline_ticks(timeout: float = 10.0):
    """Itera hasta ``timeout`` segundos de reloj (no un numero fijo de pausas).

    Los sondeos ``for _ in range(N): await pilot.pause(0.05)`` daban 2-3 s de
    presupuesto y fallaban con la maquina cargada (ProjectMem #0011, #0019).
    Cada bucle conserva su cuerpo y su ``break``; solo cambia el limite.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        yield


def _processed_texts(engine) -> list:
    """Textos que llegaron a engine.process (el embudo pasa ademas los callbacks
    de progreso/streaming como kwargs; aqui solo importa el texto del turno)."""
    return [call.args[0] for call in engine.process.call_args_list]


def _rendered_text(renderable: object) -> str:
    """Texto plano de un renderable Rich (Table/Group/Text) o de un str/None.

    Se captura el render real para no comparar el repr del objeto.
    """
    if renderable is None:
        return ""
    if isinstance(renderable, str):
        return renderable
    from rich.console import Console

    console = Console(width=200, no_color=True, force_terminal=False, legacy_windows=False)
    with console.capture() as capture:
        console.print(renderable)
    return capture.get()


async def _wait_for_processed(engine, pilot, expected_count: int = 1, *, timeout: float = 10.0) -> None:
    """Espera el efecto observable de un turno disparado por UI.

    En Textual, ``Button.press()`` publica un mensaje; el worker puede nacer uno
    o mas ticks despues. Esperar solo ``workers.wait_for_complete()`` justo tras
    el press puede correr antes de que el worker exista.
    """
    for _ in _deadline_ticks(timeout):
        if len(_processed_texts(engine)) >= expected_count:
            return
        await pilot.pause(0.05)


def _with_pending_job(engine: MagicMock, job: object) -> MagicMock:
    """Cablea un agent_runtime mock con una aprobacion pendiente ``job``."""
    snapshot = SimpleNamespace(
        active_status="awaiting_approval",
        active_objective="objetivo",
        active_phase="",
        active_mode="",
        mission_todos=(),
        progress_percent=0,
        pending_approvals_count=1,
    )
    runtime = MagicMock()
    runtime.get_status.return_value = snapshot
    # Contrato real del runtime: la cara deriva las pendientes de list_jobs (una
    # sola lectura); pending_approvals() queda vacio para que el harness ligero
    # _bridge_test_app no bloquee REQ_CHAT en modo recovery sin puerto de aprobacion.
    runtime.list_jobs.return_value = [job]
    runtime.pending_approvals.return_value = []
    runtime.active_job_id = getattr(job, "job_id", "")
    engine.agent_runtime = runtime
    return engine


class WaitConditionTests(PilotTestCase):
    async def test_condicion_lista_tras_pause_lento_no_falla_por_plazo(self) -> None:
        pilot = SimpleNamespace(pause=AsyncMock())
        with patch(f"{__name__}.time.monotonic", side_effect=[0.0, 20.0]):
            await _wait_until(pilot, lambda: True, timeout=10.0)
        pilot.pause.assert_awaited_once_with(0.02)

    async def test_condicion_ausente_al_vencer_plazo_falla(self) -> None:
        pilot = SimpleNamespace(pause=AsyncMock())
        with patch(f"{__name__}.time.monotonic", side_effect=[0.0, 20.0]):
            with self.assertRaisesRegex(AssertionError, "condicion observable"):
                await _wait_until(pilot, lambda: False, timeout=10.0)
        pilot.pause.assert_awaited_once_with(0.02)


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class MountAndInputTests(PilotTestCase):
    async def test_mounts_and_processes_input(self) -> None:

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "arregla el login"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda engine=engine: _processed_texts(engine) == ["arregla el login"])
        self.assertEqual(_processed_texts(engine), ["arregla el login"])

    async def test_composer_envia_varias_lineas(self) -> None:

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            await pilot.press("u", "n", "o", "ctrl+j", "d", "o", "s", "enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda engine=engine: _processed_texts(engine) == ["uno\ndos"])
        self.assertEqual(_processed_texts(engine), ["uno\ndos"])

    async def test_empty_input_is_ignored(self) -> None:

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "   "
            await pilot.press("enter")
            await pilot.pause()
            await app.workers.wait_for_complete()
        engine.process.assert_not_called()

    async def test_response_renders_text_and_code_blocks(self) -> None:

        from nexo.terminal.widgets.markdown_message import MarkdownMessage

        engine = _fake_engine()
        engine.process.return_value = "hola\n```python\nprint(1)\n```\nfin"
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "muestra codigo"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda: bool(app.query(MarkdownMessage)))
            response = app.query_one(MarkdownMessage)
            self.assertIn("print(1)", _rendered_text(response.renderable))
            self.assertNotIn(chr(96) * 3, _rendered_text(response.renderable))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class ControlsTests(PilotTestCase):
    async def test_f2_opens_models_screen_not_global_backend(self) -> None:
        from textual.widgets import Button

        from nexo.terminal.screens.models import ModelsScreen

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            await pilot.press("f2")
            await _wait_for_screen(app, pilot, ModelsScreen)
            self.assertIsInstance(app.screen, ModelsScreen)
            app.screen.query_one("#mdl-nav-back", Button).press()
            await _wait_until(pilot, lambda app=app: len(app.screen_stack) == 1)
        engine.process.assert_not_called()

    async def test_model_button_opens_models_screen(self) -> None:
        from textual.widgets import Button

        from nexo.terminal.screens.models import ModelsScreen

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app.query_one("#model-btn", Button).press()
            await _wait_for_screen(app, pilot, ModelsScreen)
            self.assertIsInstance(app.screen, ModelsScreen)
        engine.process.assert_not_called()

    async def test_effort_key_cycles_level(self) -> None:

        engine = _fake_engine()
        engine.reasoning_effort_override = "medium"  # nivel efectivo del snapshot
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            await pilot.press("ctrl+e")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda engine=engine: _processed_texts(engine) == ["/effort high"])
        self.assertEqual(_processed_texts(engine), ["/effort high"])

    async def test_f4_abre_actividad_sin_lanzar_un_turno(self) -> None:
        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            await pilot.press("f4")
            self.assertEqual(app.shell.active, "activity")
        engine.process.assert_not_called()

    async def test_f5_abre_diagnostico_sin_lanzar_un_turno(self) -> None:
        from nexo.terminal.screens.diagnostics import DiagnosticsScreen

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: not app._busy)
            await pilot.press("f5")
            await _wait_until(pilot, lambda: isinstance(app.screen, DiagnosticsScreen))
        engine.process.assert_not_called()

    async def test_ctrl_e_con_modal_abierto_no_cambia_el_esfuerzo(self) -> None:
        # Ctrl+E es prioritario (le gana al Input del prompt), pero con un modal abierto es
        # tecla de edicion: no debe lanzar un /effort por detras (p. ej. al teclear una clave).
        from nexo.terminal.app import TerminalFaceApp
        from nexo.terminal.screens.modals import ConfirmExitModal

        engine = _fake_engine()
        engine.reasoning_effort_override = "medium"
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app.push_screen(ConfirmExitModal())
            await _wait_for_screen(app, pilot, ConfirmExitModal)
            await pilot.press("ctrl+e")
            await pilot.pause(0.2)
            await app.workers.wait_for_complete()
        self.assertEqual(_processed_texts(engine), [])

    async def test_effort_boton_es_clicable(self) -> None:
        # Regresion: #effort-bar era un Static plano sin click handler, al lado
        # de #model-btn que SI es clicable -- de ahi la sensacion de "no
        # interactivo". Ahora es un Button real con el mismo embudo que Ctrl+E.
        from textual.widgets import Button

        engine = _fake_engine()
        engine.reasoning_effort_override = "medium"
        app = _bridge_test_app(engine)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            btn = app.query_one("#effort-bar", Button)
            btn.press()
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda engine=engine: _processed_texts(engine) == ["/effort high"])
        self.assertEqual(_processed_texts(engine), ["/effort high"])

    async def test_effort_boton_muestra_nivel(self) -> None:
        from textual.widgets import Button

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        engine.reasoning_effort_override = "high"
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            await app.workers.wait_for_complete()
            btn = app.query_one("#effort-bar", Button)
            self.assertIn("high", str(btn.label))

    async def test_effort_boton_busy_notifica_sin_encolar(self) -> None:
        from textual.widgets import Button

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app._busy = True
            btn = app.query_one("#effort-bar", Button)
            btn.press()
            await pilot.pause()
            await app.workers.wait_for_complete()
        engine.process.assert_not_called()

    async def test_tab_switch_to_settings_appearance_no_backend_call(self) -> None:
        from textual.widgets import Button, ContentSwitcher

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app.shell.select("settings")
            app.query_one("#st-nav-appearance", Button).press()
            switcher = app.query_one("#st-work", ContentSwitcher)
            await _wait_until(pilot, lambda: switcher.current == "st-pane-appearance")
            self.assertEqual(switcher.current, "st-pane-appearance")
        engine.process.assert_not_called()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class SecretModalFlowTests(PilotTestCase):
    async def test_keys_set_opens_masked_modal_without_chat_leak(self) -> None:
        from textual.widgets import Input

        from nexo.terminal.credentials_ui import CredentialSecretModal

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        with patch.object(app._bridge, "send", wraps=app._bridge.send) as send_spy:
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "/keys set OPENAI_API_KEY"
                await pilot.press("enter")
                await _wait_for_screen(app, pilot, CredentialSecretModal)
                self.assertIsInstance(app.screen, CredentialSecretModal)
                secret = app.screen.query_one("#cred-secret-input", Input)
                secret.value = "sk-secreto-999"
                await pilot.press("enter")
                await _wait_until(pilot, lambda app=app: len(app.screen_stack) == 1)
                await _wait_until(
                    pilot,
                    lambda: any(c.args and c.args[0] == "credentials.set" for c in send_spy.call_args_list),
                )
        engine.process.assert_not_called()
        cred_call = next(c for c in send_spy.call_args_list if c.args and c.args[0] == "credentials.set")
        self.assertEqual(cred_call.kwargs["credential_name"], "OPENAI_API_KEY")
        self.assertEqual(cred_call.kwargs["secret"], "sk-secreto-999")

    async def test_cancel_modal_does_not_set(self) -> None:

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "/keys set OPENAI_API_KEY"
            await pilot.press("enter")
            await _wait_until(pilot, lambda app=app: not app._busy)
            await pilot.press("escape")
            await pilot.pause()
            await app.workers.wait_for_complete()
        engine.process.assert_not_called()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class BusyVisualIndicatorTests(PilotTestCase):
    """Indicador PROACTIVO de "ocupado" (Q6): _set_busy es el UNICO punto de
    escritura de self._busy y alterna la clase CSS "busy" en #root."""

    async def test_set_busy_alterna_la_clase_en_root(self) -> None:
        from textual.containers import Vertical

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            root = app.query_one("#root", Vertical)
            self.assertNotIn("busy", root.classes)
            app._set_busy(True)
            self.assertIn("busy", root.classes)
            self.assertTrue(app._busy)
            app._set_busy(False)
            self.assertNotIn("busy", root.classes)
            self.assertFalse(app._busy)

    async def test_turno_real_activa_y_desactiva_busy(self) -> None:
        import threading

        from textual.containers import Vertical

        release = threading.Event()
        started = threading.Event()

        def _blocking_process(text, progress_callback=None, stream_callback=None):
            started.set()
            release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS)
            return "hecho"

        engine = _fake_engine()
        engine.process = _blocking_process
        app = _bridge_test_app(engine)
        try:
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                root = app.query_one("#root", Vertical)
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "hola"
                await pilot.press("enter")
                for _ in _deadline_ticks():
                    await pilot.pause(0.05)
                    if started.is_set():
                        break
                self.assertTrue(started.is_set(), "el turno nunca arranco")
                self.assertIn("busy", root.classes)  # turno EN VUELO, worker bloqueado
                release.set()
                await _wait_until(pilot, lambda: not app._busy)
                self.assertNotIn("busy", root.classes)
        finally:
            release.set()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class TurnSafetyTests(PilotTestCase):
    async def test_busy_ignores_new_input(self) -> None:

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app._busy = True  # turno en vuelo
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "no deberia procesarse"
            await pilot.press("enter")
            await pilot.pause()
            await app.workers.wait_for_complete()
        engine.process.assert_not_called()

    async def test_busy_ignores_button_controls(self) -> None:
        from textual.widgets import Button

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app._busy = True
            app.query_one("#model-btn", Button).press()
            await pilot.pause()
            await app.workers.wait_for_complete()
        engine.process.assert_not_called()

    async def test_worker_error_does_not_crash_and_reenables(self) -> None:

        engine = _fake_engine()
        engine.process.side_effect = RuntimeError("boom")
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "algo"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda app=app: not app._busy)
            self.assertFalse(app._busy)  # se rehabilito tras el error
            self.assertFalse(app.query_one("#prompt", Composer).disabled)
        self.assertEqual(_processed_texts(engine), ["algo"])

    async def test_worker_error_is_redacted_in_chat(self) -> None:

        engine = _fake_engine()
        engine.process.side_effect = RuntimeError("api_key=sk-12345678901234567890")
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "haz algo"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda app=app: not app._busy)
            joined = "\n".join(chat_texts(app))
        self.assertIn("[REDACTED]", joined)
        self.assertNotIn("sk-12345678901234567890", joined)

    async def test_inline_key_no_se_envia_por_chat_ni_se_encola(self) -> None:

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        with patch.object(app._bridge, "send", wraps=app._bridge.send) as sent:
            async with app.run_test() as pilot:
                await _wait_until(pilot, lambda: not app._busy)
                for busy in (False, True):
                    app._busy = busy
                    inp = app.query_one("#prompt", Composer)
                    inp.focus()
                    inp.text = "/keys set NAME sk-supersecreto123"
                    await pilot.press("enter")
                    await _wait_until(pilot, lambda inp=inp: not inp.text)
                    self.assertIsNone(app._queued_turn)
                    self.assertFalse(any(call.args[0] == "chat" for call in sent.call_args_list))
                    self.assertNotIn("sk-supersecreto123", "\n".join(chat_texts(app)))
                    app._busy = False
        engine.process.assert_not_called()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class PaletteAndPhaseTests(PilotTestCase):
    async def test_ctrl_k_opens_command_palette(self) -> None:
        from textual.command import CommandPalette

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            await pilot.press("ctrl+k")
            await _wait_for_screen(app, pilot, CommandPalette)
            self.assertIsInstance(app.screen, CommandPalette)

    async def test_palette_entry_routes_through_engine_process(self) -> None:
        from nexo.terminal.palette import _PALETTE_COMMANDS

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            # La entrada "Estado" debe enrutar por el mismo embudo (engine.process).
            action = next(act for title, _help, act in _PALETTE_COMMANDS if title == "Estado")
            action(app)
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda engine=engine: _processed_texts(engine) == ["/status"])
        self.assertEqual(_processed_texts(engine), ["/status"])

    async def test_palette_model_entry_opens_models_screen_not_backend(self) -> None:
        from nexo.terminal.app import TerminalFaceApp
        from nexo.terminal.palette import _PALETTE_COMMANDS
        from nexo.terminal.screens.models import ModelsScreen

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            action = next(act for title, _help, act in _PALETTE_COMMANDS if title == "Modelo")
            action(app)
            await _wait_for_screen(app, pilot, ModelsScreen)
            self.assertIsInstance(app.screen, ModelsScreen)
            engine.process.assert_not_called()

    async def test_phase_pill_mounts_and_removes(self) -> None:
        from nexo.terminal.widgets.chat import PhasePill

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app._mount_phase_pill()
            await _wait_until(pilot, lambda app=app: len(app.query(PhasePill)) == 1)
            self.assertEqual(len(app.query(PhasePill)), 1)
            self.assertIsNotNone(app._phase_pill)
            app._remove_phase_pill()
            await _wait_until(pilot, lambda app=app: len(app.query(PhasePill)) == 0)
            self.assertEqual(len(app.query(PhasePill)), 0)
            self.assertIsNone(app._phase_pill)

    async def test_phase_pill_absent_after_completed_turn(self) -> None:

        from nexo.terminal.widgets.chat import PhasePill

        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "hola"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda app=app: not app._busy)
            self.assertIsNone(app._phase_pill)
            self.assertEqual(len(app.query(PhasePill)), 0)


def _streaming_engine(process_fn) -> MagicMock:
    """Engine fake con superficie completa pero process REAL (emite callbacks)."""
    engine = _fake_engine()
    engine.process = process_fn
    return engine


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class StreamingTests(PilotTestCase):
    """El turno tiene vida: tokens en vivo, fases reales y reemplazo autoritativo."""

    async def test_streaming_pinta_draft_en_vivo_y_reemplaza_al_final(self) -> None:
        import threading

        release = threading.Event()
        tokens_sent = threading.Event()

        def _process(text, progress_callback=None, stream_callback=None):
            assert progress_callback is not None and stream_callback is not None
            progress_callback(SimpleNamespace(stage="model", message="generando", iteration=0))
            stream_callback("Hola ")
            stream_callback("mundo")
            tokens_sent.set()
            release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS)
            return "texto autoritativo"

        engine = _streaming_engine(_process)
        app = _bridge_test_app(engine)
        try:
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "hola"
                await pilot.press("enter")
                for _ in _deadline_ticks():
                    await pilot.pause(0.05)
                    if tokens_sent.is_set() and "mundo" in app._draft_text:
                        break
                # El borrador crece EN VIVO mientras el turno sigue en vuelo.
                self.assertEqual(app._draft_text, "Hola mundo")
                self.assertIsNotNone(app._draft_widget)
                # La pildora muestra la fase REAL, no "procesando...".
                assert app._phase_pill is not None
                self.assertIn("model", str(app._phase_pill.renderable))
                release.set()
                await app.workers.wait_for_complete()
                await _wait_until(pilot, lambda: app._draft_widget is None and not app._busy)
                # El return del engine es el texto AUTORITATIVO: draft fuera.
                self.assertIsNone(app._draft_widget)
                mensajes = chat_texts(app)
                self.assertTrue(any("texto autoritativo" in m for m in mensajes))
        finally:
            release.set()

    async def test_draft_reset_en_stage_de_regeneracion(self) -> None:
        import threading

        release = threading.Event()
        second_round = threading.Event()

        def _process(text, progress_callback=None, stream_callback=None):
            assert progress_callback is not None and stream_callback is not None
            progress_callback(SimpleNamespace(stage="model", message="borrador 1", iteration=0))
            stream_callback("AAA")
            # revise: el borrador acumulado caduca (contrato DRAFT_RESET_STAGES)
            progress_callback(SimpleNamespace(stage="revise", message="regenerando", iteration=1))
            stream_callback("BBB")
            second_round.set()
            release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS)
            return "final"

        engine = _streaming_engine(_process)
        app = _bridge_test_app(engine)
        try:
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "hola"
                await pilot.press("enter")
                for _ in _deadline_ticks():
                    await pilot.pause(0.05)
                    if second_round.is_set() and app._draft_text == "BBB":
                        break
                self.assertEqual(app._draft_text, "BBB")  # AAA fue descartado
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause(0.02)
        finally:
            release.set()

    async def test_sin_streaming_degrada_a_fases(self) -> None:
        import threading

        release = threading.Event()
        phase_sent = threading.Event()

        def _process(text, progress_callback=None, stream_callback=None):
            assert progress_callback is not None
            progress_callback(SimpleNamespace(stage="gather", message="leyendo contexto", iteration=0))
            phase_sent.set()
            release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS)
            return "sin tokens"

        engine = _streaming_engine(_process)
        app = _bridge_test_app(engine)
        try:
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "hola"
                await pilot.press("enter")
                for _ in _deadline_ticks():
                    await pilot.pause(0.05)
                    if (
                        phase_sent.is_set()
                        and app._phase_pill is not None
                        and "gather" in str(app._phase_pill.renderable)
                    ):
                        break
                # Providers sin streaming (cloud): fase real en la pildora, sin draft.
                assert app._phase_pill is not None
                self.assertIn("gather", str(app._phase_pill.renderable))
                self.assertIsNone(app._draft_widget)
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause(0.02)
        finally:
            release.set()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class QueueAndWatchdogTests(PilotTestCase):
    """El input nunca muere: cola de 1 slot y texto preservado.

    El watchdog (solo avisa, no libera) y Detener viven en test_terminal_turn_control.
    """

    async def test_cola_preserva_texto_y_se_envia_al_terminar(self) -> None:
        import threading

        release = threading.Event()
        started = threading.Event()
        processed: list[str] = []

        def _process(text, progress_callback=None, stream_callback=None):
            processed.append(text)
            if len(processed) == 1:
                started.set()
                release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS)
            return f"eco {text}"

        engine = _streaming_engine(_process)
        app = _bridge_test_app(engine)
        try:
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                inp = app.query_one("#prompt", Composer)
                inp.focus()
                inp.text = "uno"
                await pilot.press("enter")
                for _ in _deadline_ticks():
                    await pilot.pause(0.05)
                    if started.is_set():
                        break
                # Turno en vuelo: el input sigue ACTIVO y "dos" se encola.
                self.assertFalse(inp.disabled)
                inp.text = "dos"
                await pilot.press("enter")
                await _wait_until(pilot, lambda app=app: app._queued_turn == "dos")
                self.assertEqual(app._queued_turn, "dos")
                self.assertEqual(inp.text, "")
                # Slot lleno: "tres" NO se pierde (se conserva en el input).
                inp.text = "tres"
                await pilot.press("enter")
                self.assertEqual(inp.text, "tres")
                self.assertEqual(app._queued_turn, "dos")
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause(0.02)
                for _ in _deadline_ticks():
                    await pilot.pause(0.05)
                    if len(processed) >= 2:
                        break
                await app.workers.wait_for_complete()
                await pilot.pause(0.02)
                # El encolado salio solo al terminar el turno.
                self.assertEqual(processed, ["uno", "dos"])
        finally:
            release.set()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class LiveSignalsTests(PilotTestCase):
    """Senales en vivo: EventBus dispara refresco y las banderas de primer
    plano ([accion?|patch?]) son visibles junto al prompt."""

    async def test_chips_sustituyen_status_flags_sin_ocultar_el_dock(self) -> None:
        from nexo.terminal.widgets.chip_bar import ChipBar

        app = _bridge_test_app(_fake_engine())
        async with app.run_test() as pilot:
            await _wait_until(pilot, lambda: app._engine is not None and not app._busy)
            self.assertFalse(app.query("#status-flags"))
            self.assertEqual(len(app.query_one(ChipBar).chips), 7)
            self.assertTrue(app.query("#approval-dock"))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class ProgressiveStartupTests(PilotTestCase):
    """El primer frame no espera al motor: factory en segundo plano."""

    async def test_primer_frame_con_factory_lenta_y_turno_encolado(self) -> None:
        import threading

        from nexo.terminal.widgets.chat import WelcomeCard

        release = threading.Event()
        engine = _fake_engine()
        processed: list[str] = []

        def _process(text, progress_callback=None, stream_callback=None):
            processed.append(text)
            return "hecho"

        engine.process = _process

        factory_started = threading.Event()

        def _factory():
            # Determinista (ProjectMem #0019): la factory solo termina cuando el
            # test la libera. Antes esperaba como mucho 10 s y, en una maquina
            # cargada, el arranque de Textual tardaba mas: el motor quedaba
            # "listo" antes de la primera asercion. El tope solo evita colgar
            # el hilo si el test aborta, y si vence la carga FALLA (no "listo").
            if not release.wait(timeout=_FACTORY_RELEASE_SAFETY_SECONDS):
                raise RuntimeError("el test no libero la factory")
            return engine

        def _tracking_factory():
            factory_started.set()
            return _factory()

        app = _bridge_test_app(engine_factory=_tracking_factory)
        try:
            async with app.run_test() as pilot:
                await _wait_for_selector(app, pilot, "#prompt")
                # La carga ya esta en curso y bloqueada por el test.
                self.assertTrue(await asyncio.to_thread(factory_started.wait, 30))
                self.assertFalse(release.is_set())
                # Primer frame VIVO con el motor aun cargando.
                welcome = app.query_one("#welcome-card", WelcomeCard)
                self.assertIn("cargando motor", str(welcome.renderable))
                inp = app.query_one("#prompt", Composer)
                self.assertFalse(inp.disabled)  # input ACTIVO durante la carga
                inp.focus()
                inp.text = "primer objetivo"
                await pilot.press("enter")
                # Con la maquina cargada el submit puede procesarse un ciclo despues.
                await _wait_until(pilot, lambda app=app: app._queued_turn is not None, timeout=30.0)
                self.assertEqual(app._queued_turn, "primer objetivo")  # encolado
                release.set()
                # Sale en cuanto se procesa; el plazo amplio solo cubre maquinas cargadas.
                for _ in _deadline_ticks(60.0):
                    await pilot.pause(0.05)
                    if processed:
                        break
                await app.workers.wait_for_complete()
                await pilot.pause(0.02)
                # Motor listo: el encolado salio solo y la bienvenida lo dice.
                self.assertEqual(processed, ["primer objetivo"])
                self.assertIn("listo", str(welcome.renderable))
        finally:
            release.set()

    async def test_factory_que_falla_no_tumba_la_app(self) -> None:

        from nexo.terminal.app import TerminalFaceApp
        from nexo.terminal.widgets.chat import WelcomeCard

        def _factory():
            raise RuntimeError("config rota")

        app = TerminalFaceApp(engine_factory=_factory)
        async with app.run_test() as pilot:
            for _ in _deadline_ticks():
                await pilot.pause(0.05)
                if not app._busy:
                    break
            self.assertTrue(app.is_running)
            welcome = app.query_one("#welcome-card", WelcomeCard)
            self.assertIn("no pudo arrancar", str(welcome.renderable))
            mensajes = chat_texts(app)
            self.assertTrue(any("config rota" in m for m in mensajes))
            # Sin motor no hay a quien enviar: unica excepcion al input activo.
            self.assertTrue(app.query_one("#prompt", Composer).disabled)

    def test_sin_engine_ni_factory_es_error(self) -> None:
        from nexo.terminal.app import TerminalFaceApp

        with self.assertRaises(ValueError):
            TerminalFaceApp()

    async def test_carga_precalienta_backend_semantico(self) -> None:
        # El cold-load de embeddings (~4s medidos) debe absorberse durante
        # "cargando motor...", no dentro del primer turno del usuario.
        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine_factory=lambda: engine)
        async with app.run_test() as pilot:
            for _ in _deadline_ticks():
                await pilot.pause(0.05)
                if not app._busy:
                    break
            engine.embedding_store.status.assert_called()

    async def test_warmup_roto_no_impide_el_arranque(self) -> None:
        from nexo.terminal.app import TerminalFaceApp
        from nexo.terminal.widgets.chat import WelcomeCard

        engine = _fake_engine()
        engine.embedding_store.status.side_effect = RuntimeError("sin backend")
        app = TerminalFaceApp(engine_factory=lambda: engine)
        async with app.run_test() as pilot:
            for _ in _deadline_ticks():
                await pilot.pause(0.05)
                if not app._busy:
                    break
            # plug-and-play: el warmup fallido no tumba la carga del motor.
            self.assertIs(app._engine, engine)
            self.assertIn("listo", str(app.query_one("#welcome-card", WelcomeCard).renderable))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class ResizeResyncTests(PilotTestCase):
    """Mitigacion Windows: si el tamano real de la consola diverge del tamano ya
    pintado (WINDOW_BUFFER_SIZE_EVENT perdido o con datos viejos tras maximizar),
    la app se auto-corrige con un Resize forzado.

    La fuente de "tamano real" es os.get_terminal_size(sys.__stdout__.fileno())
    (NO self.console.size: self.console es un rich.Console con file=_NullFile(),
    su .size es el default estatico de Rich 80x25, jamas el terminal real; y NO
    shutil.get_terminal_size(), que prioriza COLUMNS/LINES stale sobre el tty
    real -- ver docstring del metodo y test_columns_lines_obsoletas_no_revierten_resize_real).
    """

    async def test_divergencia_de_tamano_dispara_resize_corregido(self) -> None:
        import os as os_module

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test(size=(80, 24)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)
            posted: list[object] = []
            with (
                patch(
                    "nexo.terminal.app.os.get_terminal_size",
                    return_value=os_module.terminal_size((120, 40)),
                ),
                patch.object(app, "post_message", side_effect=lambda msg: posted.append(msg)),
            ):
                app._resync_terminal_size()
            self.assertEqual(len(posted), 1)
            from textual import events

            self.assertIsInstance(posted[0], events.Resize)

    async def test_tamano_igual_no_dispara_nada(self) -> None:
        import os as os_module

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test(size=(80, 24)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)
            cached = app.screen.size
            with (
                patch(
                    "nexo.terminal.app.os.get_terminal_size",
                    return_value=os_module.terminal_size((cached.width, cached.height)),
                ),
                patch.object(app, "post_message") as post_message,
            ):
                app._resync_terminal_size()
            post_message.assert_not_called()

    async def test_sin_terminal_real_detectable_no_dispara_nada(self) -> None:
        # os.get_terminal_size lanza OSError sin tty real (ej. stdout
        # redirigido a un pipe/archivo) -> inaccion, nunca un tamano inventado.
        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test(size=(80, 24)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)
            with (
                patch("nexo.terminal.app.os.get_terminal_size", side_effect=OSError("not a tty")),
                patch.object(app, "post_message") as post_message,
            ):
                app._resync_terminal_size()
            post_message.assert_not_called()
            self.assertTrue(app.is_running)

    async def test_columns_lines_obsoletas_no_revierten_resize_real(self) -> None:
        # Bug real hallado en revision adversarial: shutil.get_terminal_size()
        # prioriza os.environ['COLUMNS']/['LINES'] sobre la consulta real al
        # tty. En shells que las exportan congeladas al tamano de lanzamiento
        # (git-bash/MSYS2 -- el shell primario de este entorno --, WSL, tmux),
        # un resize real del usuario quedaba revertido ~1s despues al tamano
        # viejo (self-sabotage de la propia mitigacion). Con
        # os.get_terminal_size(fileno) esas vars nunca se consultan: el
        # resultado depende solo del mock a nivel de os (que simula la
        # consulta real al descriptor del tty), no de COLUMNS/LINES.
        import os as os_module

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test(size=(80, 24)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)
            posted: list[object] = []
            with (
                patch.dict(os_module.environ, {"COLUMNS": "999", "LINES": "999"}),
                patch(
                    "nexo.terminal.app.os.get_terminal_size",
                    return_value=os_module.terminal_size((120, 40)),
                ) as get_size,
                patch.object(app, "post_message", side_effect=lambda msg: posted.append(msg)),
            ):
                app._resync_terminal_size()
            get_size.assert_called_once()
            self.assertEqual(len(posted), 1)
            from textual import events

            resize_event = posted[0]
            self.assertIsInstance(resize_event, events.Resize)
            assert isinstance(resize_event, events.Resize)
            self.assertEqual((resize_event.size.width, resize_event.size.height), (120, 40))

    async def test_tick_tardio_durante_teardown_no_falla_sin_pantalla(self) -> None:
        from nexo.terminal.app import TerminalFaceApp

        app = TerminalFaceApp(_fake_engine())
        async with app.run_test(size=(60, 15)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)

        # Reproduce el ultimo tick que Textual puede entregar cuando la pila de
        # pantallas ya fue desmontada por el cierre del contexto.
        app._resync_terminal_size()


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class LayoutTests(PilotTestCase):
    """El input es el protagonista: SIEMPRE visible y editable, en cualquier tamano.

    Regresion del bug real reportado con screenshot: la barra de entrada quedaba
    recortada a una ranura (height fija + border sin sitio para el Input nativo)
    y no se podia escribir ni enviar.
    """

    async def test_input_visible_y_editable_en_tamanos(self) -> None:

        from nexo.terminal.app import TerminalFaceApp

        for size in ((60, 15), (80, 24), (100, 30), (120, 40)):
            with self.subTest(size=size):
                engine = _fake_engine()
                app = TerminalFaceApp(engine)
                async with app.run_test(size=size) as pilot:
                    await _wait_until(pilot, lambda app=app: bool(app.query("#prompt")))
                    prompt = app.query_one("#prompt", Composer)
                    region = prompt.region
                    # El Input nativo necesita 3 filas (trae su propio borde).
                    self.assertGreaterEqual(region.height, 3, f"input recortado en {size}")
                    # Y su caja queda dentro de la pantalla (no cortada por abajo).
                    self.assertGreaterEqual(region.y, 0)
                    self.assertLessEqual(region.y + region.height, size[1])
                    # Editable de verdad: lo tecleado se refleja.
                    prompt.focus()
                    await _wait_until(pilot, lambda app=app: not app._busy)
                    await pilot.press("h", "o", "l", "a")
                    self.assertEqual(prompt.text, "hola")

    async def test_sidebar_se_oculta_en_terminal_estrecha(self) -> None:
        from textual.containers import Vertical

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test(size=(60, 15)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)
            self.assertFalse(app.query_one("#sidebar", Vertical).display)

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda app=app: not app._busy)
            self.assertTrue(app.query_one("#sidebar", Vertical).display)

    async def test_composer_visible_sin_boton_enviar(self) -> None:
        app = _bridge_test_app(_fake_engine())
        async with app.run_test(size=(120, 36)) as pilot:
            prompt = app.query_one("#prompt", Composer)
            await _wait_until(pilot, lambda: prompt.region.height >= 3)
            self.assertFalse(app.query("#send"))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class RenderRobustnessTests(PilotTestCase):
    """Texto hostil al markup de Rich y salidas accidentales."""

    async def test_markup_hostil_no_rompe_render(self) -> None:

        hostile = "[OK] doctor listo · [x] fallo · [!] aviso · arr[i] · [error] Boom"
        engine = _fake_engine()
        engine.process.return_value = hostile
        app = _bridge_test_app(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            inp = app.query_one("#prompt", Composer)
            inp.focus()
            inp.text = "revisa esto: data[0] y [nota]"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await _wait_until(pilot, lambda app=app: not app._busy)
            # Ni MarkupError ni texto desaparecido: los corchetes se muestran tal cual.
            rendered = chat_texts(app)
        self.assertTrue(any("data[0] y [nota]" in text for text in rendered))
        self.assertTrue(any("[OK]" in text and "arr[i]" in text for text in rendered))

    async def test_esc_sin_modal_no_cierra_la_app(self) -> None:
        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            await pilot.press("escape")
            await _wait_until(pilot, lambda app=app: not app._busy)
            self.assertTrue(app.is_running)
            self.assertEqual(len(app.screen_stack), 1)

    async def test_ctrl_c_con_turno_pide_confirmacion(self) -> None:
        from nexo.terminal.app import TerminalFaceApp
        from nexo.terminal.screens.modals import ConfirmExitModal

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app._busy = True
            app.action_quit()
            await _wait_for_screen(app, pilot, ConfirmExitModal)
            self.assertIsInstance(app.screen, ConfirmExitModal)
            await _wait_for_selector(app, pilot, "#exit-no")
            # "Seguir aqui" mantiene la sesion viva.
            from textual.widgets import Button

            app.screen.query_one("#exit-no", Button).press()
            await _wait_until(pilot, lambda app=app: len(app.screen_stack) == 1)
            self.assertTrue(app.is_running)
            self.assertEqual(len(app.screen_stack), 1)


def _fake_credential_store(names: tuple[str, ...] = ()):
    """CredentialInfo minimo (solo .name, lo unico que Q5 lee) sin tocar el
    store real (DPAPI/archivo) durante los tests."""
    store = MagicMock()
    store.describe.return_value = [SimpleNamespace(name=name, hint="***", env_override_active=False) for name in names]
    store.backend_name = "fake"
    store.backend_is_secure = True
    return store


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class SettingsReplacementTests(PilotTestCase):
    """Confirma que Ajustes sustituye a la pantalla temporal 'Ajustes (legado)'."""

    async def test_settings_replaces_legacy_placeholder(self) -> None:
        from textual.widgets import Button, Static

        from nexo.terminal.app import TerminalFaceApp
        from nexo.terminal.screens.settings import SettingsSection

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        async with app.run_test() as pilot:
            await _wait_until(
                pilot,
                lambda app=app: app._engine is not None and bool(app.query("#prompt")),
            )
            app.shell.select("settings")
            section = app.shell.sections["settings"]
            self.assertIsInstance(section, SettingsSection)
            self.assertFalse(section.placeholder)
            self.assertFalse(app.query("#side-tabs"))
            self.assertIsNotNone(app.query_one("#st-nav-models", Button))
            self.assertIsNotNone(app.query_one("#st-status", Static))


@unittest.skipUnless(_HAS_TEXTUAL, "requiere el extra [tui] (textual)")
class ScrollbackTests(PilotTestCase):
    async def test_scrollback_del_chat_queda_acotado(self) -> None:
        from textual.containers import VerticalScroll

        from nexo.terminal.app import TerminalFaceApp

        engine = _fake_engine()
        app = TerminalFaceApp(engine)
        with patch("nexo.terminal.app._CHAT_SCROLLBACK_MAX_NODES", 5):
            async with app.run_test() as pilot:
                await _wait_until(
                    pilot,
                    lambda app=app: app._engine is not None and bool(app.query("#prompt")),
                )
                chat = app.query_one("#chat", VerticalScroll)
                for index in range(9):
                    app._append_assistant(f"mensaje {index}")
                await _wait_until(pilot, lambda: "mensaje 8" in chat_texts(app))
                self.assertLessEqual(len(chat.children), 5)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
