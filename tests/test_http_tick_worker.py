"""POST /tick fuera de la hebra HTTP y espera acotada del lock (ProjectMem #0001)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from nexo.agent_runtime import AgentRuntime
from nexo.http_handlers.tick_worker import CoalescingTickWorker
from nexo.http_server import start_server
from nexo.runtime.execution import JobExecutor
from nexo.runtime.locking import RuntimeBusyError, bounded_lock_wait, synchronized
from nexo.runtime.storage import JobStore


class CoalescingTickWorkerTests(unittest.TestCase):
    def test_returns_result_when_tick_finishes_in_time(self) -> None:
        worker = CoalescingTickWorker(lambda: "snapshot")
        self.assertEqual(worker.request(2.0), (True, "snapshot"))

    def test_slow_tick_returns_pending_and_concurrent_requests_coalesce(self) -> None:
        release = threading.Event()
        calls: list[int] = []

        def slow_tick() -> str:
            calls.append(1)
            release.wait(5)
            return "listo"

        worker = CoalescingTickWorker(slow_tick)
        self.assertEqual(worker.request(0.05), (False, None))
        self.assertEqual(worker.request(0.05), (False, None))
        release.set()
        self.assertEqual(worker.request(5.0), (True, "listo"))
        self.assertEqual(len(calls), 1)

    def test_tick_error_is_reraised_in_waiting_thread(self) -> None:
        def broken() -> None:
            raise ValueError("fallo del tick")

        worker = CoalescingTickWorker(broken)
        with self.assertRaisesRegex(ValueError, "fallo del tick"):
            worker.request(2.0)

    def test_closed_worker_rejects_new_ticks(self) -> None:
        worker = CoalescingTickWorker(lambda: "x")
        worker.close()
        with self.assertRaises(RuntimeError):
            worker.request(1.0)

    def test_close_waits_for_running_tick_within_bound(self) -> None:
        # NEXO-1bn.4 M6: close() espera al tick en curso, con plazo acotado.
        started = threading.Event()
        release = threading.Event()
        finished: list[str] = []

        def slow_tick() -> str:
            started.set()
            release.wait(5)
            finished.append("tick")
            return "listo"

        worker = CoalescingTickWorker(slow_tick)
        self.assertEqual(worker.request(0.0), (False, None))
        self.assertTrue(started.wait(2))
        threading.Timer(0.1, release.set).start()
        self.assertTrue(worker.close(wait_seconds=5.0))
        self.assertEqual(finished, ["tick"])

    def test_close_gives_up_after_bound_and_logs(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        worker = CoalescingTickWorker(lambda: release.wait(5))
        self.assertEqual(worker.request(0.0), (False, None))
        with self.assertLogs("nexo.http_handlers.tick_worker", level="WARNING"):
            self.assertFalse(worker.close(wait_seconds=0.05))
        with self.assertRaises(RuntimeError):
            worker.request(0.0)


class _Locked:
    def __init__(self) -> None:
        self._mutation_lock = threading.RLock()

    @synchronized
    def mutate(self) -> str:
        return "ok"


class BoundedLockWaitTests(unittest.TestCase):
    def test_bounded_wait_raises_busy_when_lock_is_held_elsewhere(self) -> None:
        target = _Locked()
        holding = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with target._mutation_lock:
                holding.set()
                release.wait(5)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.assertTrue(holding.wait(2))
        try:
            with bounded_lock_wait(0.05), self.assertRaises(RuntimeBusyError):
                target.mutate()
        finally:
            release.set()
            holder.join(2)
        with bounded_lock_wait(0.5):
            self.assertEqual(target.mutate(), "ok")

    def test_unbounded_threads_keep_blocking_semantics(self) -> None:
        target = _Locked()
        self.assertEqual(target.mutate(), "ok")
        with bounded_lock_wait(0.5):
            pass
        self.assertEqual(target.mutate(), "ok")


class HttpTickAndBusyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.runtime = AgentRuntime(job_store=JobStore(Path(self._tmp.name) / "jobs"), executor=JobExecutor())
        self.server = start_server(self.runtime, host="127.0.0.1", port=0, auth_token="tok-tick")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _call(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict, dict]:
        data = json.dumps(payload or {}).encode() if method == "POST" else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Authorization", "Bearer tok-tick")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}"), dict(exc.headers)

    def test_slow_tick_answers_202_and_status_stays_available(self) -> None:
        release = threading.Event()
        original_tick = self.runtime.tick

        def slow_tick():
            release.wait(10)
            return original_tick()

        self.runtime.tick = slow_tick  # type: ignore[method-assign]
        self.server.nexo_tick_worker._tick = slow_tick  # el worker captura tick al crear el servidor
        try:
            code, body, _ = self._call("POST", "/tick")
            self.assertEqual(code, 202)
            self.assertEqual(body["status"], "tick_en_curso")
            status_code, _, _ = self._call("GET", "/status")
            self.assertEqual(status_code, 200)
        finally:
            release.set()

    def test_mutating_route_answers_503_while_runtime_lock_is_held(self) -> None:
        holding = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with self.runtime._mutation_lock:
                holding.set()
                release.wait(10)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.assertTrue(holding.wait(2))
        try:
            code, body, headers = self._call("POST", "/missions", {"objective": "revisar el README", "kind": "task"})
        finally:
            release.set()
            holder.join(5)
        self.assertEqual(code, 503)
        self.assertIn("runtime ocupado", body["error"])
        self.assertEqual(headers.get("Retry-After"), "2")

    def test_server_close_closes_tick_worker(self) -> None:
        self.server.shutdown()  # parar serve_forever antes de cerrar el socket
        self.server.server_close()
        with self.assertRaises(RuntimeError):
            self.server.nexo_tick_worker.request(0.1)


if __name__ == "__main__":
    unittest.main()
