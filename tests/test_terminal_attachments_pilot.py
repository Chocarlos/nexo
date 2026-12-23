"""Pruebas Pilot de S8 sobre TerminalFaceApp, bridge y motor reales."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from textual import events
from textual.app import App
from textual.geometry import Region
from textual.widgets import Button, Input, Static, TextArea

import nexo.bridge.protocol as protocol
from nexo.attachment_crypto import SEALED_PAYLOAD_MAGIC
from nexo.bridge.production_services import ConversationAttachmentServiceAdapter
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.attachments import AttachmentController
from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory
from nexo.terminal.screens.attachments import (
    AttachmentExtractionModal,
    AttachmentsModal,
)
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.theme.styles import APP_CSS
from nexo.terminal.widgets.composer import Composer
from tests.fake_model_providers import FakeOllamaProvider
from tests.terminal_bridge_harness import EngineProbe, submit, wait_ready, wait_thread_cleanup
from tests.terminal_contrast_utils import measure
from tests.test_headless_turn import _Harness, _project
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

ADJUNTO_CONTENIDO = "El contrato de paridad fija setenta y cinco requests."


async def _wait_until(pilot: Any, predicate: Callable[[], Any], *, timeout: float = 25.0) -> None:
    """Espera (con plazo) a que ``predicate()`` sea verdadero (patron cara Textual)."""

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


def _rendered_text(widget: Any) -> str:
    """Texto plano visible del widget (por sus strips renderizados)."""

    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


def _rendered_text_deep(widget: Any) -> str:
    """Texto visible del widget y sus descendientes (los contenedores no
    renderizan el texto de sus hijos)."""

    parts = [_rendered_text(widget)]
    for child in widget.walk_children():
        parts.append(_rendered_text(child))
    return "\n".join(part for part in parts if part)


def _row_button(modal: Any, prefix: str) -> Any:
    """Primer boton de fila cuyo id empieza por ``prefix`` (ids con attachment_id)."""

    for button in modal.query(".attach-row Button"):
        if (button.id or "").startswith(prefix):
            return button
    raise AssertionError(f"sin boton {prefix} en el listado")


class _RecordingProvider(FakeOllamaProvider):
    """Proveedor guionizado que graba los prompts de usuario que recibe."""

    def __init__(self, *, owner: _AttachmentProbe, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.owner = owner

    def generate(self, request: Any) -> Any:
        # Serializa TODOS los mensajes: la extraccion de adjuntos puede ir en
        # el system prompt o en bloques estructurados del ciclo de respuesta.
        parts = []
        for message in request.messages:
            content = message.content
            if isinstance(content, str):
                parts.append(f"{message.role}: {content}")
            else:
                parts.append(f"{message.role}: {content!r}")
        with self.owner.lock:
            self.owner.prompts.append("\n".join(parts))
        return super().generate(request)


class _AttachmentProbe:
    """Cliente TerminalBridgeClient real sobre BridgeMultiplexer y engine reales.

    Mismo aislamiento que el arnes E2E (sin red externa, sin Ollama real,
    licencia falsa) sin construir la TerminalFaceApp.
    """

    def __init__(self, base: Path) -> None:
        self.base = base
        self.base.mkdir(parents=True, exist_ok=True)
        self.project = _project(base)
        self.data_root = base / "datos"
        self.lock = threading.Lock()
        self.prompts: list[str] = []
        self.events: list[dict[str, Any]] = []
        self.engines: list[Any] = []
        self.client: TerminalBridgeClient | None = None
        self._patches: list[Any] = []
        self._baseline_threads = {thread.ident for thread in threading.enumerate()}

    def __enter__(self) -> _AttachmentProbe:
        environment = {
            "NEXO_GRAPH_ENABLED": "0",
            "EMBEDDINGS_ENABLED": "0",
            "NEXO_LICENSE_ENFORCEMENT": "0",
            "NEXO_LICENSE_FILE": str(self.base / "license.json"),
            "NEXO_USER_CONFIG": str(self.base / "user-config.json"),
            "NEXO_CREDENTIALS_FILE": str(self.base / "credentials.json"),
            "NEXO_BRIDGE_WARM_ISOLATION": "0",
            "OLLAMA_BASE_URL": "http://127.0.0.1:9",
        }
        self._start(patch.dict(os.environ, environment))
        store = SimpleNamespace(describe=lambda: ())
        self._start(patch("nexo.credentials.default_credential_store", return_value=store))
        self._start(patch("nexo.bridge.production_services.default_credential_store", return_value=store))

        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        original_getaddrinfo = socket.getaddrinfo

        def loopback_only(sock: socket.socket, address: Any) -> Any:
            host = str(address[0]) if isinstance(address, tuple) and address else ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise AssertionError("La sonda no permite red externa")
            return original_connect(sock, address)

        def loopback_only_ex(sock: socket.socket, address: Any) -> Any:
            host = str(address[0]) if isinstance(address, tuple) and address else ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise AssertionError("La sonda no permite red externa")
            return original_connect_ex(sock, address)

        def loopback_only_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            if str(host) not in {"127.0.0.1", "localhost", "::1"}:
                raise AssertionError("La sonda no permite DNS externo")
            return original_getaddrinfo(host, *args, **kwargs)

        self._start(patch.object(socket.socket, "connect", new=loopback_only))
        self._start(patch.object(socket.socket, "connect_ex", new=loopback_only_ex))
        self._start(patch.object(socket, "getaddrinfo", new=loopback_only_getaddrinfo))
        self._start(patch("nexo.bridge._build_engine", new=self._build_engine))

        from nexo.ollama_client import OllamaClient, OllamaClientError

        self._start(
            patch.object(
                OllamaClient,
                "list_models",
                side_effect=OllamaClientError("sonda S8: sin Ollama en el arnes"),
            )
        )
        self._start(
            patch.object(
                OllamaClient,
                "show_model",
                side_effect=OllamaClientError("sonda S8: sin Ollama en el arnes"),
            )
        )

        factory = production_multiplexer_factory(data_root=self.data_root)

        def recording_factory(emit: Any) -> Any:
            def record_and_emit(event: dict[str, Any]) -> None:
                self.events.append(dict(event))
                emit(event)

            return factory(record_and_emit)

        self.client = TerminalBridgeClient(recording_factory)
        return self

    def __exit__(self, *exc_info: Any) -> None:
        if self.client is not None:
            self.client.close()
        for engine in reversed(self.engines):
            close = getattr(engine, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - el teardown no enmascara la prueba
                    pass
        wait_thread_cleanup(self)
        for active_patch in reversed(self._patches):
            active_patch.stop()
        self._patches.clear()

    new_non_daemon_threads = EngineProbe.new_non_daemon_threads

    def _start(self, active_patch: Any) -> None:
        active_patch.start()
        self._patches.append(active_patch)

    def _build_engine(
        self,
        workspace: str | None,
        *,
        data_root: str | None = None,
        conversation_id: str,
        working_directory: str | None = None,
        resume_jobs: bool = False,
    ) -> Any:
        del workspace, working_directory, resume_jobs
        root = Path(data_root) if data_root else self.data_root
        from nexo.conversation_scope import ConversationScopeStore

        store = ConversationScopeStore(root)
        try:
            scope = store.load(conversation_id)
        except FileNotFoundError:
            scope = store.create(conversation_id)
        scope = scope.open_as_project(self.project, data_root=store.data_root)
        store.save(scope)
        harness = _Harness(provider=_RecordingProvider, owner=self)
        engine = harness(scope, store)
        engine.mode = "depuracion"
        self.engines.append(engine)
        return engine

    def events_of(self, event_type: str) -> list[dict[str, Any]]:
        return [dict(event) for event in self.events if event.get("type") == event_type]


class AttachmentsPanelBehavior(PilotTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name).resolve()

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()
        await super().asyncTearDown()

    def _app(self, probe: _AttachmentProbe) -> TerminalFaceApp:
        assert probe.client is not None
        return TerminalFaceApp(bridge=probe.client)

    def _write(self, probe: _AttachmentProbe, name: str, contents: str = ADJUNTO_CONTENIDO) -> Path:
        path = probe.project / name
        path.write_text(contents, encoding="utf-8")
        return path

    async def _ready(self, app: TerminalFaceApp, pilot: Any) -> None:
        await wait_ready(app, pilot)
        await _wait_until(pilot, lambda: app.shell.chat.controls.attachments_available)

    async def _panel(self, app: TerminalFaceApp, pilot: Any) -> AttachmentsModal:
        chips = app.shell.chat.controls.chips
        chips.select(next(i for i, chip in enumerate(chips.chips) if chip.kind == "attachments"))
        chips.focus()
        await pilot.press("enter")
        await _wait_until(
            pilot, lambda: isinstance(app.screen, AttachmentsModal) and bool(app.screen.query("#attach-path"))
        )
        assert isinstance(app.screen, AttachmentsModal)
        return app.screen

    async def _stage(self, pilot: Any, modal: AttachmentsModal, path: Path | str) -> None:
        entry = modal.query_one("#attach-path", Input)
        entry.focus()
        entry.value = str(path)
        await _wait_until(pilot, lambda: entry.value == str(path))
        await pilot.press("enter")

    async def test_adjunto_del_compositor_llega_al_proveedor_y_no_se_repite(self) -> None:
        with _AttachmentProbe(self.tmp_path / "turno") as probe:
            path = self._write(probe, "contexto con espacios.txt")
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                await submit(app, pilot, f'/attach "{path.name}"')
                batch = app.shell.chat.controls.attachments
                await _wait_until(pilot, lambda: batch.count() == 1)
                self.assertFalse(probe.events_of(protocol.EVT_TURN_START))
                self.assertEqual(
                    next(c.label for c in app.shell.chat.controls.chips.chips if c.kind == "attachments"), "adjuntos 1"
                )
                await pilot.press("escape")
                await _wait_until(pilot, lambda: not isinstance(app.screen, AttachmentsModal))
                await submit(app, pilot, "Resume el archivo adjunto")
                await _wait_until(pilot, lambda: len(probe.events_of(protocol.EVT_TURN_END)) == 1 and not app._busy)
                self.assertEqual(probe.events_of(protocol.EVT_TURN_END)[0]["status"], "ok")
                self.assertEqual(batch.count(), 0)
                with probe.lock:
                    self.assertTrue(any(ADJUNTO_CONTENIDO in prompt for prompt in probe.prompts))
                self.assertEqual(
                    next(c.label for c in app.shell.chat.controls.chips.chips if c.kind == "attachments"), "adjuntos 0"
                )

    async def test_pegado_distingue_prosa_y_ruta_y_conserva_el_borrador(self) -> None:
        with _AttachmentProbe(self.tmp_path / "pegado") as probe:
            path = self._write(probe, "[weird] nombre.txt")
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                editor = app.query_one("#prompt", Composer)
                editor.focus()
                editor.post_message(events.Paste("borrador normal"))
                await _wait_until(pilot, lambda: editor.text == "borrador normal")
                editor.post_message(events.Paste(str(path)))
                await _wait_until(
                    pilot, lambda: isinstance(app.screen, AttachmentsModal) and bool(app.screen.query("#attach-path"))
                )
                modal = app.screen
                assert isinstance(modal, AttachmentsModal)
                self.assertEqual(modal.query_one("#attach-path", Input).value, str(path))
                await pilot.press("enter")
                await _wait_until(
                    pilot, lambda: "[weird] nombre.txt" in _rendered_text_deep(modal.query_one("#attach-list"))
                )
                await pilot.press("escape")
                self.assertEqual(editor.text, "borrador normal")

    async def test_error_de_copia_permita_reintentar_con_ruta_relativa(self) -> None:
        with _AttachmentProbe(self.tmp_path / "reintento") as probe:
            path = self._write(probe, "valido.txt")
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                modal = await self._panel(app, pilot)
                await self._stage(pilot, modal, "inexistente.txt")
                await _wait_until(
                    pilot, lambda: "FileNotFoundError" in _rendered_text(modal.query_one("#attach-error"))
                )
                self.assertFalse(modal.query_one("#attach-add", Button).disabled)
                await self._stage(pilot, modal, path.name)
                await _wait_until(pilot, lambda: app.shell.chat.controls.attachments.count() == 1)
                self.assertFalse(_rendered_text(modal.query_one("#attach-error")).strip())

    async def test_quitar_pide_confirmacion_y_retira_el_adjunto(self) -> None:
        with _AttachmentProbe(self.tmp_path / "quitar") as probe:
            path = self._write(probe, "quitar.txt")
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                modal = await self._panel(app, pilot)
                await self._stage(pilot, modal, path)
                await _wait_until(pilot, lambda: bool(modal.query(".attach-row Button")))
                batch = app.shell.chat.controls.attachments
                await _wait_until(pilot, lambda: not _row_button(modal, "att-rm-").has_class("-active"))
                _row_button(modal, "att-rm-").focus()
                await pilot.press("enter")
                await _wait_until(
                    pilot,
                    lambda: isinstance(app.screen, ConfirmActionModal) and bool(app.screen.query("#confirm-accept")),
                )
                await pilot.press("escape")
                await _wait_until(pilot, lambda: app.screen is modal)
                self.assertEqual(batch.count(), 1)
                await _wait_until(pilot, lambda: not _row_button(modal, "att-rm-").has_class("-active"))
                _row_button(modal, "att-rm-").focus()
                await pilot.press("enter")
                await _wait_until(
                    pilot,
                    lambda: isinstance(app.screen, ConfirmActionModal) and bool(app.screen.query("#confirm-accept")),
                )
                await pilot.click("#confirm-accept")
                await _wait_until(pilot, lambda: batch.count() == 0)
                self.assertEqual(len(probe.events_of(protocol.EVT_ATTACHMENT_REMOVED)), 1)

    async def test_extraccion_lee_y_guarda_correccion_en_app_real(self) -> None:
        with _AttachmentProbe(self.tmp_path / "extraccion") as probe:
            path = self._write(probe, "extracto.txt", "texto original [bold]literal[/bold]")
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                modal = await self._panel(app, pilot)
                await self._stage(pilot, modal, path)
                await _wait_until(pilot, lambda: bool(modal.query(".attach-row Button")))
                self.assertFalse(
                    any((b.id or "").startswith(("att-open-", "att-reveal-")) for b in modal.query(Button))
                )
                _row_button(modal, "att-text-").focus()
                await pilot.press("enter")
                await _wait_until(
                    pilot,
                    lambda: (
                        isinstance(app.screen, AttachmentExtractionModal)
                        and bool(app.screen.query("#extract-area"))
                        and app.screen.query_one("#extract-save", Button).region.height > 0
                    ),
                )
                editor = app.screen
                area = editor.query_one("#extract-area", TextArea)
                self.assertIn("[bold]literal[/bold]", area.text)
                area.text = "texto corregido por el humano"
                self.assertFalse(editor.query_one("#extract-save", Button).disabled)
                await pilot.click("#extract-save")
                await _wait_until(pilot, lambda: app.screen is modal)
                results = probe.events_of("attachment.extraction.result")
                self.assertGreaterEqual(len(results), 2)
                self.assertEqual(results[-1]["extraction"]["text"], "texto corregido por el humano")

    async def test_cancelacion_en_vuelo_revierte_lote_y_permite_reintento(self) -> None:
        original_stage = ConversationAttachmentServiceAdapter.stage
        entered = threading.Event()

        def staged_with_gate(adapter: Any, scope: Any, items: Any, **kwargs: Any) -> Any:
            if entered.is_set():
                return original_stage(adapter, scope, items, **kwargs)
            report = kwargs["progress"]

            def progress(update: Any) -> None:
                report(update)
                entered.set()
                if not kwargs["cancel_event"].wait(30):
                    raise AssertionError("La UI no cancelo la copia en vuelo")

            return original_stage(adapter, scope, items, **{**kwargs, "progress": progress})

        with _AttachmentProbe(self.tmp_path / "cancel") as probe:
            path = self._write(probe, "cancel.txt")
            app = self._app(probe)
            with patch.object(ConversationAttachmentServiceAdapter, "stage", new=staged_with_gate):
                async with app.run_test(size=(120, 36)) as pilot:
                    await self._ready(app, pilot)
                    modal = await self._panel(app, pilot)
                    await self._stage(pilot, modal, path)
                    cancel = modal.query_one("#attach-cancel", Button)
                    await _wait_until(pilot, lambda: entered.is_set() and not cancel.disabled)
                    await pilot.click(cancel)
                    await _wait_until(
                        pilot,
                        lambda: (
                            isinstance(app.screen, ConfirmActionModal) and bool(app.screen.query("#confirm-accept"))
                        ),
                    )
                    await pilot.click("#confirm-accept")
                    await _wait_until(
                        pilot, lambda: any(e.get("code") == "cancelled" for e in probe.events_of("error"))
                    )
                    batch = app.shell.chat.controls.attachments
                    await _wait_until(pilot, lambda: not batch.staging)
                    self.assertEqual(batch.count(), 0)
                    self.assertFalse(probe.events_of(protocol.EVT_ATTACHMENT_STAGED))
                    await self._stage(pilot, modal, path)
                    await _wait_until(pilot, lambda: batch.count() == 1)

    async def test_bridge_rechaza_externos_sensibles_y_cifrados_sin_exponer_rutas(self) -> None:
        with _AttachmentProbe(self.tmp_path / "rechazos") as probe:
            outside = self.tmp_path / "fuera.txt"
            outside.write_text("datos sinteticos", encoding="utf-8")
            sensitive = self._write(probe, ".env", "PLACEHOLDER=synthetic")
            sealed = probe.project / "cifrado.bin"
            sealed.write_bytes(SEALED_PAYLOAD_MAGIC + b"prueba")
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                modal = await self._panel(app, pilot)
                for path, reason in (
                    (outside, "fuera de los directorios"),
                    (sensitive, "sensible"),
                    (sealed, "cifrado"),
                ):
                    await self._stage(pilot, modal, path)
                    await _wait_until(
                        pilot, lambda reason=reason: reason in _rendered_text(modal.query_one("#attach-error"))
                    )
                    self.assertNotIn(str(path), json.dumps(probe.events_of("error")))
                    self.assertFalse(modal.query_one("#attach-add", Button).disabled)
                self.assertFalse(probe.events_of(protocol.EVT_ATTACHMENT_STAGED))

    async def test_enlace_a_directorio_externo_no_puede_stagearse(self) -> None:
        with _AttachmentProbe(self.tmp_path / "enlace") as probe:
            outside = self.tmp_path / "externo"
            outside.mkdir()
            (outside / "archivo.txt").write_text("datos sinteticos", encoding="utf-8")
            link = probe.project / "enlace"
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
            app = self._app(probe)
            async with app.run_test(size=(120, 36)) as pilot:
                await self._ready(app, pilot)
                modal = await self._panel(app, pilot)
                await self._stage(pilot, modal, link / "archivo.txt")
                await _wait_until(
                    pilot, lambda: "fuera de los directorios" in _rendered_text(modal.query_one("#attach-error"))
                )
                self.assertFalse(probe.events_of(protocol.EVT_ATTACHMENT_STAGED))
                self.assertNotIn(str(outside), json.dumps(probe.events_of("error")))


class AttachmentsContrastProbe(PilotTestCase):
    """Sonda AA del panel y del editor sobre estilos resueltos (ambos temas)."""

    def _controller_with_items(self) -> AttachmentController:
        controller = AttachmentController()
        controller.apply_staged(
            {
                "type": "attachment.staged",
                "operation_id": "op-contrast",
                "attachments": [
                    {
                        "attachment_id": "att-c1",
                        "display_name": "contrato.txt",
                        "mime_type": "text/plain",
                        "size_bytes": 2048,
                        "source": "clipboard",
                        "extraction_status": "completed",
                    }
                ],
            }
        )
        return controller

    async def test_mounted_attachments_aa(self) -> None:
        app = _ContrastApp(self._controller_with_items())
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        async def capture(label: str, widget: Any, *, required: bool = True) -> None:
            samples = measure(widget)
            for child in widget.walk_children():
                samples.extend(measure(child))
            if required:
                self.assertTrue(samples, f"Sin texto visible: {label}")
            for sample in samples:
                if sample["ratio"] < sample["threshold"]:
                    failures.append((label, sample))
            if samples:
                report.setdefault(label, []).extend(samples)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_until(pilot, lambda: isinstance(app.screen, AttachmentsModal))
            modal = app.screen
            for selector in (
                "#attach-title",
                "#attach-hint",
                "#attach-path",
                "#attach-list",
                "#attach-buttons",
            ):
                await capture(selector, modal.query_one(selector))
            item = self._controller_with_items().items()[0]
            app.push_screen(
                AttachmentExtractionModal(
                    bridge=None,
                    requests=None,
                    controller=app.controller,
                    item=item,
                    extraction={
                        "status": "completed",
                        "text": "texto extraido del adjunto",
                        "display_name": item.display_name,
                        "mime_type": item.mime_type,
                        "size_bytes": item.size_bytes,
                        "extractor": "text",
                        "degraded": False,
                        "degraded_reason": "",
                        "warnings": [],
                        "artifact": {"revision": 1},
                    },
                )
            )
            await _wait_until(pilot, lambda: isinstance(app.screen, AttachmentExtractionModal))
            editor = app.screen
            for selector in (
                "#extract-title",
                "#extract-meta",
                "#extract-area",
                "#extract-buttons",
            ):
                await capture("extract/" + selector, editor.query_one(selector))
            await pilot.press("escape")
            await _wait_until(pilot, lambda: not isinstance(app.screen, AttachmentExtractionModal))
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await capture(f"attach-{size[0]}", modal.query_one("#attach-box"))
        self.assertFalse(failures, failures)
        print("ATTACH_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


class _ContrastApp(App[None]):
    CSS = APP_CSS

    def __init__(self, controller: AttachmentController) -> None:
        super().__init__()
        self._controller = controller

    def compose(self) -> Any:
        yield Static("fondo", id="contrast-fondo", markup=False)

    @property
    def controller(self) -> AttachmentController:
        return self._controller

    def on_mount(self) -> None:
        self.push_screen(
            AttachmentsModal(
                bridge=None,
                requests=None,
                controller=self._controller,
                app=self,
                cwd=Path.cwd(),
            )
        )


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""

    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_attachments_pilot", "-k", "AttachmentsContrastProbe"],
        cwd=REPO_ROOT,
        env={
            **{key: value for key, value in os.environ.items() if key != "NO_COLOR"},
            "NEXO_THEME": request.param,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(
        next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("ATTACH_REPORT="))
    )


def test_attachments_cumplen_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
