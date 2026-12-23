from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from nexo.bridge.protocol import CONTRACT_NAME, PROTOCOL_VERSION
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore


class _OfflineInventoryServer(ThreadingHTTPServer):
    requests_seen: list[tuple[str, str]]


class _OfflineInventoryHandler(BaseHTTPRequestHandler):
    server: _OfflineInventoryServer

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def _json(self, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - nombre impuesto por BaseHTTPRequestHandler
        self.server.requests_seen.append(("GET", self.path))
        if self.path == "/api/tags":
            self._json({"models": [{"name": "nexo-e2e:latest"}]})
            return
        self.send_error(599, "el bridge intento contactar un endpoint no local de inventario")

    def do_POST(self) -> None:  # noqa: N802 - nombre impuesto por BaseHTTPRequestHandler
        length = int(self.headers.get("Content-Length", "0") or 0)
        self.rfile.read(length)
        self.server.requests_seen.append(("POST", self.path))
        if self.path == "/api/show":
            self._json({"capabilities": ["completion"], "details": {"family": "e2e"}})
            return
        self.send_error(599, "el bridge intento contactar un endpoint no local de inventario")


class _NdjsonProcess:
    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.process = process
        self.events: queue.Queue[dict[str, Any] | BaseException] = queue.Queue()
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                if line.strip():
                    self.events.put(json.loads(line))
        except BaseException as exc:  # pragma: no cover - surfaced by await_event
            self.events.put(exc)

    def send(self, payload: dict[str, object]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def await_event(self, event_type: str, *, timeout: float = 20.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        observed: list[dict[str, Any]] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stderr = self._stderr_if_exited()
                raise AssertionError(f"No llego el evento {event_type!r}; observados={observed!r}; stderr={stderr!r}")
            try:
                item = self.events.get(timeout=remaining)
            except queue.Empty:
                continue
            if isinstance(item, BaseException):
                raise AssertionError("El stdout del bridge no fue NDJSON valido") from item
            observed.append(item)
            if item.get("type") == event_type:
                return item

    def _stderr_if_exited(self) -> str:
        if self.process.poll() is None or self.process.stderr is None:
            return ""
        return self.process.stderr.read()


def _write_models_file(path: Path, base_url: str) -> None:
    path.write_text(
        "\n".join(
            (
                "model_selection:",
                "  mode: auto",
                "  default_backend: local_default",
                "  allow_runtime_switching: true",
                "  fallback_order:",
                "    - local_default",
                "    - cloud_probe",
                "local_default:",
                "  provider: ollama",
                "  model: nexo-e2e:latest",
                "  enabled: true",
                "cloud_probe:",
                "  provider: openai_compatible",
                "  model: forbidden-cloud-model",
                "  enabled: true",
                f"  base_url: {base_url}/cloud/v1",
                "  api_key_env: NEXO_E2E_CLOUD_KEY",
                "",
            )
        ),
        encoding="utf-8",
    )


def test_real_stdio_sidecar_composes_persisted_conversation_offline(tmp_path: Path) -> None:
    """Prueba el entrypoint real, su composicion productiva y el framing NDJSON."""

    data_root = tmp_path / "nexo-data"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    catalog.create("desktop-default", title="Fallback", activate=True)
    catalog.create("persisted-active", title="Persistida", activate=True)

    inventory_server = _OfflineInventoryServer(("127.0.0.1", 0), _OfflineInventoryHandler)
    inventory_server.requests_seen = []
    inventory_thread = threading.Thread(target=inventory_server.serve_forever, daemon=True)
    inventory_thread.start()
    base_url = f"http://127.0.0.1:{inventory_server.server_port}"
    models_file = tmp_path / "models.yaml"
    _write_models_file(models_file, base_url)

    env = os.environ.copy()
    env.update(
        {
            "CHATBOT_MODELS_FILE": str(models_file),
            "EMBEDDINGS_ENABLED": "0",
            "NEXO_ALLOW_CLOUD_FALLBACK": "0",
            "NEXO_ASK_BEFORE_CLOUD": "1",
            "NEXO_E2E_CLOUD_KEY": "present-but-forbidden",
            "NEXO_MODEL_PRIVACY_MODE": "local_first",
            "OLLAMA_BASE_URL": base_url,
            "OLLAMA_TIMEOUT_SECONDS": "2",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    root = Path(__file__).resolve().parents[1]
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "nexo.cli",
            "bridge",
            "--data-root",
            str(data_root),
            "--conversation-id",
            "desktop-default",
        ],
        cwd=root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="strict",
    )
    bridge = _NdjsonProcess(process)
    try:
        bridge.send({"type": "hello", "id": "hello-1"})
        ready = bridge.await_event("ready")
        assert ready["contract"] == CONTRACT_NAME
        assert ready["protocol"] == PROTOCOL_VERSION
        assert ready["capabilities"]["network"] is False
        assert ready["capabilities"]["processing"] == "threaded_cancelable"

        bridge.await_event("parallelism.changed")
        startup_catalog = bridge.await_event("conversation.catalog")
        assert startup_catalog["active_conversation_id"] == "persisted-active"
        summaries = {item["conversation_id"]: item for item in startup_catalog["conversations"]}
        assert summaries["persisted-active"]["title"] == "Persistida"
        assert summaries["desktop-default"]["title"] == "Fallback"

        bridge.send(
            {
                "type": "commands.list",
                "id": "commands-1",
                "conversation_id": "persisted-active",
            }
        )
        assert bridge.await_event("ack")["id"] == "commands-1"
        commands = bridge.await_event("commands.catalog")
        command_names = {item["name"] for item in commands["commands"]}
        assert {"/help", "/effort", "/model"} <= command_names

        bridge.send(
            {
                "type": "effort.set",
                "id": "effort-1",
                "conversation_id": "persisted-active",
                "effort": "high",
            }
        )
        assert bridge.await_event("ack")["id"] == "effort-1"
        assert bridge.await_event("effort.changed") == {
            "type": "effort.changed",
            "conversation_id": "persisted-active",
            "effort": "high",
        }

        bridge.send(
            {
                "type": "model.list",
                "id": "models-1",
                "conversation_id": "persisted-active",
            }
        )
        assert bridge.await_event("ack")["id"] == "models-1"
        model_catalog = bridge.await_event("model.catalog")
        model_ids = {item["target_id"] for item in model_catalog["models"]}
        assert "auto" in model_ids
        assert "ollama:nexo-e2e:latest" in model_ids
        assert "openai_compatible:forbidden-cloud-model" in model_ids

        bridge.send({"type": "shutdown", "id": "shutdown-1"})
        assert bridge.await_event("ack")["id"] == "shutdown-1"
        assert process.wait(timeout=15) == 0
        assert process.stderr is not None
        assert "Traceback" not in process.stderr.read()

        persisted = ConversationScopeStore(data_root).load("persisted-active")
        assert persisted.reasoning_effort.value == "high"
        assert ConversationCatalog(ConversationScopeStore(data_root)).active_conversation_id == "persisted-active"
        assert inventory_server.requests_seen
        assert all(path in {"/api/tags", "/api/show"} for _, path in inventory_server.requests_seen)
        assert not any(path.startswith("/cloud/") for _, path in inventory_server.requests_seen)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        inventory_server.shutdown()
        inventory_server.server_close()
        inventory_thread.join(timeout=2)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()
