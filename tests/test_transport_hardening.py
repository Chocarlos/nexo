from __future__ import annotations

import io
import os
import unittest
from unittest.mock import patch

from nexo.http_contracts import MAX_BODY_BYTES
from nexo.http_handlers.transport import HttpTransportMixin


class _TrackingReader(io.BytesIO):
    """BytesIO que registra los argumentos pasados a read().

    Permite comprobar que _read_body NO realiza una lectura sin limite
    (read(-1) -> hasta EOF) cuando llega un Content-Length negativo.
    """

    def __init__(self, data: bytes = b"") -> None:
        super().__init__(data)
        self.read_calls: list[int | None] = []

    def read(self, size: int | None = -1) -> bytes:  # type: ignore[override]
        self.read_calls.append(size)
        return super().read(size)


class _Handler(HttpTransportMixin):
    """Handler minimo que compone el mixin sin dependencias de runtime."""

    _unauth_request_times: list[float] = []
    _auth_request_times: list[float] = []

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}
        self.rfile = _TrackingReader()
        self.wfile = io.BytesIO()
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, name: str, value: str) -> None:
        self.response_headers[name] = value

    def end_headers(self) -> None:
        pass


class NegativeContentLengthHardeningTests(unittest.TestCase):
    """Finding 16: un Content-Length negativo evita el tope de 64KB y dispara read(-1)."""

    def test_negative_content_length_raises_without_unbounded_read(self) -> None:
        handler = _Handler()
        # Cuerpo enorme disponible en el socket: si el guard fallara, read(-1)
        # lo cargaria entero en memoria (el defecto que arregla el fix).
        oversized = b"a" * (MAX_BODY_BYTES * 4)
        handler.rfile = _TrackingReader(oversized)
        handler.headers = {"Content-Length": "-1"}

        with self.assertRaisesRegex(ValueError, "Content-Length invalido"):
            handler._read_body()

        # El guard debe rechazar ANTES de leer: ninguna lectura del cuerpo.
        self.assertEqual(handler.rfile.read_calls, [])

    def test_large_negative_content_length_also_rejected_without_read(self) -> None:
        handler = _Handler()
        handler.rfile = _TrackingReader(b"x" * (MAX_BODY_BYTES * 2))
        handler.headers = {"Content-Length": "-100000"}

        with self.assertRaisesRegex(ValueError, "Content-Length invalido"):
            handler._read_body()

        self.assertEqual(handler.rfile.read_calls, [])

    def test_oversize_positive_length_still_capped(self) -> None:
        # Comprobacion de no-regresion: el tope superior sigue activo y lee
        # como mucho MAX_BODY_BYTES + 1 antes de rechazar.
        handler = _Handler()
        handler.rfile = _TrackingReader(b"y" * (MAX_BODY_BYTES * 2))
        handler.headers = {"Content-Length": str(MAX_BODY_BYTES + 50)}

        with self.assertRaisesRegex(ValueError, "demasiado grande"):
            handler._read_body()

        self.assertEqual(handler.rfile.read_calls, [MAX_BODY_BYTES + 1])


class NonAsciiTokenHardeningTests(unittest.TestCase):
    """Finding 38: un token no-ASCII en Authorization/X-Nexo-Token rompia el auth con TypeError."""

    def test_non_ascii_bearer_token_denies_without_raising(self) -> None:
        handler = _Handler()
        handler.auth_token = "local-secret"
        with patch.dict(os.environ, {"NEXO_HTTP_TOKEN": "local-secret"}, clear=False):
            # http.server decodifica cabeceras como ISO-8859-1 -> str no-ASCII.
            handler.headers = {"Authorization": "Bearer caf\xe9-\xf1"}
            result = handler._authorized()
        self.assertFalse(result)

    def test_non_ascii_x_nexo_token_denies_without_raising(self) -> None:
        handler = _Handler()
        handler.auth_token = "local-secret"
        with patch.dict(os.environ, {"NEXO_HTTP_TOKEN": "local-secret"}, clear=False):
            handler.headers = {"X-Nexo-Token": "secreto-\xf1\xe9"}
            result = handler._authorized()
        self.assertFalse(result)

    def test_non_ascii_expected_token_fails_closed(self) -> None:
        # Incluso si el token esperado (config del operador) es no-ASCII y el
        # cliente envia uno ASCII distinto, debe denegar sin lanzar excepcion.
        handler = _Handler()
        handler.auth_token = "secreto-\xf1"
        with patch.dict(os.environ, {"NEXO_HTTP_TOKEN": "secreto-\xf1"}, clear=False):
            handler.headers = {"X-Nexo-Token": "otro-token"}
            result = handler._authorized()
        self.assertFalse(result)

    def test_valid_ascii_token_still_authorizes(self) -> None:
        # No-regresion: el camino legitimo ASCII sigue concediendo acceso.
        handler = _Handler()
        handler.auth_token = "local-secret"
        with patch.dict(os.environ, {"NEXO_HTTP_TOKEN": "local-secret"}, clear=False):
            handler.headers = {"X-Nexo-Token": "local-secret"}
            self.assertTrue(handler._authorized())
            handler.headers = {"Authorization": "Bearer local-secret"}
            self.assertTrue(handler._authorized())


if __name__ == "__main__":
    unittest.main()
