from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from nexo.ollama_client import ChatClientError, OllamaClient, OpenAICompatibleClient
from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore


@pytest.mark.parametrize("header", ["Authorization", "Proxy-Authorization", "authorization"])
@pytest.mark.parametrize("token", ["YTpB", "Yjpi", "YTo=", "YTo"])
def test_basic_credentials_are_redacted_without_entropy_or_length_threshold(
    tmp_path: Path, header: str, token: str
) -> None:
    text = f"{header}: Basic {token}"
    assert token not in redact_sensitive_text(text)
    quoted = f'{{"{header}": "Basic {token}"}}'
    assert token not in redact_sensitive_text(quoted)
    store = JsonlStore(tmp_path / "records.jsonl")
    store.append({"message": text})
    assert token not in (tmp_path / "records.jsonl").read_text(encoding="utf-8")


def test_basic_natural_language_is_preserved() -> None:
    assert (
        redact_sensitive_text("Basic internationalization and Basic YTpB outside a header")
        == "Basic internationalization and Basic YTpB outside a header"
    )


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("provider", ["ollama", "openai"])
def test_inference_does_not_follow_redirect_to_another_origin(status: int, provider: str) -> None:
    received = []

    class Destination(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            self.reply()

        def do_GET(self):
            received.append(b"GET")
            self.reply()

        def reply(self):
            body = json.dumps({"message": {"content": "ok"}, "choices": [{"message": {"content": "ok"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), Destination)

    class Source(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(status)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/other")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    source = ThreadingHTTPServer(("127.0.0.1", 0), Source)
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (source, target)]
    for thread in threads:
        thread.start()
    try:
        url = f"http://127.0.0.1:{source.server_port}"
        client = (
            OllamaClient(url, "local", timeout_seconds=3)
            if provider == "ollama"
            else OpenAICompatibleClient(url, require_api_key=False, timeout_seconds=3)
        )
        error = None
        try:
            client.chat([{"role": "user", "content": "prompt sintetico privado"}], model="local")
        except (ChatClientError, ValueError) as exc:
            error = exc
        assert received == [], "se contacto un origen no autorizado"
        assert isinstance(error, ChatClientError)
        assert "redireccion" in str(error).lower()
    finally:
        for server in (source, target):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=3)
