"""The failure message offers the approval inbox only for a registered request."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nexo.bridge.session import BridgeSession
from nexo.conversation_scope import ConversationScopeStore
from nexo.core_turn_failures import handle_model_provider_failure
from nexo.native_tool_state import NativeToolApprovalRequired
from tests.test_bridge_turn_details import drive
from tests.test_headless_turn import _Harness, _project


def test_unregistered_native_approval_points_to_retry() -> None:
    runtime = SimpleNamespace(attach_cycle_result=Mock())
    turn = SimpleNamespace(
        agent_runtime=runtime,
        session=SimpleNamespace(save=Mock()),
        _job_affected_paths_from_cycle=lambda *_args: (),
    )
    message = handle_model_provider_failure(
        turn,
        turn_job=SimpleNamespace(job_id="turn-job"),
        error=NativeToolApprovalRequired("Una herramienta requiere aprobación."),
        interpretation=SimpleNamespace(kind="task"),
        route=SimpleNamespace(model_alias="local_fast"),
        retrieval=None,
    )
    assert "Reintenta el turno" in message
    assert "Bandeja" not in message
    assert runtime.attach_cycle_result.call_args.kwargs["awaiting_approval"] is False
    assert runtime.attach_cycle_result.call_args.kwargs["blocked"] is True


def test_web_command_updates_reopened_scope_and_current_bridge_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    store = ConversationScopeStore(tmp_path / "datos")
    scope = store.create().open_as_project(_project(tmp_path), data_root=store.data_root)
    store.save(scope)
    engine = _Harness()(scope, store)
    received: list[dict] = []
    session = BridgeSession(engine, received.append, conversation_id=scope.conversation_id)
    try:
        drive(session, type="chat", text="/web docs")
        updated = [event for event in received if event["type"] == "conversation.scope"]
        assert updated[-1]["scope"]["network_access"] == "docs"
        assert store.load(scope.conversation_id).network_access == "docs"
        assert any(event["type"] == "message" and "Red de la conversacion: docs" in event["text"] for event in received)
    finally:
        session.close()
