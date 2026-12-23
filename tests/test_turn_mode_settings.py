from __future__ import annotations

import threading
from dataclasses import replace

import pytest

from nexo.conversation_scope import PermissionMode
from nexo.core import ChatbotEngine
from nexo.router import RouteDecision
from tests.test_bridge_graph import _Client


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    result = _Client(tmp_path, engine_factory=factory)
    yield result
    result.mux.close()


@pytest.mark.parametrize("mode", ["programacion", "depuracion", "revision", "explicacion"])
def test_mode_set_uses_original_contract_and_survives_engine_restart(client, tmp_path, mode):
    result = client.call("mode.set", control="pinned", mode=mode)[-1]
    assert result["type"] == "mode.changed", result
    assert result["mode"]["control"] == "pinned" and result["mode"]["pinned_mode"] == mode
    assert client.engines["a"].session.mode_is_pinned is True
    assert client.engines["a"].conversation_scope.permission_mode is PermissionMode.ASK
    restored = ChatbotEngine.create_for_conversation(
        conversation_id="a", data_root=tmp_path / "data", resume_jobs=False
    )
    assert restored.session.mode_is_pinned is True and restored.session.mode == mode
    assert restored.conversation_scope.permission_mode is PermissionMode.ASK


def test_mode_auto_clears_pin_and_get_reports_confirmed_configuration(client):
    assert client.call("mode.set", control="pinned", mode="revision")[-1]["type"] == "mode.changed"
    result = client.call("mode.set", control="auto")[-1]
    assert result["mode"]["control"] == "auto" and result["mode"]["pinned_mode"] is None
    assert client.engines["a"].session.mode_is_pinned is False
    assert client.call("mode.get")[-1]["mode"] == result["mode"]


def test_mode_save_failure_does_not_change_memory_or_ack_success(client, monkeypatch):
    assert client.call("mode.get")[-1]["type"] == "mode.changed"
    session = client.engines["a"].session
    previous = session.mode

    def fail(_state):
        raise OSError("controlled write failure")

    monkeypatch.setattr(session.state_store, "save", fail)
    result = client.call("mode.set", control="pinned", mode="revision")[-1]
    assert result["type"] == "error" and result["id"] == "request"
    assert session.mode == previous and session.mode_is_pinned is False


@pytest.mark.parametrize("pinned", [False, True])
def test_effective_mode_reaches_real_turn_even_when_router_suggests_another(client, monkeypatch, pinned):
    result = client.call("mode.set", **({"control": "pinned", "mode": "revision"} if pinned else {"control": "auto"}))[
        -1
    ]
    assert result["type"] == "mode.changed"
    engine = client.engines["a"]
    route = RouteDecision(
        mode_override="depuracion",
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response="controlled response",
        reason="test",
    )
    monkeypatch.setattr("nexo.core_turns.TaskRouter.route", lambda *args, **kwargs: route)
    assert engine.process("Consulta general") == "controlled response"
    assert engine.session.last_effective_mode == ("revision" if pinned else "depuracion")
    reported = client.call("mode.get")[-1]["mode"]
    assert reported["effective_mode"] == engine.session.last_effective_mode
    assert engine.session.mode_is_pinned is pinned


@pytest.mark.parametrize(
    "args",
    [
        {"control": True},
        {"control": "pinned"},
        {"control": "pinned", "mode": "PLAN"},
        {"control": "auto", "mode": False},
        {"control": "auto", "permission_mode": "automatic"},
    ],
)
def test_invalid_mode_does_not_change_permissions_or_configuration(client, args):
    client.call("mode.get")
    engine = client.engines["a"]
    previous = engine.conversation_scope
    result = client.call("mode.set", **args)[-1]
    assert result["type"] == "error" and result["id"] == "request"
    assert engine.conversation_scope == previous
    assert engine.session.mode_is_pinned is False


def test_busy_turn_cannot_be_reconfigured(client, monkeypatch):
    client.call("mode.get")
    engine = client.engines["a"]
    entered, release = threading.Event(), threading.Event()

    def turn(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return "done"

    monkeypatch.setattr(engine, "_process_turn", turn)
    client.mux.handle({"type": "chat", "id": "chat", "conversation_id": "a", "text": "Consulta"})
    try:
        assert entered.wait(5)
        result = client.call("mode.set", control="pinned", mode="revision")[-1]
        assert result["type"] == "busy"
        assert engine.session.mode_is_pinned is False
    finally:
        release.set()


def test_mode_setting_preserves_newer_history_and_accepts_committed_write(client, monkeypatch):
    client.call("mode.get")
    session = client.engines["a"].session
    store = session.state_store
    latest = replace(store.load("programacion"), messages=[{"role": "user", "content": "newer history"}])
    store.save(latest)
    original_save = store.save

    def committed_then_error(state):
        original_save(state)
        raise OSError("failure after replace")

    monkeypatch.setattr(store, "save", committed_then_error)
    result = client.call("mode.set", control="pinned", mode="revision")[-1]
    assert result["type"] == "mode.changed"
    assert session.mode_is_pinned is True
    assert store.load("programacion").messages == latest.messages


def test_unwired_peer_does_not_announce_response_modes(tmp_path):
    client = _Client(tmp_path, wired=False)
    try:
        client.mux.handle({"type": "hello"})
        ready = next(event for event in client.events if event["type"] == "ready")
        assert "response_modes" not in ready["capabilities"]["features"]
        assert client.call("mode.set", control="pinned", mode="revision")[-1]["type"] == "error"
    finally:
        client.mux.close()
