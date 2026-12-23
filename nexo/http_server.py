from __future__ import annotations

import ipaddress
import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from nexo.console_web import render_console_html
from nexo.dashboard import render_dashboard_gate_html
from nexo.http_contracts import MAX_BODY_BYTES
from nexo.http_handlers import HttpPayloadMixin, HttpTransportMixin
from nexo.http_handlers.engine_owner import HttpEngineOwner
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.http_handlers.tick_worker import CoalescingTickWorker
from nexo.http_routes import dispatch_get, dispatch_post
from nexo.model_router import ModelRoutingPolicy
from nexo.models import ModelRegistry
from nexo.runtime.locking import RuntimeBusyError, bounded_lock_wait

if TYPE_CHECKING:
    from nexo.agent_runtime import AgentRuntime
    from nexo.core import ChatbotEngine
    from nexo.tools import AgentToolRegistry

# MAX_BODY_BYTES se re-exporta para tests/consumidores del modulo HTTP.
__all__ = ["start_server", "generate_ephemeral_token", "MAX_BODY_BYTES"]

# Cuanto espera la hebra HTTP el lock del runtime antes de responder 503.
RUNTIME_LOCK_WAIT_SECONDS = 2.0


class _JobAPIHandler(HttpPayloadMixin, HttpTransportMixin, BaseHTTPRequestHandler):
    runtime: AgentRuntime
    engine: ChatbotEngine | None = None
    tool_registry: AgentToolRegistry | None = None
    model_registry: ModelRegistry | None = None
    workspace_root: Path | None = None
    model_routing_policy: ModelRoutingPolicy = ModelRoutingPolicy()
    auth_token: str = ""
    # Grants confirm_strict per-accion para acciones destructivas via HTTP (no
    # constante compartida): no-adivinable, single-use, TTL, ligado al digest de
    # la accion. Uno por servidor (en memoria; un restart invalida pendientes).
    http_action_grants: HttpActionGrantStore | None = None
    # Worker de POST /tick (uno por servidor; ver http_handlers/tick_worker.py).
    tick_worker: CoalescingTickWorker | None = None
    # Unico escritor del estado de proyecto activo (engine/runtime/raiz/tick).
    engine_owner: HttpEngineOwner | None = None
    # Timeout de lectura del socket de la peticion (segundos). BaseHTTPRequestHandler
    # lo aplica via socket.settimeout en setup(); sin el, un cliente lento/half-open
    # (cabeceras o cuerpo a goteo) cuelga indefinidamente el servidor single-thread
    # y puede retener el _lock global, negando servicio a toda la API HTTP local.
    # Threading-native: settimeout sobre el socket bloqueante, sin asyncio.
    timeout: float = 30
    # Serializacion DELIBERADA: el servidor es loopback-only y single-thread, y todas
    # las peticiones toman este _lock global durante el dispatch. Asi se evitan carreras
    # read-modify-write sobre el JobStore/estado en memoria sin locks finos por recurso.
    # Trade-off conocido (ver QA I14): un endpoint lento (pyright/tsc/reporte grande)
    # serializa toda la API local hasta `timeout`s. Aceptable para un servidor local
    # mono-usuario; NO migrar a ThreadingHTTPServer sin introducir locks por recurso.
    _lock: threading.Lock = threading.Lock()
    _unauth_request_times: list[float] = []
    _auth_request_times: list[float] = []

    def _client_is_loopback(self) -> bool:
        try:
            return _is_loopback_host(self.client_address[0])
        except (IndexError, TypeError, AttributeError):
            return False

    def _request_has_auth_token(self) -> bool:
        header = self.headers.get("Authorization", "")
        bearer = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return bool(bearer or self.headers.get("X-Nexo-Token", "").strip())

    def _request_host_is_loopback(self) -> bool:
        values = self.headers.get_all("Host")
        return values is not None and len(values) == 1 and _is_loopback_request_host(values[0])

    def _reject_non_loopback_request_host(self) -> bool:
        if self._request_host_is_loopback():
            return False
        self._discard_body()
        self._json(400, {"error": "Host debe ser localhost/loopback"})
        return True

    def do_GET(self) -> None:
        with self._lock:
            if self._reject_non_loopback_request_host():
                return
            parsed = urlparse(self.path)
            # GAP-NEXO-003 (Console web): SOLO el GET bootstrap de /console se sirve
            # con exencion de auth y SOLO desde loopback. No se inyecta el bearer en
            # HTML: la pagina pide el token que la CLI imprime y lo mantiene solo en
            # memoria de pagina. TODOS los endpoints de datos y POST siguen token-gated.
            if parsed.path == "/console" and self._client_is_loopback():
                self._html(200, render_console_html(""))
                return
            if parsed.path == "/dashboard" and self._client_is_loopback() and not self._request_has_auth_token():
                self._html(200, render_dashboard_gate_html())
                return
            if not self._preflight_ok(require_json=False):
                return
            self._dispatch_bounded(dispatch_get, parsed)

    def do_POST(self) -> None:
        with self._lock:
            if self._reject_non_loopback_request_host():
                return
            if not self._preflight_ok(require_json=True):
                return
            self._dispatch_bounded(dispatch_post, urlparse(self.path))

    def _dispatch_bounded(self, dispatch, parsed) -> None:
        # La hebra HTTP espera el lock del runtime solo un tiempo acotado: si un tick
        # largo lo retiene, la peticion responde 503 en vez de congelar la API
        # (ProjectMem #0001). Los mutadores siguen todos bajo _mutation_lock.
        try:
            with bounded_lock_wait(RUNTIME_LOCK_WAIT_SECONDS):
                dispatch(self, parsed)
        except RuntimeBusyError as exc:
            body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Retry-After", "2")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(body)

    def do_HEAD(self) -> None:
        self._method_not_allowed()

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_PATCH(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def do_OPTIONS(self) -> None:
        self._method_not_allowed()

    def log_message(self, fmt: str, *args: object) -> None:
        pass


def _handler_for_server(
    *,
    runtime: AgentRuntime,
    engine: ChatbotEngine | None,
    expected_token: str,
) -> type[_JobAPIHandler]:
    handler_attrs: dict[str, object] = {
        "runtime": runtime,
        "engine": engine,
        "tool_registry": None,
        "model_registry": None,
        "workspace_root": None,
        "model_routing_policy": ModelRoutingPolicy(),
        "auth_token": expected_token,
        "http_action_grants": HttpActionGrantStore(),
        "tick_worker": CoalescingTickWorker(runtime.tick),
        "_lock": threading.Lock(),
        "_unauth_request_times": [],
        "_auth_request_times": [],
    }
    if engine is not None:
        handler_attrs["tool_registry"] = getattr(engine, "tool_registry", None)
        handler_attrs["model_registry"] = getattr(engine, "model_registry", None)
        workspace = getattr(getattr(engine, "settings", None), "workspace_path", None)
        handler_attrs["workspace_root"] = Path(workspace) if workspace else None
        settings = getattr(engine, "settings", None)
        handler_attrs["model_routing_policy"] = ModelRoutingPolicy(
            privacy_mode=str(getattr(settings, "model_privacy_mode", "local_first")),
            allow_cloud_fallback=bool(getattr(settings, "allow_cloud_fallback", False)),
            ask_before_cloud=bool(getattr(settings, "ask_before_cloud", True)),
        )
    handler_cls = type("_NexoJobAPIHandler", (_JobAPIHandler,), handler_attrs)
    handler_cls.engine_owner = HttpEngineOwner(handler_cls, handler_cls.tick_worker)
    return handler_cls


class _NexoHTTPServer(HTTPServer):
    """HTTPServer de una hebra que ademas cierra el worker de ticks al apagarse."""

    nexo_tick_worker: CoalescingTickWorker | None = None
    nexo_engine_owner: HttpEngineOwner | None = None
    # Token de sesion de la API local; start_server lo fija antes de servir.
    nexo_auth_token: str = ""

    def server_close(self) -> None:
        if self.nexo_tick_worker is not None:
            self.nexo_tick_worker.close()
        super().server_close()


def generate_ephemeral_token() -> str:
    """Token de sesion para asegurar la API local cuando no hay NEXO_HTTP_TOKEN."""
    return secrets.token_urlsafe(32)


def start_server(
    runtime: AgentRuntime,
    host: str = "127.0.0.1",
    port: int = 7654,
    *,
    engine: ChatbotEngine | None = None,
    auth_token: str | None = None,
) -> HTTPServer:
    if not _is_loopback_host(host):
        raise ValueError("HTTP server only supports localhost/loopback hosts.")
    # Fail-closed: NEXO_HTTP_TOKEN tiene prioridad; si no hay token explicito,
    # se genera uno efimero para esta sesion. Loopback limita superficie de red,
    # pero no es autenticacion.
    expected_token = (
        os.getenv("NEXO_HTTP_TOKEN", "").strip() or (auth_token or "").strip() or generate_ephemeral_token()
    )
    handler_cls = _handler_for_server(runtime=runtime, engine=engine, expected_token=expected_token)
    server = _NexoHTTPServer((host, port), handler_cls)
    server.nexo_tick_worker = handler_cls.tick_worker
    server.nexo_engine_owner = handler_cls.engine_owner
    server.nexo_auth_token = expected_token
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _is_loopback_host(host: str) -> bool:
    normalized = str(host or "").strip().lower()
    if normalized == "localhost":
        return True
    if not normalized:
        return False
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _is_loopback_request_host(host_header: str) -> bool:
    """Validate Host without DNS resolution to prevent local DNS rebinding."""

    raw = str(host_header or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(f"//{raw}")
        port = parsed.port
    except ValueError:
        return False
    if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        return False
    if port is not None and not 0 <= port <= 65535:
        return False
    hostname = str(parsed.hostname or "").rstrip(".")
    return _is_loopback_host(hostname)
