from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.event_bus import AgentEvent, EventBus


class EventBusTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"event-bus-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_event_bus_emits_to_specific_and_wildcard_subscribers(self) -> None:
        bus = EventBus()
        seen: list[str] = []
        bus.subscribe("approval_received", lambda event: seen.append(f"specific:{event.event_type}"))
        bus.subscribe("*", lambda event: seen.append(f"wildcard:{event.event_type}"))

        bus.emit(AgentEvent(event_type="approval_received", source="test"))

        self.assertEqual(seen, ["specific:approval_received", "wildcard:approval_received"])

    def test_unsubscribe_removes_handler(self) -> None:
        bus = EventBus()
        seen: list[str] = []
        handler = lambda event: seen.append(event.event_type)  # noqa: E731
        bus.subscribe("*", handler)
        bus.emit(AgentEvent(event_type="first", source="test"))
        self.assertTrue(bus.unsubscribe("*", handler))
        bus.emit(AgentEvent(event_type="second", source="test"))
        self.assertEqual(seen, ["first"])

    def test_unsubscribe_unknown_handler_returns_false(self) -> None:
        bus = EventBus()
        self.assertFalse(bus.unsubscribe("*", lambda event: None))
        bus.subscribe("x", lambda event: None)
        self.assertFalse(bus.unsubscribe("x", lambda event: None))

    def test_handler_can_unsubscribe_itself_during_emit(self) -> None:
        bus = EventBus()
        seen: list[str] = []

        def handler(event) -> None:
            seen.append(event.event_type)
            bus.unsubscribe("*", handler)

        bus.subscribe("*", handler)
        bus.emit(AgentEvent(event_type="first", source="test"))
        bus.emit(AgentEvent(event_type="second", source="test"))
        self.assertEqual(seen, ["first"])

    def test_subscriber_exception_does_not_block_other_handlers(self) -> None:
        bus = EventBus()
        seen: list[str] = []

        def broken_handler(event) -> None:
            raise RuntimeError(f"boom:{event.event_type}")

        bus.subscribe("*", broken_handler)
        bus.subscribe("*", lambda event: seen.append(event.event_type))

        with self.assertLogs("nexo.event_bus", level="ERROR"):
            event = bus.emit(AgentEvent(event_type="runtime_tick", source="test"))

        self.assertEqual(seen, ["runtime_tick"])
        self.assertEqual(event.event_type, "runtime_tick")

    def test_store_exception_does_not_block_handlers(self) -> None:
        class _BrokenStore:
            def append(self, payload) -> None:
                raise OSError("disk full")

        bus = EventBus(store=_BrokenStore())
        seen: list[str] = []
        bus.subscribe("*", lambda event: seen.append(event.event_type))

        with self.assertLogs("nexo.event_bus", level="ERROR"):
            event = bus.emit(AgentEvent(event_type="job_saved", source="test"))

        self.assertEqual(seen, ["job_saved"])
        self.assertEqual(event.event_type, "job_saved")

    def test_event_bus_persists_and_replays_events(self) -> None:
        bus = EventBus.for_data_dir(self.root)
        bus.emit(AgentEvent(event_type="repair_failed", source="repair_loop", job_id="job_1"))
        bus.emit(AgentEvent(event_type="repair_completed", source="repair_loop", job_id="job_2"))

        reloaded = EventBus.for_data_dir(self.root)

        self.assertEqual([event.event_type for event in reloaded.replay()], ["repair_failed", "repair_completed"])
        self.assertEqual([event.job_id for event in reloaded.replay("repair_completed")], ["job_2"])

    def test_persisted_telemetry_is_redacted_but_live_subscriber_receives_local_detail(self) -> None:
        bus = EventBus.for_data_dir(self.root)
        seen: list[str] = []
        bus.subscribe("*", lambda event: seen.append(str(event.payload["detail"])))

        bus.emit(
            AgentEvent(
                event_type="diagnostic",
                source="test",
                payload={"detail": "token=supersecret", "nested": ["password=hunter2"]},
            )
        )

        replayed = EventBus.for_data_dir(self.root).replay()[0]
        self.assertEqual(seen, ["token=supersecret"])
        self.assertNotIn("supersecret", str(replayed.payload))
        self.assertNotIn("hunter2", str(replayed.payload))


if __name__ == "__main__":
    unittest.main()
