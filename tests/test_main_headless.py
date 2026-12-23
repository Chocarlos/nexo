"""NX-02: el modo daemon/HTTP debe poder correr headless (sin REPL ni TTY)."""

import importlib
import io
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load_main():
    # F2.11: la CLI vive en nexo/cli.py; main.py es solo el lanzador que la alias-a.
    return importlib.import_module("nexo.cli")


class HeadlessDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = _load_main()

    def test_interactive_repl_without_daemon_never_headless(self) -> None:
        self.assertFalse(self.main._should_run_headless(False, None))

    def test_daemon_without_tty_is_headless(self) -> None:
        with patch.object(self.main.sys, "stdin", SimpleNamespace(isatty=lambda: False)):
            self.assertTrue(self.main._should_run_headless(True, None))

    def test_http_without_tty_is_headless(self) -> None:
        with patch.object(self.main.sys, "stdin", SimpleNamespace(isatty=lambda: False)):
            self.assertTrue(self.main._should_run_headless(False, 7654))

    def test_daemon_with_tty_is_headless(self) -> None:
        # Bloque C (NEXO-7d6.12): ya no hay REPL; daemon/HTTP se alojan sin entrada aunque haya TTY.
        with patch.object(self.main.sys, "stdin", SimpleNamespace(isatty=lambda: True)):
            self.assertTrue(self.main._should_run_headless(True, None))

    def test_broken_stdin_defaults_to_headless(self) -> None:
        def _boom() -> bool:
            raise ValueError("stdin cerrado")

        with patch.object(self.main.sys, "stdin", SimpleNamespace(isatty=_boom)):
            self.assertTrue(self.main._should_run_headless(True, 7654))


class HeadlessWaitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = _load_main()

    def test_wait_returns_when_stop_event_set(self) -> None:
        stop_event = threading.Event()
        timer = threading.Timer(0.2, stop_event.set)
        timer.start()
        self.addCleanup(timer.cancel)
        with redirect_stdout(io.StringIO()) as out:
            self.main._run_headless_wait(stop_event, "Nexo")
        self.assertTrue(stop_event.is_set())
        self.assertIn("headless", out.getvalue().lower())

    def test_wait_with_preset_event_returns_immediately(self) -> None:
        stop_event = threading.Event()
        stop_event.set()
        with redirect_stdout(io.StringIO()):
            self.main._run_headless_wait(stop_event, "Nexo")


if __name__ == "__main__":
    unittest.main()


class StopHttpServerTests(unittest.TestCase):
    """ProjectMem #0021: el apagado cierra socket y tick worker, no solo shutdown()."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.main = _load_main()

    def test_stop_calls_shutdown_then_server_close(self) -> None:
        calls: list[str] = []
        server = SimpleNamespace(shutdown=lambda: calls.append("shutdown"), server_close=lambda: calls.append("close"))
        self.main._stop_http_server(server)
        self.assertEqual(calls, ["shutdown", "close"])

    def test_server_close_runs_even_if_shutdown_fails(self) -> None:
        calls: list[str] = []

        def boom() -> None:
            raise RuntimeError("shutdown fallo")

        server = SimpleNamespace(shutdown=boom, server_close=lambda: calls.append("close"))
        with self.assertRaises(RuntimeError):
            self.main._stop_http_server(server)
        self.assertEqual(calls, ["close"])

    def test_real_server_releases_socket_and_tick_worker(self) -> None:
        import tempfile

        from nexo.agent_runtime import AgentRuntime
        from nexo.http_server import start_server
        from nexo.runtime.storage import JobStore

        with tempfile.TemporaryDirectory() as tmp:
            runtime = AgentRuntime(job_store=JobStore(Path(tmp) / "jobs"))
            server = start_server(runtime, host="127.0.0.1", port=0, auth_token="tok-stop")
            self.main._stop_http_server(server)
        self.assertEqual(server.socket.fileno(), -1)
