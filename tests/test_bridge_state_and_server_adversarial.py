from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nexo.bridge.server import BridgeStdioServer
from nexo.bridge.service_ports import (
    FileBridgeStatePort,
    MemoryBridgeStatePort,
    payload_from_contract,
    payloads_from_contracts,
)


def test_memory_state_is_copy_isolated_and_non_json_values_fail_closed() -> None:
    original = {"nested": {"value": 1}}
    port = MemoryBridgeStatePort(original)
    loaded = port.load()
    nested = cast(dict[str, object], loaded["nested"])
    nested["value"] = 2
    assert port.load() == original

    port.save({"unsafe": object()})
    assert port.load() == {}


def _write_state(port: FileBridgeStatePort, payload: object) -> None:
    port.path.write_text(json.dumps(payload), encoding="utf-8")


def test_file_state_round_trip_is_private_and_missing_state_is_empty(tmp_path: Path) -> None:
    port = FileBridgeStatePort(tmp_path)
    assert port.load() == {}
    state = {
        "revision": 2,
        "parallelism": 2,
        "active_conversation_id": "conversation-a",
        "active": [{"conversation_id": "conversation-a", "operation_id": "turn:1"}],
        "queued": [{"conversation_id": "conversation-b", "operation_id": "turn:2", "position": 1}],
        "recovery": [
            {
                "conversation_id": "conversation-c",
                "operation_id": "turn:3",
                "status": "interrupted",
                "prior_status": "running",
            }
        ],
    }
    port.save(state)
    assert port.load() == state


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ([], "no es un objeto"),
        ({"schema": "bad", "version": 1, "state": {}}, "Schema/version"),
        ({"schema": FileBridgeStatePort.SCHEMA, "version": 2, "state": {}}, "Schema/version"),
        ({"schema": FileBridgeStatePort.SCHEMA, "version": 1, "state": []}, "Payload"),
    ],
)
def test_file_state_rejects_noncanonical_envelopes(tmp_path: Path, payload: object, message: str) -> None:
    port = FileBridgeStatePort(tmp_path)
    _write_state(port, payload)
    with pytest.raises(ValueError, match=message):
        port.load()


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ({"parallelism": 0}, "parallelism"),
        ({"revision": True}, "revision"),
        ({"revision": -1}, "revision"),
        ({"active_conversation_id": "../escape"}, "conversation_id"),
        ({"active": {}}, "Coleccion"),
        ({"active": [None]}, "Item"),
        ({"active": [{"conversation_id": "a", "operation_id": "../bad"}]}, "operation_id"),
        (
            {
                "active": [
                    {"conversation_id": "a", "operation_id": "turn:1"},
                    {"conversation_id": "a", "operation_id": "turn:1"},
                ]
            },
            "duplicada",
        ),
        (
            {
                "active": [{"conversation_id": "a", "operation_id": "turn:1"}],
                "queued": [{"conversation_id": "a", "operation_id": "turn:2", "position": 1}],
            },
            "simultaneas",
        ),
        (
            {"queued": [{"conversation_id": "a", "operation_id": "turn:1", "position": True}]},
            "Posicion",
        ),
        (
            {"queued": [{"conversation_id": "a", "operation_id": "turn:1", "position": 0}]},
            "Posicion",
        ),
        (
            {
                "recovery": [
                    {
                        "conversation_id": "a",
                        "operation_id": "turn:1",
                        "status": "running",
                        "prior_status": "running",
                    }
                ]
            },
            "recovery",
        ),
        (
            {
                "recovery": [
                    {
                        "conversation_id": "a",
                        "operation_id": "turn:1",
                        "status": "interrupted",
                        "prior_status": "completed",
                    }
                ]
            },
            "previo",
        ),
    ],
)
def test_file_state_rejects_corrupt_runtime_invariants(tmp_path: Path, state: dict, message: str) -> None:
    port = FileBridgeStatePort(tmp_path)
    _write_state(
        port,
        {"schema": FileBridgeStatePort.SCHEMA, "version": 1, "state": state},
    )
    with pytest.raises(ValueError, match=message):
        port.load()


def test_file_state_rejects_corrupt_bytes_and_unsafe_save(tmp_path: Path) -> None:
    port = FileBridgeStatePort(tmp_path)
    port.path.write_bytes(b"\xff")
    with pytest.raises(ValueError, match="ilegible"):
        port.load()
    port.path.write_text("{bad", encoding="utf-8")
    with pytest.raises(ValueError, match="ilegible"):
        port.load()
    with pytest.raises(ValueError, match="JSON seguro"):
        port.save({"nan": float("nan")})
    with pytest.raises(ValueError, match="JSON seguro"):
        port.save({"opaque": object()})


def test_contract_serialization_accepts_only_mappings() -> None:
    assert payload_from_contract({1: "value"}) == {"1": "value"}
    contract = SimpleNamespace(to_dict=lambda: {2: "second"})
    assert payload_from_contract(contract) == {"2": "second"}
    assert payloads_from_contracts(({"a": 1}, contract)) == [{"a": 1}, {"2": "second"}]
    with pytest.raises(TypeError, match="no serializable"):
        payload_from_contract(SimpleNamespace(to_dict=lambda: []))
    with pytest.raises(TypeError, match="no serializable"):
        payload_from_contract(object())


def test_stdio_server_requires_engine_and_fixed_engine_is_owner_scoped() -> None:
    with pytest.raises(ValueError, match="obligatorio"):
        BridgeStdioServer(stdin=io.StringIO(), stdout=io.StringIO())

    engine = SimpleNamespace(conversation_scope=SimpleNamespace(conversation_id="owner-a"))
    server = BridgeStdioServer(engine, stdin=io.StringIO(), stdout=io.StringIO())
    assert server._multiplexer._engine_factory("owner-a") is engine
    with pytest.raises(ValueError, match="no pertenece"):
        server._multiplexer._engine_factory("other")
    server._multiplexer.close()


def test_stdio_server_isolates_malformed_and_handler_failures_then_closes() -> None:
    stdin = io.StringIO(
        "\n"
        "{bad\n"
        '{"type":"conversation.activate","conversation_id":"../bad"}\n'
        '{"type":"conversation.activate","conversation_id":"conversation-a"}\n'
        '{"type":"shutdown"}\n'
    )
    stdout = io.StringIO()
    server = BridgeStdioServer(
        engine_factory=lambda _conversation_id: object(),
        stdin=stdin,
        stdout=stdout,
    )

    class Multiplexer:
        closed = False
        waited = False

        def handle(self, request):
            if request["type"] == "shutdown":
                return False
            raise RuntimeError("isolated")

        def close(self):
            self.closed = True

        def wait(self, *, timeout):
            assert timeout == 10
            self.waited = True

    multiplexer = Multiplexer()
    server._multiplexer = cast(Any, multiplexer)
    assert server.serve_forever() == 0
    events = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert len(events) == 3
    assert all(event["type"] == "error" for event in events)
    assert events[-1]["conversation_id"] == "conversation-a"
    assert multiplexer.closed and multiplexer.waited

    before = stdout.getvalue()
    server._emit({"type": "error", "message": "late"})
    assert stdout.getvalue() == before
