from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nexo.bridge.session import BridgeSession
from nexo.cancellation import OperationCancelled
from nexo.llm_providers.base import ModelResponse
from nexo.patcher import PendingPatch, ProposedFileChange
from tests.test_bridge_turn_details import Engine, drive
from tests.test_project_cloud_wiring import build_caller


def test_no_model_turn_never_reuses_an_old_cloud_result(tmp_path):
    engine = Engine(tmp_path)
    engine.model_caller = SimpleNamespace(
        last_call_result=SimpleNamespace(
            used_alias="cloud_fallback", provider="old", model="stale", cloud_egress_preview={"secret": "old"}
        )
    )
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="hello")
    routing = [event for event in emitted if event["type"] == "turn.routing"]
    assert len(routing) == 1
    assert routing[0]["effective_model_id"] == "none"
    assert not routing[0]["cloud_used"] and not routing[0]["data_sent"]
    assert next(i for i, e in enumerate(emitted) if e["type"] == "turn.routing") < next(
        i for i, e in enumerate(emitted) if e["type"] == "turn.end"
    )


@pytest.mark.parametrize(
    "disposition,status,cloud_status",
    [("completed", "ok", "returned"), ("failed", "error", "unconfirmed"), ("cancelled", "cancelled", "unconfirmed")],
)
def test_actual_caller_in_bridge_preserves_terminal_state_and_uncertainty(
    tmp_path, monkeypatch, disposition, status, cloud_status
):
    caller, _, _ = build_caller(tmp_path, monkeypatch)
    provider = MagicMock()
    provider.generate.return_value = ModelResponse(provider="test", alias="cloud_fallback", model="cloud", content="ok")
    if disposition != "completed":
        provider.generate.side_effect = (
            OperationCancelled() if disposition == "cancelled" else OSError("controlled failure")
        )
    caller.providers.providers["cloud_fallback"] = provider
    engine = Engine(tmp_path)
    engine.model_caller = caller

    def process(*args, **kwargs):
        return caller._call_profile_and_collect(
            [{"role": "user", "content": "private"}],
            caller.model_registry.cloud_fallback,
            alias_override="cloud_fallback",
            cloud_grant_expires_at=4102444800.0,
        )[0]

    monkeypatch.setattr(engine, "process", process)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="hello")
    routing = next(e for e in emitted if e["type"] == "turn.routing")
    terminal = next(e for e in emitted if e["type"] == "turn.end")
    assert terminal["status"] == status
    assert routing["turn_id"] == terminal["turn_id"] and routing["cloud_status"] == cloud_status
    assert routing["cloud_used"] and routing["call_count"] == 1
    assert routing["data_sent"] == ["prompt_text"]
    assert session._worker is None


def test_awaiting_approval_still_publishes_facts_and_keeps_pending_gate(tmp_path, monkeypatch):
    engine = Engine(tmp_path)

    def propose(*args, **kwargs):
        engine.pending_patch = PendingPatch(changes=(ProposedFileChange("app.py", "value = 2\n", "python", "replace"),))
        return "Parche pendiente"

    monkeypatch.setattr(engine, "process", propose)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="patch")
    routing = next(e for e in emitted if e["type"] == "turn.routing")
    assert not routing["cloud_used"] and routing["call_count"] == 0
    assert next(e for e in emitted if e["type"] == "turn.end")["status"] == "awaiting_approval"
    assert engine.pending_patch is not None
    assert not (tmp_path / "app.py").exists()
