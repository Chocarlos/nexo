from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nexo.web_tools import _urllib_fetch


class _TargetHandler(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self) -> None:
        type(self).hits += 1
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"internal response")

    def log_message(self, format: str, *args: object) -> None:
        return


class _RedirectHandler(BaseHTTPRequestHandler):
    target = ""

    def do_GET(self) -> None:
        self.send_response(302)
        self.send_header("Location", type(self).target)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


class WebRedirectSecurityTests(unittest.TestCase):
    def test_approved_official_url_cannot_redirect_to_another_origin(self) -> None:
        target = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
        redirect = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (target, redirect)]
        for thread in threads:
            thread.start()
        _TargetHandler.hits = 0
        _RedirectHandler.target = f"http://127.0.0.1:{target.server_port}/sensitive"
        try:
            with self.assertRaises(RuntimeError):
                _urllib_fetch(f"http://127.0.0.1:{redirect.server_port}/approved")
            self.assertEqual(_TargetHandler.hits, 0)
        finally:
            for server in (redirect, target):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
