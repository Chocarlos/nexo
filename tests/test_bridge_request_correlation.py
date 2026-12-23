from __future__ import annotations

import threading
from types import SimpleNamespace

from nexo.bridge.session import BridgeSession
from nexo.tools import ToolResult
from tests.test_bridge_session import Collector, FakeEngine


def test_tool_ack_binds_request_to_authoritative_operation_before_running():
    collector = Collector()
    engine = FakeEngine()
    engine.tool_registry = SimpleNamespace(
        execute=lambda name, **_args: ToolResult(name=name, status="ok", output="hello")
    )
    session = BridgeSession(engine, collector, conversation_id="correlation")
    try:
        session.handle(
            {"type": "tool.run", "id": "request-own", "conversation_id": "correlation", "name": "read_file", "args": {}}
        )
        session.wait()
        ack = next(event for event in collector.events if event["type"] == "ack")
        running = next(
            event for event in collector.events if event["type"] == "runtime.status" and event["status"] == "running"
        )
        assert ack["id"] == "request-own"
        assert ack["conversation_id"] == "correlation"
        assert ack["operation_id"] == running["operation_id"]
        assert collector.events.index(ack) < collector.events.index(running)
        result = next(event for event in collector.events if event["type"] == "tool.result")
        assert result["id"] == ack["id"]
        assert result["conversation_id"] == ack["conversation_id"]
        assert result["result"]["status"] == "ok"
    finally:
        session.close()


def test_busy_echoes_rejected_request_without_claiming_other_operation():
    gate = threading.Event()
    engine = FakeEngine(gate=gate)
    collector = Collector()
    session = BridgeSession(engine, collector, conversation_id="correlation")
    try:
        session.handle({"type": "chat", "id": "chat-own", "conversation_id": "correlation", "text": "wait"})
        session.handle(
            {
                "type": "tool.run",
                "id": "request-rejected",
                "conversation_id": "correlation",
                "name": "read_file",
                "args": {"path": "x"},
            }
        )
        assert any(
            event["type"] == "busy" and event["id"] == "request-rejected" and event["conversation_id"] == "correlation"
            for event in collector.events
        )
        assert not any(event["type"] == "ack" and event.get("id") == "request-rejected" for event in collector.events)
    finally:
        gate.set()
        session.wait()
        session.close()
