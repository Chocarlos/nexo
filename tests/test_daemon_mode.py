from __future__ import annotations

import threading
import time
import unittest

from nexo.cli import _parse_daemon_args, _start_daemon_thread


class ParseDaemonArgsTests(unittest.TestCase):
    def test_no_flags_returns_defaults(self) -> None:
        daemon, interval, port = _parse_daemon_args([])
        self.assertFalse(daemon)
        self.assertEqual(interval, 30)
        self.assertIsNone(port)

    def test_daemon_flag_sets_daemon_true(self) -> None:
        daemon, interval, port = _parse_daemon_args(["--daemon"])
        self.assertTrue(daemon)
        self.assertEqual(interval, 30)
        self.assertIsNone(port)

    def test_tick_interval_is_parsed(self) -> None:
        daemon, interval, port = _parse_daemon_args(["--daemon", "--tick-interval", "60"])
        self.assertTrue(daemon)
        self.assertEqual(interval, 60)

    def test_http_port_is_parsed(self) -> None:
        daemon, interval, port = _parse_daemon_args(["--daemon", "--http-port", "8080"])
        self.assertTrue(daemon)
        self.assertEqual(port, 8080)

    def test_all_flags_together(self) -> None:
        daemon, interval, port = _parse_daemon_args(["--daemon", "--tick-interval", "10", "--http-port", "9000"])
        self.assertTrue(daemon)
        self.assertEqual(interval, 10)
        self.assertEqual(port, 9000)

    def test_equals_form_flags_are_parsed(self) -> None:
        daemon, interval, port = _parse_daemon_args(["--daemon", "--tick-interval=10", "--http-port=8765"])
        self.assertTrue(daemon)
        self.assertEqual(interval, 10)
        self.assertEqual(port, 8765)

    def test_value_options_reject_missing_value_or_next_flag(self) -> None:
        cases = [
            (["--daemon", "--tick-interval"], "--tick-interval requiere un valor"),
            (["--daemon", "--tick-interval", "--http-port"], "--tick-interval requiere un valor"),
            (["--daemon", "--http-port"], "--http-port requiere un valor"),
            (["--daemon", "--http-port", "--daemon"], "--http-port requiere un valor"),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                with self.assertRaisesRegex(ValueError, message):
                    _parse_daemon_args(args)

    def test_invalid_interval_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "--tick-interval debe ser un entero"):
            _parse_daemon_args(["--daemon", "--tick-interval", "abc"])

    def test_invalid_port_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "--http-port debe ser un entero"):
            _parse_daemon_args(["--daemon", "--http-port", "notanumber"])

    def test_http_port_zero_is_allowed_for_ephemeral_binding(self) -> None:
        daemon, interval, port = _parse_daemon_args(["--daemon", "--http-port", "0"])
        self.assertTrue(daemon)
        self.assertEqual(interval, 30)
        self.assertEqual(port, 0)

    def test_http_port_out_of_range_is_rejected(self) -> None:
        cases = [
            ["--daemon", "--http-port", "-1"],
            ["--daemon", "--http-port", "65536"],
            ["--daemon", "--http-port=99999"],
        ]
        for args in cases:
            with self.subTest(args=args):
                with self.assertRaisesRegex(ValueError, "--http-port debe estar entre 0 y 65535"):
                    _parse_daemon_args(args)

    def test_tick_interval_must_be_positive(self) -> None:
        for args in (
            ["--daemon", "--tick-interval", "0"],
            ["--daemon", "--tick-interval", "-1"],
            ["--daemon", "--tick-interval=-1"],
        ):
            with self.subTest(args=args):
                with self.assertRaisesRegex(ValueError, "mayor que 0"):
                    _parse_daemon_args(args)

    def test_tick_interval_requires_daemon(self) -> None:
        with self.assertRaisesRegex(ValueError, "requiere --daemon"):
            _parse_daemon_args(["--tick-interval", "5"])

    def test_unknown_daemon_option_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Opcion no reconocida"):
            _parse_daemon_args(["--daemon", "--tick-rate", "5"])


class DaemonThreadTests(unittest.TestCase):
    def test_daemon_thread_prefers_background_tick_when_available(self) -> None:
        background_count = 0
        runtime_count = 0

        class FakeRuntime:
            def tick(self):
                nonlocal runtime_count
                runtime_count += 1

        class FakeEngine:
            agent_runtime = FakeRuntime()

            def background_tick(self):
                nonlocal background_count
                background_count += 1

        stop_event = threading.Event()
        thread = _start_daemon_thread(FakeEngine(), interval=1, stop_event=stop_event)

        time.sleep(0.15)
        stop_event.set()
        thread.join(timeout=2)

        self.assertGreaterEqual(background_count, 1)
        self.assertEqual(runtime_count, 0)

    def test_daemon_thread_calls_tick(self) -> None:
        tick_count = 0

        class FakeRuntime:
            def tick(self):
                nonlocal tick_count
                tick_count += 1

        class FakeEngine:
            agent_runtime = FakeRuntime()

        stop_event = threading.Event()
        thread = _start_daemon_thread(FakeEngine(), interval=1, stop_event=stop_event)

        time.sleep(0.15)
        stop_event.set()
        thread.join(timeout=2)

        self.assertGreaterEqual(tick_count, 1)
        self.assertFalse(thread.is_alive())

    def test_daemon_thread_is_daemon(self) -> None:
        class FakeRuntime:
            def tick(self):
                pass

        class FakeEngine:
            agent_runtime = FakeRuntime()

        stop_event = threading.Event()
        stop_event.set()
        thread = _start_daemon_thread(FakeEngine(), interval=60, stop_event=stop_event)
        self.assertTrue(thread.daemon)


if __name__ == "__main__":
    unittest.main()
