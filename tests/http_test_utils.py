from __future__ import annotations

from http.server import HTTPServer

from nexo.http_server import start_server


def start_loopback_server(runtime, *, engine=None, auth_token: str | None = None) -> tuple[HTTPServer, int]:
    """Start the real loopback HTTP server using kernel-assigned port 0."""
    server = start_server(runtime, port=0, engine=engine, auth_token=auth_token)
    return server, int(server.server_address[1])
