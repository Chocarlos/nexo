from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from nexo.http_routes_runtime import dispatch_runtime_get
from nexo.runtime.storage import JobStore


class _FakeHandler:
    """Captures whatever the dispatcher writes via ``_json``."""

    def __init__(self, runtime) -> None:
        self.runtime = runtime
        self.status = None
        self.payload = None

    def _json(self, status, payload) -> None:
        self.status = status
        self.payload = payload


class _FakeRuntime:
    def __init__(self, job_store) -> None:
        self.job_store = job_store


def _get_events(handler, since_id) -> dict:
    parsed = urlsplit(f"/events?since_id={since_id}")
    handled = dispatch_runtime_get(handler, parsed)
    assert handled is True
    assert handler.status == 200
    return handler.payload


class EventsCursorRegressionTests(unittest.TestCase):
    """Regression for the /events sliding-window data-loss flaw.

    Before the fix, `since_id` was treated as an index into a re-truncated
    100-element window, so once total events exceeded 100 the cursor froze at
    100 and a contract-compliant poller (echo `next_since_id`) never saw new
    events again.
    """

    def setUp(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.dir = root / ".test_tmp" / f"events-{uuid4().hex}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.dir)
        self.runtime = _FakeRuntime(self.store)

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.dir.parent / self.dir.name, ignore_errors=True)

    def _emit(self, n: int, prefix: str = "e") -> None:
        for i in range(n):
            self.store.events_store.append({"event_type": f"{prefix}{i}", "seq": i})

    def test_poller_keeps_receiving_events_past_window_ceiling(self) -> None:
        # Drive total events well past the legacy 100-event window.
        self._emit(150, prefix="a")
        handler = _FakeHandler(self.runtime)

        # Initial drain following the documented contract: echo next_since_id.
        cursor = 0
        seen = 0
        for _ in range(10):  # bounded loop; should converge quickly
            payload = _get_events(handler, cursor)
            batch = payload["events"]
            seen += len(batch)
            cursor = payload["next_since_id"]
            if not batch:
                break
        self.assertEqual(seen, 150, "poller must drain the entire backlog")
        self.assertEqual(cursor, 150)

        # New events arrive AFTER the client already passed the 100 ceiling.
        self._emit(5, prefix="b")
        payload = _get_events(handler, cursor)
        # The bug: this used to be empty forever once total > 100.
        self.assertEqual(len(payload["events"]), 5)
        self.assertEqual([e["event_type"] for e in payload["events"]], [f"b{i}" for i in range(5)])
        self.assertEqual(payload["next_since_id"], 155)

    def test_cursor_advances_monotonically_no_dupes_no_gaps(self) -> None:
        self._emit(250, prefix="m")
        handler = _FakeHandler(self.runtime)

        collected: list[str] = []
        cursor = 0
        for _ in range(20):
            payload = _get_events(handler, cursor)
            # Cursor never regresses.
            self.assertGreaterEqual(payload["next_since_id"], cursor)
            if not payload["events"]:
                # Tail reached: cursor stays put until new events arrive.
                self.assertEqual(payload["next_since_id"], cursor)
                break
            # While events are delivered the cursor strictly advances.
            self.assertGreater(payload["next_since_id"], cursor)
            collected.extend(e["event_type"] for e in payload["events"])
            cursor = payload["next_since_id"]

        # Every event observed exactly once, in order, no gaps, no duplicates.
        self.assertEqual(collected, [f"m{i}" for i in range(250)])
        self.assertEqual(len(collected), len(set(collected)))

    def test_page_size_is_bounded(self) -> None:
        self._emit(500, prefix="p")
        handler = _FakeHandler(self.runtime)
        payload = _get_events(handler, 0)
        # A single request must not dump the entire log; paging stays bounded.
        self.assertLessEqual(len(payload["events"]), 100)
        self.assertGreater(len(payload["events"]), 0)

    def test_since_id_out_of_range_is_clamped(self) -> None:
        self._emit(10, prefix="c")
        handler = _FakeHandler(self.runtime)
        # since_id beyond the end yields an empty page and a cursor at the end,
        # never an IndexError or a negative slice surprise.
        payload = _get_events(handler, 9999)
        self.assertEqual(payload["events"], [])
        self.assertEqual(payload["next_since_id"], 10)
        # negative since_id is treated as start-of-history.
        payload = _get_events(handler, -5)
        self.assertEqual(len(payload["events"]), 10)


class EventsGracefulDegradationTests(unittest.TestCase):
    """The endpoint must never crash even if the store is missing/odd."""

    def test_runtime_without_event_store_returns_empty(self) -> None:
        class _Bare:
            pass

        class _RT:
            job_store = _Bare()

        handler = _FakeHandler(_RT())
        payload = _get_events(handler, 0)
        self.assertEqual(payload["events"], [])
        self.assertEqual(payload["next_since_id"], 0)

    def test_event_store_failure_is_logged_and_endpoint_degrades(self) -> None:
        class _BrokenEvents:
            def iter_rows(self):
                raise OSError("event store unavailable")

        class _Store:
            events_store = _BrokenEvents()

        class _RT:
            job_store = _Store()

        handler = _FakeHandler(_RT())
        with patch("nexo.http_routes_runtime._EVENTS_FAILURES_WARNED", set()):
            with self.assertLogs("nexo.http_routes_runtime", level="DEBUG") as captured:
                payload = _get_events(handler, 0)
                _get_events(handler, 0)  # sondeo repetido: no repite el WARNING

        self.assertEqual(payload["events"], [])
        records = [record for record in captured.records if "pagina de eventos" in record.getMessage()]
        warnings = [record for record in records if record.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1)
        # El WARNING lleva solo el tipo; el texto y la traza quedan en DEBUG.
        self.assertIn("OSError", warnings[0].getMessage())
        self.assertNotIn("event store unavailable", warnings[0].getMessage())
        self.assertIsNone(warnings[0].exc_info)
        self.assertTrue(all(record.levelname == "DEBUG" for record in records if record is not warnings[0]))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
