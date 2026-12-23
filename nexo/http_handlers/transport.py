from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

from nexo.http_contracts import (
    MAX_BODY_BYTES,
    RATE_LIMIT_MAX_REQUESTS,
    RATE_LIMIT_WINDOW_SECONDS,
)
from nexo.http_handlers.types import HttpHandlerState

if TYPE_CHECKING:
    from email.message import Message
    from io import BufferedIOBase


_CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "base-uri 'none'",
        "connect-src 'self'",
        "form-action 'none'",
        "frame-ancestors 'none'",
        "img-src 'self' data:",
        "object-src 'none'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
    )
)


class HttpTransportMixin(HttpHandlerState):
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos aportados por la clase host concreta (_JobAPIHandler).
        _unauth_request_times: list[float] = []
        _auth_request_times: list[float] = []

        # Miembros aportados por BaseHTTPRequestHandler.
        headers: Message
        rfile: BufferedIOBase
        wfile: BufferedIOBase

        def send_response(self, code: int, message: str | None = None) -> None: ...
        def send_header(self, keyword: str, value: str) -> None: ...
        def end_headers(self) -> None: ...

    def _read_body(self) -> dict:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("Content-Length invalido.") from exc
        if length < 0:
            raise ValueError("Content-Length invalido.")
        if length > MAX_BODY_BYTES:
            self.rfile.read(min(length, MAX_BODY_BYTES + 1))
            raise ValueError("Body demasiado grande.")
        if not length:
            return {}
        try:
            payload = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            raise json.JSONDecodeError("JSON invalido", exc.doc, exc.pos) from exc
        if not isinstance(payload, dict):
            raise ValueError("Body JSON debe ser objeto.")
        return payload

    def _preflight_ok(self, *, require_json: bool) -> bool:
        # El rate limit se contabiliza en cubetas separadas (autenticada vs no
        # autenticada): una rafaga sin token queda acotada a 429 sin agotar ni
        # negar servicio a peticiones con token valido.
        authenticated = self._authorized()
        if self._rate_limited(authenticated=authenticated):
            # Drenar el cuerpo antes de responder evita que el cliente reciba un
            # RST (ConnectionAbortedError/WinError 10053) por escribir mientras el
            # server cierra el socket single-thread; la respuesta HTTP queda limpia.
            self._discard_body()
            self._json(429, {"error": "rate limit"})
            return False
        if not authenticated:
            self._discard_body()
            self._json(401, {"error": "unauthorized"})
            return False
        if require_json:
            content_type = (self.headers.get("Content-Type") or "").strip().lower()
            media_type = content_type.split(";", 1)[0].strip()
            if media_type != "application/json":
                self._discard_body()
                self._json(415, {"error": "Content-Type debe ser application/json"})
                return False
        return True

    def _discard_body(self) -> None:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            return
        self.rfile.read(length)

    def _authorized(self) -> bool:
        # start_server resuelve NEXO_HTTP_TOKEN/auth_token/token efimero una vez
        # y lo fija en la clase handler especifica de ese servidor. No releer el
        # entorno aqui evita cruzar tokens entre servidores ya levantados.
        expected = getattr(self, "auth_token", "").strip()
        if not expected:
            return False
        header = self.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        token = token or self.headers.get("X-Nexo-Token", "").strip()
        # Comparacion en tiempo constante para evitar timing attacks.
        try:
            return secrets.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))
        except (TypeError, UnicodeError):
            return False

    @classmethod
    def _rate_limit_bucket(cls, attr: str) -> list[float]:
        if attr not in cls.__dict__:
            setattr(cls, attr, [])
        return getattr(cls, attr)

    def _rate_limited(self, *, authenticated: bool = False) -> bool:
        now = time.monotonic()
        attr = "_auth_request_times" if authenticated else "_unauth_request_times"
        recent = [item for item in self._rate_limit_bucket(attr) if now - item <= RATE_LIMIT_WINDOW_SECONDS]
        setattr(self.__class__, attr, recent)
        if len(recent) >= RATE_LIMIT_MAX_REQUESTS:
            return True
        recent.append(now)
        return False

    def _json(self, code: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _html(self, code: int, payload: str) -> None:
        body = payload.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _text(self, code: int, payload: str, *, content_type: str = "text/plain; charset=utf-8") -> None:
        body = payload.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def _serve_report_file(self, path: str) -> None:
        parts = [unquote(item) for item in path.split("/") if item]
        if len(parts) != 3:
            self._json(404, {"error": "not found"})
            return
        _, job_id, filename = parts
        if filename not in {"report.md", "report.json", "safe_diff.patch", "timeline.jsonl"}:
            self._json(404, {"error": "not found"})
            return
        try:
            job = self.runtime.get_job(job_id)
        except (FileNotFoundError, ValueError) as exc:
            from nexo.redaction import redact_sensitive_text

            self._json(404, {"error": redact_sensitive_text(str(exc), 600)})
            return
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        report_dir = artifacts.get("mission_report_dir")
        if not report_dir and artifacts.get("mission_report_path"):
            report_dir = str(Path(str(artifacts.get("mission_report_path"))).parent)
        if not report_dir:
            self._json(404, {"error": "report not found"})
            return
        reports_root = (self.runtime.job_store.jobs_dir.parent / "reports").resolve()
        base = Path(str(report_dir)).resolve()
        try:
            base.relative_to(reports_root)
        except ValueError:
            self._json(404, {"error": "report outside allowed directory"})
            return
        target = (base / filename).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            self._json(404, {"error": "not found"})
            return
        if not target.is_file():
            self._json(404, {"error": "report not found"})
            return
        content_type = "application/json; charset=utf-8" if filename.endswith(".json") else "text/plain; charset=utf-8"
        from nexo.redaction import redact_sensitive_text

        self._text(
            200,
            redact_sensitive_text(target.read_text(encoding="utf-8", errors="replace")),
            content_type=content_type,
        )

    def _method_not_allowed(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, POST")
        self.send_header("Content-Length", "0")
        self._send_security_headers()
        self.end_headers()
