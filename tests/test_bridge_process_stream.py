import time
from unittest.mock import patch

import pytest

from nexo.bridge import process_stream
from nexo.commands import proc_commands
from tests.test_bridge_mission_extras import client  # noqa: F401 - shared real-engine fixture


def wait_output(client):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        events = [e for e in client.events if e["type"] == "proc.output"]
        if events:
            return events
        time.sleep(0.01)
    pytest.fail(f"No process output: {client.events}")


def test_real_proc_output_and_unsubscribe_are_conversation_bound(client):
    status = client.call("proc.subscribe", stream_id="stream-a")[-1]
    assert status["type"] == "proc.stream.status" and status["active"]
    engine = client.engines["a"]
    manager = proc_commands.background_process_manager(engine.shell_runner, engine.project_context.profile.data_dir)
    proc = manager.start("python --version")
    proc.reader.join(5)
    event = wait_output(client)[-1]
    assert event["conversation_id"] == "a" and event["stream_id"] == "stream-a"
    assert event["proc_id"] == proc.proc_id and "Python" in "".join(event["lines"])
    assert event["state"] == "exited" and event["exit_code"] == 0
    assert client.call("proc.unsubscribe", stream_id="stream-a")[-1]["active"] is False
    assert not manager.output._listeners and manager.output._worker is None
    client.events.clear()
    manager.output.append(proc.proc_id, "AFTER_UNSUBSCRIBE")
    time.sleep(0.2)
    assert not client.events


def test_redacts_paths_and_secrets_and_close_cleans_subscription(client):
    client.call("proc.subscribe", stream_id="stream-a")
    stream = client.mux._sessions["a"]._process_stream
    secret = "sk-" + "aB12" * 12
    stream._receive(
        {
            "proc_id": "proc_1",
            "sequence": 1,
            "lines": [f"api_key={secret}\nC:/Users/Private/file.txt"],
            "dropped": 1,
            "state": "cancelled",
            "exit_code": -9,
        }
    )
    event = wait_output(client)[-1]
    assert secret not in repr(event) and "Private" not in repr(event)
    assert event["state"] == "cancelled" and event["dropped"] == 1
    manager = proc_commands._MANAGERS[id(stream.runner)]
    client.mux.close()
    assert not manager.output._listeners and manager.output._worker is None
    before = len(client.events)
    stream._receive({})
    assert len(client.events) == before


def test_deferred_requests_cannot_resurrect_or_replace_newer_stream(client):
    client.call("proc.list")
    session = client.mux._sessions["a"]
    queued = []
    with patch.object(
        client.mux, "_defer_conversation_action", side_effect=lambda _conversation, fn: queued.append(fn)
    ):
        client.mux.handle({"type": "proc.subscribe", "conversation_id": "a", "id": "old", "stream_id": "old"})
        client.mux.handle({"type": "proc.subscribe", "conversation_id": "a", "id": "new", "stream_id": "new"})
        client.mux.handle({"type": "proc.unsubscribe", "conversation_id": "a", "id": "off", "stream_id": "old"})
    for run in reversed(queued):
        run()
    assert session._process_stream.stream_id == "new"
    first = process_stream.reserve(session, "next", subscribe=True)
    last = process_stream.reserve(session, "next", subscribe=False)
    assert not process_stream.configure(session, "next", subscribe=False, sequence=last)
    assert not process_stream.configure(session, "next", subscribe=True, sequence=first)
    assert session._process_stream is None


@pytest.mark.parametrize(
    "args",
    [{"stream_id": "../"}, {"stream_id": "á"}, {"stream_id": "x" * 65}, {"stream_id": "ok", "approved": True}, {}],
)
def test_invalid_stream_requests_fail_closed(client, args):
    assert client.call("proc.subscribe", **args)[-1]["type"] == "error"


def test_scope_change_stops_old_runner_emission(client):
    client.call("proc.subscribe", stream_id="a")
    session = client.mux._sessions["a"]
    old = session._process_stream
    runner = session.engine.shell_runner
    with patch.object(session.engine.runtime_services, "shell_runner", object()):
        before = len(client.events)
        old._receive({})
        assert len(client.events) == before
        assert not proc_commands._MANAGERS[id(runner)].output._listeners
