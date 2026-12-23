from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.event_bus import AgentEvent, EventBus


class TestEventBusReplayNoStore(unittest.TestCase):
    def test_replay_no_store_returns_empty(self) -> None:
        bus = EventBus(store=None)
        result = bus.replay()
        self.assertEqual(result, ())

    def test_replay_no_store_with_event_type_returns_empty(self) -> None:
        bus = EventBus(store=None)
        result = bus.replay(event_type="task_started")
        self.assertEqual(result, ())


class TestEventBusReplayWithStore(unittest.TestCase):
    def test_replay_all_events(self) -> None:
        from nexo.storage import JsonlStore

        with tempfile.TemporaryDirectory() as tmp:
            store = JsonlStore(Path(tmp) / "events.jsonl")
            bus = EventBus(store=store)
            event1 = AgentEvent(event_type="task_started", source="test")
            event2 = AgentEvent(event_type="task_done", source="test")
            bus.emit(event1)
            bus.emit(event2)
            replayed = bus.replay()
            self.assertEqual(len(replayed), 2)

    def test_replay_filtered_by_type(self) -> None:
        from nexo.storage import JsonlStore

        with tempfile.TemporaryDirectory() as tmp:
            store = JsonlStore(Path(tmp) / "events.jsonl")
            bus = EventBus(store=store)
            bus.emit(AgentEvent(event_type="task_started", source="test"))
            bus.emit(AgentEvent(event_type="task_done", source="test"))
            replayed = bus.replay(event_type="task_started")
            self.assertEqual(len(replayed), 1)
            self.assertEqual(replayed[0].event_type, "task_started")

    def test_replay_none_type_returns_all(self) -> None:
        from nexo.storage import JsonlStore

        with tempfile.TemporaryDirectory() as tmp:
            store = JsonlStore(Path(tmp) / "events.jsonl")
            bus = EventBus(store=store)
            bus.emit(AgentEvent(event_type="a", source="test"))
            bus.emit(AgentEvent(event_type="b", source="test"))
            replayed = bus.replay(event_type=None)
            self.assertEqual(len(replayed), 2)


class TestEventBusSubscribe(unittest.TestCase):
    def test_subscriber_called_on_emit(self) -> None:
        bus = EventBus()
        received: list[AgentEvent] = []
        bus.subscribe("task_started", received.append)
        event = AgentEvent(event_type="task_started", source="test")
        bus.emit(event)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].event_type, "task_started")

    def test_wildcard_subscriber_called(self) -> None:
        bus = EventBus()
        received: list[AgentEvent] = []
        bus.subscribe("*", received.append)
        bus.emit(AgentEvent(event_type="anything", source="test"))
        self.assertEqual(len(received), 1)

    def test_subscriber_not_called_for_other_event_type(self) -> None:
        bus = EventBus()
        received: list[AgentEvent] = []
        bus.subscribe("task_started", received.append)
        bus.emit(AgentEvent(event_type="task_done", source="test"))
        self.assertEqual(len(received), 0)


class TestAgentEventFromDict(unittest.TestCase):
    def test_from_dict_with_all_fields(self) -> None:
        payload = {
            "event_id": "evt_abc",
            "event_type": "test_event",
            "source": "test_source",
            "job_id": "job_001",
            "payload": {"key": "val"},
            "created_at": "2026-01-01T00:00:00Z",
            "severity": "warning",
        }
        event = AgentEvent.from_dict(payload)
        self.assertEqual(event.event_type, "test_event")
        self.assertEqual(event.source, "test_source")
        self.assertEqual(event.severity, "warning")

    def test_from_dict_empty_event_id_generates_new(self) -> None:
        payload = {"event_id": "", "event_type": "x", "source": "y"}
        event = AgentEvent.from_dict(payload)
        self.assertTrue(event.event_id.startswith("evt_"))

    def test_from_dict_non_dict_payload_becomes_empty(self) -> None:
        payload = {"event_type": "x", "source": "y", "payload": "not_a_dict"}
        event = AgentEvent.from_dict(payload)
        self.assertEqual(event.payload, {})


class TestEventBusForDataDir(unittest.TestCase):
    def test_creates_with_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus.for_data_dir(Path(tmp))
            self.assertIsNotNone(bus.store)


if __name__ == "__main__":
    unittest.main()
