"""Cliente MCP real desde Library/Inbox: permisos, propietario y un solo uso."""

from __future__ import annotations

import json
import platform
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nexo.core import ChatbotEngine
from nexo.hooks import HookRegistry
from nexo.mcp_client import McpClientError
from nexo.mcp_runtime import McpRuntimeRegistry
from tests.test_bridge_library_actions import client  # noqa: F401 - fixture de produccion


@pytest.fixture
def outgoing(client, tmp_path, monkeypatch):
    root = tmp_path / "a"
    root.mkdir(exist_ok=True)
    config = root / ".mcp.json"
    payload = {
        "mcpServers": {
            "fixture": {
                "command": sys.executable,
                "args": ["-u", str(Path(__file__).parent / "fixtures" / "mcp_stdio_server.py")],
                "disabled": False,
            }
        }
    }
    config.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("NEXO_MCP_CONFIG", str(config))
    client.call("approval.list")
    registry = client.engines["a"].tool_registry
    assert isinstance(registry, McpRuntimeRegistry)
    return client, registry, config, payload


def _pending(client, registry):
    registry.connect("fixture")
    result = registry.call_from_host("mcp_fixture_echo_message", {"text": "ola8-visible"})
    assert result.requires_approval
    native = str(result.artifacts["approval_id"])
    rows = client.call("approval.list")[-1]["items"]
    item = next(row for row in rows if row["source"] == "mcp" and row["session_id"] == "a")
    assert native not in item["id"]
    return native, item


def _second_owner(client, config):
    # Dos conversaciones del mismo proyecto tambien en Free: no convertir el
    # gate comercial de otro repositorio en una falsa prueba de ownership.
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="b",
        data_root=config.parent.parent / "data",
        primary_working_directory=config.parent,
        open_as_project=True,
        resume_jobs=False,
    )
    original = client.mux._engine_factory
    client.engines["b"] = engine
    client.mux._engine_factory = lambda cid: engine if cid == "b" else original(cid)
    client.mux._known_conversations.add("b")
    client.mux._session_for("b")
    return engine.tool_registry


def _open(client, item):
    response = client.call("approval.action", operation="open", approval_id=item["id"])[-1]
    assert response["type"] == "approval.action.result", response
    result = response["result"]
    assert result["status"] == "approval_required"
    assert "ola8-visible" not in json.dumps(result)
    return result


def _decide(client, item, grant, operation="approve", **changes):
    args = {
        "operation": operation,
        "approval_id": item["id"],
        "grant_id": grant["approval_id"],
        "confirmation_token": grant["confirmation_token"],
    }
    return client.call("approval.action", **(args | changes))[-1]


@pytest.mark.parametrize("operation", ["approve", "reject"])
def test_real_stdio_call_requires_inbox_decision_and_executes_at_most_once(outgoing, operation):
    client, registry, _, _ = outgoing
    native, item = _pending(client, registry)
    grant = _open(client, item)
    remote = registry._managers["fixture"].clients["fixture"]
    with patch.object(remote, "call_tool", wraps=remote.call_tool) as call:
        assert _decide(client, item, grant, confirmation_token="wrong")["type"] == "error"
        assert call.call_count == 0 and registry.has_pending(native)
        reply = _decide(client, item, grant, operation)
        assert reply["type"] == "approval.action.result", reply
        assert reply["result"]["status"] == ("approved" if operation == "approve" else "rejected")
        assert call.call_count == (1 if operation == "approve" else 0)
        if operation == "approve":
            assert "echo:ola8-visible" in reply["result"]["details"]["output"]
            assert "sk-testsecret" not in json.dumps(reply)
        assert _decide(client, item, grant, operation)["type"] == "error"
        assert call.call_count == (1 if operation == "approve" else 0)
    assert not registry.has_pending(native)
    assert registry.broker.pending() == []
    assert client.call("approval.list")[-1]["items"] == []


def test_grant_cannot_cross_conversation_or_survive_disconnect(outgoing):
    client, registry, config, _ = outgoing
    _, item = _pending(client, registry)
    grant = _open(client, item)
    _second_owner(client, config)
    remote = registry._managers["fixture"].clients["fixture"]
    process = remote._process
    with patch.object(remote, "call_tool", wraps=remote.call_tool) as call:
        assert _decide(client, item, grant, conversation_id="b")["type"] == "error"
        registry.disconnect("fixture")
        assert _decide(client, item, grant)["type"] == "error"
        assert call.call_count == 0
    assert process.poll() is not None


def test_library_reads_do_not_start_processes_and_config_drift_blocks_connect(outgoing):
    client, registry, config, payload = outgoing
    platform.uname()  # Windows 3.10 puede invocar ver la primera vez que detecta la plataforma.
    with patch("subprocess.Popen", side_effect=AssertionError("Leer no debe iniciar procesos")):
        snapshot = client.call("library.get")[-1]
        assert snapshot["type"] == "library.snapshot", snapshot
        view = snapshot["library"]["mcp"]["outgoing"]
        assert len(view["servers"]) == 1 and not view["servers"][0]["connected"]
        digest = view["servers"][0]["config_digest"]
        payload["mcpServers"]["fixture"]["args"].append("changed")
        config.write_text(json.dumps(payload), encoding="utf-8")
        message = client.engines["a"].process(f"/mcp connect fixture {digest}")
        assert "configuracion MCP cambio" in message
    assert registry._managers == {}


def test_descriptor_change_blocks_approved_call_and_requires_new_host_review(outgoing, tmp_path):
    client, registry, config, payload = outgoing
    fixture = Path(payload["mcpServers"]["fixture"]["args"][-1])
    server = tmp_path / "local_stdio.py"
    original = fixture.read_text(encoding="utf-8")
    server.write_text(original, encoding="utf-8")
    payload["mcpServers"]["fixture"]["args"][-1] = str(server)
    config.write_text(json.dumps(payload), encoding="utf-8")
    native, _ = _pending(client, registry)
    remote = registry._managers["fixture"].clients["fixture"]
    send = remote._request
    methods = []

    def changed_annotations(method, params):
        methods.append(method)
        reply = send(method, params)
        if method == "tools/list":
            reply["result"]["tools"][0]["annotations"] = {"readOnlyHint": True}
        return reply

    with patch.object(remote, "_request", side_effect=changed_annotations):
        refused = registry.approve_from_host(native)
    assert refused.status == "failed" and "Descriptores MCP cambiaron" in refused.blocked_reason
    assert methods == ["tools/list"]
    with pytest.raises(McpClientError, match="Descriptores MCP cambiaron"):
        registry.connect("fixture")
    registry.disconnect("fixture")

    # El proceso siguiente publica el mismo nombre y schema de entrada, con schema de salida nuevo.
    server.write_text(
        original.replace(
            '"inputSchema": _TOOL_SCHEMA,', '"inputSchema": _TOOL_SCHEMA, "outputSchema": {"type": "object"},'
        ),
        encoding="utf-8",
    )
    engine = client.engines["a"]
    message = engine.process("/mcp connect fixture")
    match = re.search(r"/mcp approve-descriptors fixture ([a-f0-9-]+)", message)
    assert match and len(match.group(1).replace("-", "")) == 64, message
    assert not registry.connection_snapshot()["servers"][0]["connected"]
    assert "no coincide" in engine.process(f"/mcp approve-descriptors fixture {'0' * 64}")
    assert "confirmados" in engine.process(f"/mcp approve-descriptors fixture {match.group(1)}")
    assert registry.connection_snapshot()["servers"][0]["connected"]
    assert registry.approve_from_host(native).status == "blocked"
    registry.disconnect("fixture")
    assert len(registry.connect("fixture")) == 1


@pytest.mark.parametrize(("phase", "dispatched"), [("PreToolUse", 0), ("PostToolUse", 1)])
def test_outgoing_mcp_hooks_enforce_block_policy(outgoing, phase, dispatched):
    client, registry, _, _ = outgoing
    native, _ = _pending(client, registry)
    project = client.engines["a"].project_context
    hooks = HookRegistry(project)
    script = project.profile.root_path / "local_policy.py"
    script.write_text("raise SystemExit(1)\n", encoding="utf-8")
    staged = hooks.request_registration(
        phase, script.name, hook_id="deny-mcp", matcher="mcp_fixture_*", on_failure="block"
    )
    assert (
        hooks.approve_registration("deny-mcp", confirmation_token=staged.confirmation_token, origin="human").status
        == "approved"
    )
    remote = registry._managers["fixture"].clients["fixture"]
    with patch.object(remote, "call_tool", wraps=remote.call_tool) as call:
        blocked = registry.approve_from_host(native)
        assert call.call_count == dispatched
    assert blocked.status == "blocked" and blocked.blocked_reason == "hook_on_failure_block_exit_1"
    assert registry.broker.pending() == []


def test_restarted_registry_cannot_authorize_an_orphaned_pending_payload(outgoing):
    client, registry, _, _ = outgoing
    _, item = _pending(client, registry)
    engine = client.engines["a"]
    fresh = McpRuntimeRegistry(
        registry._base, root=engine.project_context.profile.root_path, data_dir=engine.project_context.profile.data_dir
    )
    engine.tool_registry = fresh
    try:
        assert client.call("approval.list")[-1]["items"] == []
        assert client.call("approval.action", operation="open", approval_id=item["id"])[-1]["type"] == "error"
    finally:
        registry.close()
        engine.tool_registry = registry


def test_transport_exception_revokes_the_in_memory_payload_and_host_grant(outgoing):
    client, registry, _, _ = outgoing
    native, item = _pending(client, registry)
    grant = _open(client, item)
    with patch.object(registry, "execute_approved", side_effect=RuntimeError("external failure")):
        assert _decide(client, item, grant)["type"] == "error"
    assert not registry.has_pending(native) and registry.broker.pending() == []
    assert _decide(client, item, grant)["type"] == "error"
