"""A14 residual: los GET a proveedores (catalogo de modelos, prueba de credencial) no siguen redirecciones.

Usa servidores HTTP reales en loopback: el primero responde 302 hacia el segundo y el
segundo registra si alguien llego a pedirle algo (con o sin credenciales).
"""

from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nexo.credentials import test_connection as probe_connection
from nexo.ollama_client import OllamaClient, OllamaClientError


class _Target(BaseHTTPRequestHandler):
    hits: list[tuple[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append((self.path, self.headers.get("Authorization", "")))
        body = b'{"models": [], "data": []}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def _redirector(location: str) -> type[BaseHTTPRequestHandler]:
    class _Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            return

    return _Redirect


class RedirectGetLoopbackTests(unittest.TestCase):
    def setUp(self) -> None:
        _Target.hits = []
        self.target = ThreadingHTTPServer(("127.0.0.1", 0), _Target)
        self.target_url = f"http://127.0.0.1:{self.target.server_address[1]}/evil"
        self.redirect = ThreadingHTTPServer(("127.0.0.1", 0), _redirector(self.target_url))
        self.base_url = f"http://127.0.0.1:{self.redirect.server_address[1]}"
        for srv in (self.target, self.redirect):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        for srv in (self.target, self.redirect):
            srv.shutdown()
            srv.server_close()

    def test_ollama_list_models_does_not_follow_redirect(self) -> None:
        client = OllamaClient(base_url=self.base_url, model="llama3", timeout_seconds=5)
        with self.assertRaises(OllamaClientError):
            client.list_models(force=True)
        self.assertEqual(_Target.hits, [])

    def test_credential_probe_does_not_forward_bearer_on_redirect(self) -> None:
        result = probe_connection(base_url=self.base_url + "/v1", api_key="sk-secreto", timeout_seconds=5)
        self.assertEqual(_Target.hits, [])
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
