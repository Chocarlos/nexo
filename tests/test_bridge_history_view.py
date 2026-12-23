from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nexo.bridge import protocol
from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers.history import features, handle, handlers, history_page_event
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.session import BridgeSession
from nexo.bridge.session_views import process_turn
from nexo.conversation_scope import ConversationScope
from nexo.memory import ConversationMemory
from nexo.transcript import MAX_HISTORY_PAGE_BYTES, TranscriptStore


def _engine(tmp_path: Path, conversation_id: str = "a"):
    transcript = TranscriptStore(tmp_path / conversation_id / "transcript.sqlite3", conversation_id)
    memory = ConversationMemory(10, 1000, on_add=transcript.append, on_clear=transcript.clear)
    return SimpleNamespace(
        session=SimpleNamespace(transcript=transcript, memory=memory),
        conversation_scope=ConversationScope(conversation_id, tmp_path / conversation_id),
        pending_action=None,
        pending_patch=None,
        pending_plan=None,
        event_bus=None,
        agent_runtime=None,
        close=Mock(),
    )


def _context(engine, emitted, request_id="history-own"):
    return RequestContext(
        request_type="conversation.history.get",
        conversation_id="a",
        request_id=request_id,
        emit=emitted.append,
        scope=lambda: engine.conversation_scope,
        session=lambda: SimpleNamespace(engine=engine),
    )


def test_feature_and_core_sets_remain_optional():
    assert features(handlers()) == {"history_view": 1}
    assert features({}) == {}
    assert "conversation.history.get" not in protocol.CORE_REQUEST_TYPES
    assert "conversation.history.page" not in protocol.CORE_EVENT_TYPES


def test_real_multiplexer_registry_reaches_store_and_correlates_older_page(tmp_path: Path):
    engines = {key: _engine(tmp_path, key) for key in ("a", "b")}
    engines["a"].session.transcript.append_many({"role": "user", "content": f"entrada {i}"} for i in range(10_000))
    engines["b"].session.memory.add("user", "private B")
    emitted = []
    mux = BridgeMultiplexer(engines.__getitem__, emitted.append, initial_conversation_id="a")
    try:
        mux.handle({"type": "hello"})
        assert (
            next(event for event in emitted if event["type"] == "ready")["capabilities"]["features"]["history_view"]
            == 1
        )
        mux.handle({"type": "conversation.get", "conversation_id": "a"})
        page = next(event for event in reversed(emitted) if event["type"] == "conversation.history.page")
        assert page["total"] == 10_000 and len(page["messages"]) == 50
        assert "private B" not in json.dumps(page)
        assert len(json.dumps(page).encode()) < MAX_HISTORY_PAGE_BYTES
        mux.handle(
            {
                "type": "conversation.history.get",
                "conversation_id": "a",
                "id": "older",
                "before": page["next_before"],
                "limit": 10,
            }
        )
        assert emitted[-1]["id"] == "older" and len(emitted[-1]["messages"]) == 10
        assert emitted[-1]["messages"][-1]["content"] == "entrada 9949"
        assert emitted[-1]["reset"] is False
    finally:
        mux.close()


@pytest.mark.parametrize(
    "payload", [{"limit": True}, {"limit": 51}, {"before": 3}, {"before": "../secret"}, {"path": "other.sqlite3"}]
)
def test_malformed_requests_are_correlated_and_do_not_mutate(tmp_path: Path, payload):
    engine = _engine(tmp_path)
    engine.session.memory.add("user", "persisted")
    emitted = []
    handle(
        _context(engine, emitted),
        {"type": "conversation.history.get", "conversation_id": "a", "id": "history-own", **payload},
    )
    assert emitted[-1]["type"] == "error" and emitted[-1]["id"] == "history-own"
    assert engine.session.transcript.page()["total"] == 1
    assert engine.pending_action is None


def test_wrong_scope_and_missing_store_fail_closed(tmp_path: Path):
    engine = _engine(tmp_path, "b")
    with pytest.raises(ValueError, match="otra conversacion"):
        history_page_event(engine, "a")
    emitted = []
    engine.session.transcript = None
    handle(_context(engine, emitted), {"type": "conversation.history.get"})
    assert emitted[-1]["type"] == "error"


def test_session_get_preserves_legacy_fallback_and_adds_bounded_page(tmp_path: Path):
    engine = _engine(tmp_path)
    for i in range(100):
        engine.session.memory.add("user", f"message {i}")
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    session.handle({"type": "conversation.get", "conversation_id": "a"})
    assert [event["type"] for event in emitted][-2:] == ["conversation.history", "conversation.history.page"]
    assert len(emitted[-2]["messages"]) <= 10
    assert emitted[-1]["total"] == 100
    session.close()


@pytest.mark.parametrize("raises", [False, True])
def test_clear_emits_authoritative_reset_even_if_turn_fails(tmp_path: Path, raises: bool):
    engine = _engine(tmp_path)
    engine.session.memory.add("user", "old")
    emitted = []

    def clear(*args, **kwargs):
        engine.session.memory.clear()
        if raises:
            raise ValueError("failure after clear")
        return "cleared"

    engine.process = clear
    if raises:
        with pytest.raises(ValueError, match="failure after clear"):
            process_turn(
                engine,
                "/clear",
                (),
                conversation_id="a",
                emit=emitted.append,
                progress_callback=lambda _: None,
                stream_callback=lambda _: None,
            )
    else:
        assert (
            process_turn(
                engine,
                "/clear",
                (),
                conversation_id="a",
                emit=emitted.append,
                progress_callback=lambda _: None,
                stream_callback=lambda _: None,
            )
            == "cleared"
        )
    assert emitted[-1]["type"] == "conversation.history.page"
    assert emitted[-1]["reset"] is True and emitted[-1]["total"] == 0


def test_legacy_engine_has_core_history_without_optional_store(tmp_path: Path):
    engine = _engine(tmp_path)
    engine.session.transcript = None
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    session.handle({"type": "conversation.get", "conversation_id": "a"})
    assert emitted[-1]["type"] == "conversation.history"
    session.close()
