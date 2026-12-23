"""Regression tests for chatbot/http_server.py hardening.

Covers the confirmed flaw: the request handler set no socket read timeout, so a
slow/half-open loopback client (dribbling the request line, headers, or body)
could wedge the single-threaded HTTP control plane indefinitely.

These tests FAIL on the pre-fix handler (timeout = None) and PASS once the
handler declares a finite `timeout` class attribute.
"""

from __future__ import annotations

import json
import shutil
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.event_bus import EventBus
from nexo.http_server import _JobAPIHandler
from nexo.operational_memory import OperationalMemory
from tests.http_test_utils import start_loopback_server


class HttpServerTimeoutTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"http-hardening-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        data_dir = self.root / ".chatbot_data" / "test"
        event_bus = EventBus.for_data_dir(data_dir)
        operational_memory = OperationalMemory.for_data_dir(data_dir)
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=data_dir,
            event_bus=event_bus,
            operational_memory=operational_memory,
        )
        # Guardamos/restauramos el timeout de clase para no contaminar otros tests.
        self._original_timeout = _JobAPIHandler.timeout
        self.server = None

    def tearDown(self) -> None:
        _JobAPIHandler.timeout = self._original_timeout
        try:
            if self.server is not None:
                self.server.shutdown()
        finally:
            if self.server is not None:
                self.server.server_close()
            shutil.rmtree(self.root, ignore_errors=True)

    def test_handler_declares_finite_socket_timeout(self) -> None:
        """El handler debe fijar un timeout finito (no None) para el socket."""
        self.assertIsNotNone(
            _JobAPIHandler.timeout,
            "El handler HTTP no fija timeout de socket: un cliente lento puede colgar el servidor.",
        )
        self.assertIsInstance(_JobAPIHandler.timeout, (int, float))
        self.assertGreater(_JobAPIHandler.timeout, 0)

    def test_slow_client_does_not_wedge_server_for_other_requests(self) -> None:
        """Una conexion lenta/half-open no debe bloquear el resto de la API.

        Sin el fix (timeout = None) la lectura del socket se queda colgada para
        siempre y, como el servidor es single-thread, la peticion normal nunca se
        atiende dentro de la ventana esperada -> el test falla por timeout propio.
        Con el fix, la conexion lenta se descarta tras `timeout` segundos y el
        servidor sigue atendiendo.
        """
        # El test depende del fix: si el handler no declara un timeout finito
        # (estado pre-fix => None) no hay nada que comprimir y la prueba falla
        # aqui, replicando el cuelgue indefinido que el fix corrige.
        configured = _JobAPIHandler.timeout
        self.assertIsNotNone(
            configured,
            "Sin timeout de socket el servidor queda colgado por un cliente lento.",
        )
        # Reducimos el timeout REAL (ya finito por el fix) para que la prueba
        # corra rapido; no inventamos el atributo, solo ajustamos su valor.
        _JobAPIHandler.timeout = 1.0
        self.server, self.port = start_loopback_server(self.runtime)

        # Conexion lenta: enviamos una linea de peticion parcial y nos quedamos
        # callados, simulando un cliente que gotea sin completar la peticion.
        slow = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            slow.sendall(b"GET /sta")  # request line incompleta, sin CRLF

            # Peticion normal desde otro hilo; debe completarse pese a la lenta.
            result: dict[str, object] = {}

            def _do_normal() -> None:
                try:
                    url = f"http://127.0.0.1:{self.port}/status"
                    request = urllib.request.Request(
                        url,
                        headers={"X-Nexo-Token": str(getattr(self.server, "nexo_auth_token", ""))},
                    )
                    with urllib.request.urlopen(request, timeout=8) as resp:
                        result["status"] = resp.status
                        result["body"] = json.loads(resp.read())
                except Exception as exc:  # noqa: BLE001 - lo registramos para el assert
                    result["error"] = repr(exc)

            worker = threading.Thread(target=_do_normal)
            start = time.monotonic()
            worker.start()
            # Margen: timeout(1s) de la conexion lenta + atencion de la normal.
            worker.join(timeout=10)
            elapsed = time.monotonic() - start

            self.assertFalse(
                worker.is_alive(),
                "La peticion normal quedo bloqueada por una conexion lenta (servidor colgado).",
            )
            self.assertNotIn("error", result, f"La peticion normal fallo: {result.get('error')}")
            self.assertEqual(result.get("status"), 200)
            self.assertIn("queued_count", result.get("body", {}))
            # Debe resolverse en tiempo razonable (mucho menos que un cuelgue infinito).
            self.assertLess(elapsed, 9.5)
        finally:
            try:
                slow.close()
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
