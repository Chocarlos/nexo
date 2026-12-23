"""Fallos de auditoria best-effort: visibles en el log, sin payload ni cambio de flujo."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

from nexo.agent_action_reporting import _guard_operational_claim
from nexo.conversation_attachments import AttachmentSource, ConversationAttachmentStore


def test_attachment_audit_failure_is_logged_without_payload(tmp_path: Path, caplog) -> None:
    source = tmp_path / "secreto-nombre.txt"
    source.write_text("contenido", encoding="utf-8")

    def broken_audit(event: str, payload: dict[str, object]) -> None:
        raise OSError(f"disco lleno {payload}")

    store = ConversationAttachmentStore(tmp_path / "conv", "conv", audit_callback=broken_audit)
    with caplog.at_level(logging.WARNING, logger="nexo.conversation_attachments"):
        ref = store.stage(source, source=AttachmentSource.PICKER, display_name="secreto-nombre.txt")

    assert ref.attachment_id  # la auditoria rota no invalida el staging
    messages = [record.getMessage() for record in caplog.records]
    assert any("attachment_staged" in message and "OSError" in message for message in messages)
    assert all("secreto-nombre" not in message and ref.attachment_id not in message for message in messages)
    assert all(record.exc_info is None for record in caplog.records)


def test_claim_guard_audit_failure_is_logged_and_decision_kept(caplog) -> None:
    class _BrokenLedger:
        def record_response_guard(self, **_kwargs: object) -> None:
            raise RuntimeError("ledger roto")

    executor = SimpleNamespace(tool_evidence_ledger=_BrokenLedger(), project_context=None)
    with caplog.at_level(logging.WARNING, logger="nexo.agent_action_reporting"):
        decision = _guard_operational_claim(executor, "respuesta privada", job_id="job-1", mission_id="m-1")

    assert decision is not None
    messages = [record.getMessage() for record in caplog.records]
    assert any("job-1" in message and "RuntimeError" in message for message in messages)
    assert all("respuesta privada" not in message for message in messages)
