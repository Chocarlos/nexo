"""Arnes Pilot con TerminalFaceApp, BridgeMultiplexer y ChatbotEngine reales."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol
from unittest.mock import patch

from nexo.bridge import protocol
from nexo.cancellation import raise_if_cancelled
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScopeStore
from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory
from tests.fake_model_providers import FakeOllamaProvider
from tests.test_headless_turn import _Harness, _project
from tests.test_terminal_face_app import _fake_credential_store, _rendered_text, _wait_until


class EventLog:
    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def __call__(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._items.append(dict(event))

    def of(self, event_type: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(event) for event in self._items if event.get("type") == event_type]

    @property
    def items(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(event) for event in self._items]


class ScriptedProvider(FakeOllamaProvider):
    def __init__(self, *, owner: EngineProbe, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.owner = owner

    def generate(self, request: Any) -> Any:
        owner = self.owner
        prompt = owner.last_user_prompt(request)
        call_index = owner.provider_entered(prompt)
        owner.call_streams.append((prompt, request.stream_callback is not None))
        try:
            if call_index == 0 and owner.gate_first:
                owner.entered.set()
                while not owner.release.wait(0.01):
                    raise_if_cancelled()
                raise_if_cancelled()
            response = owner.response_for(prompt)
            if owner.streaming and request.stream_callback is not None:
                split = max(1, len(response) // 2)
                request.stream_callback(response[:split])
                request.stream_callback(response[split:])
                owner.streamed.set()
                if owner.pause_stream:
                    while not owner.stream_release.wait(0.01):
                        raise_if_cancelled()
                    raise_if_cancelled()
            return replace(super().generate(request), content=response)
        finally:
            owner.provider_finished()


class EngineProbe:
    def __init__(
        self,
        base: Path,
        *,
        response_text: str = "respuesta de prueba",
        responses: dict[str, str] | None = None,
        actions: list[dict[str, Any]] | None = None,
        scripts: tuple[Any, ...] = ((),),
        gate_first: bool = False,
        streaming: bool = False,
        pause_stream: bool = False,
    ) -> None:
        self.base = base
        self.base.mkdir(parents=True, exist_ok=True)
        self.project = _project(base)
        self.data_root = base / "datos"
        self.response_text = response_text
        self.responses = responses or {}
        self.scripts = scripts
        if actions is not None:
            self.response_text = json.dumps(
                {
                    "actions": actions,
                    "status": "COMPLETE",
                    "completion_summary": "add devuelve a - b.",
                    "summary": "add devuelve a - b.",
                    "confidence": 1.0,
                }
            )
        self.gate_first = gate_first
        self.streaming = streaming
        self.pause_stream = pause_stream
        self.entered = threading.Event()
        self.release = threading.Event()
        self.streamed = threading.Event()
        self.stream_release = threading.Event()
        self.events = EventLog()
        self.engines: list[Any] = []
        self.client: TerminalBridgeClient | None = None
        self.app: Any = None
        self.calls: list[str] = []
        self.call_streams: list[tuple[str, bool]] = []
        self.max_active_calls = 0
        self._active_calls = 0
        self._provider_lock = threading.Lock()
        self._patches: list[Any] = []
        self._baseline_threads = {thread.ident for thread in threading.enumerate()}

    def __enter__(self) -> EngineProbe:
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
        self._start(patch("nexo.credentials.default_credential_store", return_value=_fake_credential_store()))
        self._start(
            patch("nexo.bridge.production_services.default_credential_store", return_value=_fake_credential_store())
        )

        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        original_getaddrinfo = socket.getaddrinfo

        def loopback_only_connect(sock: socket.socket, address: Any) -> Any:
            host = str(address[0]) if isinstance(address, tuple) and address else ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise AssertionError("La sonda E2E no permite red externa")
            return original_connect(sock, address)

        def loopback_only_connect_ex(sock: socket.socket, address: Any) -> Any:
            host = str(address[0]) if isinstance(address, tuple) and address else ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise AssertionError("La sonda E2E no permite red externa")
            return original_connect_ex(sock, address)

        def loopback_only_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            if str(host) not in {"127.0.0.1", "localhost", "::1"}:
                raise AssertionError("La sonda E2E no permite DNS externo")
            return original_getaddrinfo(host, *args, **kwargs)

        self._start(patch.object(socket.socket, "connect", new=loopback_only_connect))
        self._start(patch.object(socket.socket, "connect_ex", new=loopback_only_connect_ex))
        self._start(patch.object(socket, "getaddrinfo", new=loopback_only_getaddrinfo))
        self._start(patch("nexo.bridge._build_engine", new=self._build_bridge_engine))
        # El inventario de modelos del bridge (ModelSettingsSync.sync_engine,
        # disparado por HELLO y por cambios de conversacion) descubre modelos en
        # Ollama real via HTTP. La sonda no tiene Ollama: sin este stub cada
        # list_models/show_model puede comerse el timeout de 5 s y bloquear el
        # hilo despachador, lo que se manifestaba como chat perdido (busy) y
        # arranques flaky. OllamaClientError es el camino de produccion
        # "Ollama no disponible" y el engine sigue resolviendo local_default.
        from nexo.ollama_client import OllamaClient, OllamaClientError

        self._start(
            patch.object(
                OllamaClient,
                "list_models",
                side_effect=OllamaClientError("sonda A4: sin Ollama en el arnes"),
            )
        )
        self._start(
            patch.object(
                OllamaClient,
                "show_model",
                side_effect=OllamaClientError("sonda A4: sin Ollama en el arnes"),
            )
        )
        from nexo.terminal.app import TerminalFaceApp

        factory = production_multiplexer_factory(data_root=self.data_root)

        def recording_factory(emit: Any) -> Any:
            def record_and_emit(event: dict[str, Any]) -> None:
                self.events(event)
                emit(event)

            return factory(record_and_emit)

        self.client = TerminalBridgeClient(recording_factory)
        self.app = TerminalFaceApp(bridge=self.client)
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.release.set()
        self.stream_release.set()
        if self.client is not None:
            self.client.close()
        # Cerrar los engines creados: en Windows un hilo de runtime que aun
        # escribiera el job dejaba el json bloqueado y el TemporaryDirectory
        # del test fallaba con PermissionError durante el teardown.
        for engine in reversed(self.engines):
            close = getattr(engine, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        wait_thread_cleanup(self)
        for active_patch in reversed(self._patches):
            active_patch.stop()
        self._patches.clear()

    def _start(self, active_patch: Any) -> None:
        active_patch.start()
        self._patches.append(active_patch)

    def _build_bridge_engine(
        self,
        workspace: str | None,
        *,
        data_root: str | None = None,
        conversation_id: str = CLI_CONVERSATION_ID,
        working_directory: str | None = None,
        resume_jobs: bool = False,
    ) -> Any:
        del workspace, working_directory, resume_jobs
        return self.make_engine(conversation_id, Path(data_root) if data_root else self.data_root)

    def make_engine(self, conversation_id: str, data_root: Path | None = None) -> Any:
        root = data_root or self.data_root
        store = ConversationScopeStore(root)
        try:
            scope = store.load(conversation_id)
        except FileNotFoundError:
            scope = store.create(conversation_id)
        scope = scope.open_as_project(self.project, data_root=store.data_root)
        store.save(scope)
        engine = _Harness(
            scripts=self.scripts,
            text=self.response_text,
            provider=ScriptedProvider,
            owner=self,
        )(scope, store)
        if not engine.session.mode_is_pinned:
            engine.mode = "depuracion"
        self.engines.append(engine)
        self._start(
            patch.object(
                engine.client,
                "list_models",
                return_value=tuple(profile.model for profile in engine.model_registry.iter_profiles()),
            )
        )
        return engine

    @property
    def engine(self) -> Any:
        assert self.engines
        return self.engines[-1]

    @staticmethod
    def last_user_prompt(request: Any) -> str:
        for message in reversed(request.messages):
            if message.role == "user" and isinstance(message.content, str):
                return message.content
        return ""

    def response_for(self, prompt: str) -> str:
        for marker, response in self.responses.items():
            if marker in prompt:
                return response
        return self.response_text

    def provider_entered(self, prompt: str) -> int:
        with self._provider_lock:
            index = len(self.calls)
            self.calls.append(prompt)
            self._active_calls += 1
            self.max_active_calls = max(self.max_active_calls, self._active_calls)
            return index

    def provider_finished(self) -> None:
        with self._provider_lock:
            self._active_calls -= 1

    def calls_containing(self, marker: str) -> list[str]:
        with self._provider_lock:
            return [prompt for prompt in self.calls if marker in prompt]

    def turn_events(self, event_type: str) -> list[dict[str, Any]]:
        return self.events.of(event_type)

    def new_non_daemon_threads(self) -> list[str]:
        # Solo hilos propios de Nexo (nexo-tui-bridge, nexo-face-engine-load,
        # workers nexo-bridge-*): los workers del pool de Textual (asyncio_N)
        # son no-daemon pero inocuos y se reciclan entre pruebas.
        return [
            thread.name
            for thread in threading.enumerate()
            if thread.ident not in self._baseline_threads
            and thread is not threading.current_thread()
            and not thread.daemon
            and thread.name.startswith("nexo")
        ]

    def report(self, label: str) -> None:
        result = {
            "case": label,
            "assistant": assistant_texts(self.app),
            "busy": self.app._busy,
            "turn_end": [event.get("status") for event in self.turn_events(protocol.EVT_TURN_END)],
            "provider_calls": len(self.calls),
        }
        print(json.dumps(result, ensure_ascii=True))


def assistant_texts(app: Any) -> list[str]:
    from nexo.terminal.widgets.markdown_message import MarkdownMessage

    return [widget.text.strip() for widget in app.query(MarkdownMessage)]


async def wait_ready(app: Any, pilot: Any, *, timeout: float = 20.0) -> None:
    await _wait_until(
        pilot,
        lambda: (
            app._engine is not None
            and not app._busy
            and bool(app.query("#welcome-card"))
            and "listo" in _rendered_text(app.query_one("#welcome-card").render())
        ),
        timeout=timeout,
    )


async def submit(app: Any, pilot: Any, text: str) -> None:
    from nexo.terminal.widgets.composer import Composer

    prompt = app.query_one("#prompt", Composer)
    prompt.focus()
    prompt.text = text
    await pilot.press("enter")


async def wait_assistant(app: Any, pilot: Any, text: str, *, count: int = 1, timeout: float = 20.0) -> None:
    try:
        await _wait_until(
            pilot,
            lambda: not app._busy and sum(text in message for message in assistant_texts(app)) == count,
            timeout=timeout,
        )
    except AssertionError as error:
        state = {
            "esperado": text,
            "mensajes": assistant_texts(app),
            "busy": app._busy,
            "queued": app._queued_turn,
            "draft": app._draft_text,
            "eventos": getattr(getattr(app, "_bridge", None), "_events", None),
        }
        raise AssertionError(json.dumps(state, ensure_ascii=True, default=str)) from error


class _ThreadProbe(Protocol):
    def new_non_daemon_threads(self) -> list[str]: ...


def wait_thread_cleanup(probe: _ThreadProbe, *, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while probe.new_non_daemon_threads() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not probe.new_non_daemon_threads(), probe.new_non_daemon_threads()
