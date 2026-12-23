"""NEXO-2a4.37: el Bearer de GitHub no viaja a otro origen por una redireccion.

Servidores HTTP reales en loopback: el primero redirige y el segundo registra quien llega.
"""

from __future__ import annotations

import threading
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nexo.git_workflow import GitRemoteError, _github_headers, _SameOriginRedirectHandler, _urllib_json_request


class _Target(BaseHTTPRequestHandler):
    hits: list[tuple[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append((self.path, self.headers.get("Authorization", "")))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def _redirector(location: str, code: int = 301) -> type[_Target]:
    class _Redirect(_Target):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/moved"):
                self.send_response(code)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            super().do_GET()

    return _Redirect


class GitHubRedirectLoopbackTests(unittest.TestCase):
    def setUp(self) -> None:
        _Target.hits = []
        self.servers: list[ThreadingHTTPServer] = []

    def tearDown(self) -> None:
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()

    def _serve(self, handler: type[BaseHTTPRequestHandler]) -> str:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_cross_origin_redirect_never_receives_bearer(self) -> None:
        evil = self._serve(_Target)
        base = self._serve(_redirector(evil + "/evil"))
        with self.assertRaises(GitRemoteError):
            _urllib_json_request("GET", base + "/moved", _github_headers("ghp_secreto"), None)
        self.assertEqual(_Target.hits, [])

    def test_same_origin_redirect_is_followed_keeping_bearer(self) -> None:
        # GitHub devuelve 301 legitimos al renombrar repos, dentro de api.github.com.
        base = self._serve(_redirector("/new/path"))
        result = _urllib_json_request("GET", base + "/moved", _github_headers("ghp_secreto"), None)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(_Target.hits, [("/new/path", "Bearer ghp_secreto")])

    def test_same_origin_redirect_loop_ends_in_git_remote_error(self) -> None:
        # Limite de saltos: un bucle dentro del mismo origen no cuelga ni reenvia sin fin.
        base = self._serve(_redirector("/moved"))
        with self.assertRaises(GitRemoteError):
            _urllib_json_request("GET", base + "/moved", _github_headers("ghp_secreto"), None)
        self.assertEqual(_Target.hits, [])


class SameOriginRedirectDecisionTests(unittest.TestCase):
    """Revision Opus de NEXO-2a4.37: casos de origen que el loopback no cubre."""

    def _follows(self, source: str, location: str) -> bool:
        req = urllib.request.Request(source, headers=_github_headers("ghp_secreto"), method="GET")
        handler = _SameOriginRedirectHandler()
        # Igual que HTTPRedirectHandler.http_error_302: el Location relativo se resuelve antes.
        newurl = urllib.parse.urljoin(source, location)
        return handler.redirect_request(req, None, 301, "Moved", {}, newurl) is not None

    def test_relative_and_same_origin_locations_are_followed(self) -> None:
        base = "https://api.github.com/repos/a/b"
        self.assertTrue(self._follows(base, "/repositories/1"))
        self.assertTrue(self._follows(base, "../c"))
        self.assertTrue(self._follows(base, "https://API.GitHub.com/repositories/1"))

    def test_implicit_and_explicit_default_port_are_the_same_origin(self) -> None:
        self.assertTrue(self._follows("https://api.github.com/x", "https://api.github.com:443/y"))
        self.assertTrue(self._follows("https://api.github.com:443/x", "https://api.github.com/y"))

    def test_scheme_host_port_or_userinfo_tricks_are_refused(self) -> None:
        base = "https://api.github.com/repos/a/b"
        for location in (
            "http://api.github.com/repos/a/b",  # downgrade a texto plano
            "https://api.github.com:8443/repos/a/b",
            "https://evil.example/repos/a/b",
            "//evil.example/repos/a/b",
            "https://api.github.com@evil.example/",
            "https://api.github.com.evil.example/",
            "https://api.github.com:notaport/",
        ):
            with self.subTest(location=location):
                self.assertFalse(self._follows(base, location))
        # Un upgrade http->https tambien cambia de origen: se rechaza (la API de GitHub ya es https).
        self.assertFalse(self._follows("http://api.github.com/x", "https://api.github.com/x"))


if __name__ == "__main__":
    unittest.main()
