"""Los propietarios del runtime cierran MCP de forma determinista, sin esperar GC."""

import threading
import time
from unittest.mock import patch

import pytest

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.terminal.app import TerminalFaceApp
from tests.test_bridge_library_actions import client  # noqa: F401
from tests.test_mcp_client_approval_controls import _decide, _open, _pending, _second_owner, outgoing  # noqa: F401


@pytest.mark.parametrize("owner", ["engine", "multiplexer", "retire", "project", "terminal"])
def test_owner_shutdown_revokes_pending_and_closes_real_stdio_with_retained_refs(outgoing, tmp_path, owner):
    client, registry, _, _ = outgoing
    native, _ = _pending(client, registry)
    engine = client.engines["a"]
    process = registry._managers["fixture"].clients["fixture"]._process
    if owner == "engine":
        engine.close()
        engine.close()
    elif owner == "multiplexer":
        client.mux.close()
    elif owner == "retire":
        client.mux._retire_session("a")
    elif owner == "terminal":
        TerminalFaceApp(engine).on_unmount()
    else:
        root = tmp_path / "replacement"
        root.mkdir()
        replacement = ChatbotEngine._create_for_project(Settings(workspace_path=root), root, resume_jobs=False)
        engine._adopt_project_engine(replacement)
    assert process.poll() is not None
    assert not registry.has_pending(native)
    assert registry.broker.pending() == []


def test_reconnect_cannot_transfer_a_consumed_host_decision_to_another_process(outgoing):
    client, registry, _, _ = outgoing
    _, item = _pending(client, registry)
    grant = _open(client, item)
    previous = registry._managers["fixture"].clients["fixture"]._process
    original_execute = registry.execute_approved
    calls = []

    def interleave(*args, **kwargs):
        registry.disconnect("fixture")
        registry.connect("fixture")
        remote = registry._managers["fixture"].clients["fixture"]
        with patch.object(remote, "call_tool", wraps=remote.call_tool) as call:
            result = original_execute(*args, **kwargs)
            calls.append(call.call_count)
        return result

    with patch.object(registry, "execute_approved", side_effect=interleave):
        assert _decide(client, item, grant)["type"] == "error"
    assert previous.poll() is not None
    assert calls == [0]
    assert registry.broker.pending() == []


def test_slow_authorized_call_does_not_block_review_for_another_owner(outgoing):
    client, registry, config, _ = outgoing
    _, item = _pending(client, registry)
    grant = _open(client, item)
    _second_owner(client, config)
    client.call("approval.list", conversation_id="b")
    other = client.engines["b"].tool_registry
    other.connect("fixture")
    other.call_from_host("mcp_fixture_echo_message", {"text": "other-owner"})
    other_item = next(row for row in client.call("approval.list")[-1]["items"] if row["session_id"] == "b")
    remote = registry._managers["fixture"].clients["fixture"]
    entered, release = threading.Event(), threading.Event()
    original_call = remote.call_tool

    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(4)
        return original_call(*args, **kwargs)

    with patch.object(remote, "call_tool", side_effect=slow):
        try:
            client.mux.handle(
                {
                    "type": "approval.action",
                    "id": "slow-approve",
                    "conversation_id": "a",
                    "operation": "approve",
                    "approval_id": item["id"],
                    "grant_id": grant["approval_id"],
                    "confirmation_token": grant["confirmation_token"],
                }
            )
            assert entered.wait(2)
            started = time.monotonic()
            reply = client.call("approval.action", conversation_id="b", operation="open", approval_id=other_item["id"])[
                -1
            ]
            assert time.monotonic() - started < 1.5
            assert reply["type"] == "approval.action.result" and reply["result"]["status"] == "approval_required"
        finally:
            release.set()
            deadline = time.monotonic() + 3
            while client.mux._sessions["a"].is_busy() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert not client.mux._sessions["a"].is_busy()
