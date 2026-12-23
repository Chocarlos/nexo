import json
from types import SimpleNamespace

import pytest

from nexo import provider_egress_journal as journal
from nexo.llm_providers.base import NonFallbackProviderError
from nexo.model_routing_trace import model_dispatch
from nexo.provider_egress_journal import read_dispatches
from tests.test_model_routing_trace import call as routing_call
from tests.test_model_routing_trace import caller  # noqa: F401 - fixture real de ModelCaller


def dispatch(path, cloud=True):
    return model_dispatch(
        alias="cloud_fallback",
        provider="anthropic",
        model="fixture",
        cloud=cloud,
        destination="https://api.example.com:8443/v1",
        grant_expires_at=4102444800.0,
        messages=[{"role": "user", "content": "TOP_SECRET sk-test1234567890"}],
        attachments=False,
        audit_path=path,
    )


def test_dispatch_is_persisted_without_trace_or_message_content(tmp_path):
    path = tmp_path / "provider_egress.jsonl"
    with dispatch(path):
        pass
    rows = read_dispatches(path)
    assert [r["event"] for r in rows] == ["returned", "dispatch_attempt"]
    assert "TOP_SECRET" not in path.read_text() and "sk-test1234567890" not in path.read_text()
    assert rows[0]["detail"] == "prompt_text"
    for line in path.read_text().splitlines():
        record = json.loads(line)
        assert record["destination_origin"] == "https://api.example.com:8443"
        assert record["purpose"] == "model_completion"
        assert record["grant_expires_at_epoch"] == 4102444800.0
    assert ":8443/v1" not in path.read_text()
    # Un lector nuevo recupera la misma evidencia sin ningun port vivo.
    assert read_dispatches(path) == rows


def test_failed_dispatch_is_unconfirmed_and_local_is_not_egress(tmp_path):
    path = tmp_path / "provider_egress.jsonl"
    with dispatch(path, cloud=False):
        pass
    assert not path.exists()
    with pytest.raises(RuntimeError):
        with dispatch(path):
            raise RuntimeError("no response")
    assert read_dispatches(path)[0]["event"] == "unconfirmed"


def test_audit_failure_blocks_before_dispatch_and_corrupt_tail_is_bounded(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    ran = False
    with pytest.raises(NonFallbackProviderError):
        with dispatch(blocker / "journal"):
            ran = True
    assert not ran
    path = tmp_path / "journal"
    path.write_text(
        "bad\n" + json.dumps({"event": "returned", "provider": "anthropic", "categories": ["prompt_text"]}) + "\n"
    )
    assert len(read_dispatches(path)) == 1


def test_real_model_caller_persists_dispatch_metadata(caller):
    assert routing_call(caller, "cloud_fallback")[0] == "ok"
    path = caller.activity_logger.log_file.parent / "provider_egress.jsonl"
    assert read_dispatches(path)[0]["event"] == "returned"
    raw = path.read_text()
    assert "never-persist" not in raw and "private prompt" not in raw
    result = json.loads(raw.splitlines()[-1])
    assert result["destination_origin"] == "https://api.example.com"
    assert result["purpose"] == "model_completion"
    assert result["categories"] == ["prompt_text", "conversation_context"]
    assert result["grant_expires_at_epoch"] == 4102444800.0


def test_grant_expiring_during_journal_write_blocks_real_model_caller(caller, monkeypatch):
    now = SimpleNamespace(epoch=4102444799.0)
    original_append = journal._append

    def append_and_advance(path, payload):
        original_append(path, payload)
        now.epoch += 1

    monkeypatch.setattr(journal, "time", SimpleNamespace(time=lambda: now.epoch))
    monkeypatch.setattr(journal, "_append", append_and_advance)

    with pytest.raises(NonFallbackProviderError, match="vencio antes del despacho"):
        routing_call(caller, "cloud_fallback")
    caller.providers.providers["cloud_fallback"].generate.assert_not_called()
    path = caller.activity_logger.log_file.parent / "provider_egress.jsonl"
    assert [row["event"] for row in read_dispatches(path)] == ["blocked", "dispatch_attempt"]
