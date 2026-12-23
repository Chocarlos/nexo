from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from nexo.attachment_artifacts import (
    AttachmentArtifactConflictError,
    AttachmentArtifactRecord,
)
from nexo.attachment_crypto import SEALED_PAYLOAD_MAGIC
from nexo.context_items import ExtractionStatus
from nexo.conversation_attachments import (
    AttachmentNotFoundError,
    AttachmentRef,
    AttachmentSource,
    ConversationAttachmentStore,
)
from nexo.file_extraction import FileExtractionResult


def _ref(payload: bytes = b"source") -> AttachmentRef:
    digest = hashlib.sha256(payload).hexdigest()
    return AttachmentRef(
        attachment_id=f"att_{digest}",
        conversation_id="conversation-a",
        display_name="report.txt",
        mime_type="text/plain",
        size_bytes=len(payload),
        sha256=digest,
        source=AttachmentSource.PICKER.value,
        extraction_status=ExtractionStatus.PENDING.value,
        created_at="2026-07-17T00:00:00+00:00",
    )


def _extraction(*, status: str, text: str, extractor: str = "text") -> FileExtractionResult:
    return FileExtractionResult(
        path=None,
        text=text,
        extractor=extractor,
        mime_type="text/plain",
        extraction_status=status,
    )


@pytest.mark.parametrize(
    ("status", "text", "extractor", "phase", "depth"),
    [
        (ExtractionStatus.EXTRACTED.value, "contenido", "text", "ready", "semantic"),
        (ExtractionStatus.EXTRACTED.value, "", "text", "partial", "metadata"),
        (ExtractionStatus.METADATA_ONLY.value, "metadata", "metadata", "partial", "metadata"),
        (ExtractionStatus.METADATA_ONLY.value, "nombres cifrados", "archive", "partial", "structural"),
        (ExtractionStatus.UNSUPPORTED.value, "", "metadata", "unsupported", "unsupported"),
        (ExtractionStatus.FAILED.value, "", "metadata", "failed", "metadata"),
    ],
)
def test_artifact_phase_never_marks_metadata_or_empty_text_ready(
    status: str,
    text: str,
    extractor: str,
    phase: str,
    depth: str,
) -> None:
    record = AttachmentArtifactRecord.from_extraction(
        _ref(),
        _extraction(status=status, text=text, extractor=extractor),
        preview=text,
    )
    assert record.phase == phase
    assert record.depth == depth


def test_artifact_roundtrip_is_strict_and_correction_is_optimistically_locked() -> None:
    record = AttachmentArtifactRecord.from_extraction(
        _ref(),
        _extraction(status=ExtractionStatus.EXTRACTED.value, text="inicial"),
        preview="inicial",
    )
    assert AttachmentArtifactRecord.from_dict(record.to_dict()) == record

    corrected = record.corrected("corregido", expected_revision=1)
    assert corrected.preview == "corregido"
    assert corrected.revision == 2
    assert corrected.corrected_at
    with pytest.raises(AttachmentArtifactConflictError):
        record.corrected("stale", expected_revision=2)

    extra = record.to_dict()
    extra["private_path"] = "C:\\private\\source.txt"
    with pytest.raises(ValueError, match="Contrato"):
        AttachmentArtifactRecord.from_dict(extra)

    assert record.to_public_dict()["provenance"] == {
        "source": "local",
        "mime_type": "text/plain",
        "size_bytes": 6,
    }


def test_artifact_correction_and_deserialization_reject_invalid_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    record = AttachmentArtifactRecord.from_extraction(
        _ref(), _extraction(status=ExtractionStatus.EXTRACTED.value, text="texto"), preview="texto"
    )
    import nexo.attachment_artifacts as artifacts

    monkeypatch.setattr(artifacts, "MAX_ARTIFACT_PREVIEW_CHARS", 5)
    with pytest.raises(ValueError, match="limite de preview"):
        record.corrected("demasiado largo", expected_revision=1)

    payload = record.to_dict()
    payload["warnings"] = [1]
    with pytest.raises(ValueError, match="warnings"):
        AttachmentArtifactRecord.from_dict(payload)

    payload = record.to_dict()
    payload["size_bytes"] = True
    with pytest.raises(ValueError, match="metadata"):
        AttachmentArtifactRecord.from_dict(payload)

    payload = record.to_dict()
    payload["degraded_reason"] = 1
    with pytest.raises(ValueError, match="degraded_reason"):
        AttachmentArtifactRecord.from_dict(payload)

    payload = record.to_dict()
    payload["corrected_at"] = 1
    with pytest.raises(ValueError, match="corrected_at"):
        AttachmentArtifactRecord.from_dict(payload)


@pytest.mark.parametrize(
    ("preview", "depth"),
    [("", "semantic"), ("solo metadata", "metadata")],
)
def test_persisted_ready_artifact_requires_usable_content(preview: str, depth: str) -> None:
    record = AttachmentArtifactRecord.from_extraction(
        _ref(),
        _extraction(status=ExtractionStatus.EXTRACTED.value, text="contenido"),
        preview="contenido",
    )

    with pytest.raises(ValueError, match="contenido utilizable"):
        replace(record, preview=preview, depth=depth).validate()


def test_encrypted_artifact_persistence_and_attachment_delete_cleanup(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_bytes(b"source")
    store = ConversationAttachmentStore(tmp_path / "conversation-a", "conversation-a")
    ref = store.stage(source, source=AttachmentSource.PICKER)
    record = AttachmentArtifactRecord.from_extraction(
        ref,
        _extraction(status=ExtractionStatus.EXTRACTED.value, text="preview secreto"),
        preview="preview secreto",
    )
    raw = (json.dumps(record.to_dict(), sort_keys=True) + "\n").encode()
    store.write_extraction_artifact(ref.attachment_id, raw, conversation_id="conversation-a")

    artifact_stem = hashlib.sha256(ref.attachment_id.encode("utf-8")).hexdigest()[:32]
    artifact_path = tmp_path / "conversation-a" / "attachments" / "artifacts" / f"{artifact_stem}.json.enc"
    encrypted = artifact_path.read_bytes()
    assert encrypted.startswith(SEALED_PAYLOAD_MAGIC)
    assert b"preview secreto" not in encrypted
    assert store.read_extraction_artifact(ref.attachment_id, conversation_id="conversation-a") == raw

    assert store.delete(ref.attachment_id, conversation_id="conversation-a") is True
    assert not artifact_path.exists()
    with pytest.raises(AttachmentNotFoundError):
        store.read_extraction_artifact(ref.attachment_id, conversation_id="conversation-a")


def test_legacy_encrypted_artifact_name_remains_readable_and_is_deleted(tmp_path: Path) -> None:
    source = tmp_path / "legacy-artifact.txt"
    source.write_bytes(b"source")
    store = ConversationAttachmentStore(tmp_path / "conversation-a", "conversation-a")
    ref = store.stage(source, source=AttachmentSource.PICKER)
    payload = b'{"preview":"heredado"}'
    store.write_extraction_artifact(ref.attachment_id, payload, conversation_id="conversation-a")
    artifact_dir = tmp_path / "conversation-a" / "attachments" / "artifacts"
    current_stem = hashlib.sha256(ref.attachment_id.encode("utf-8")).hexdigest()[:32]
    current = artifact_dir / f"{current_stem}.json.enc"
    legacy = artifact_dir / f"{ref.attachment_id}.json.enc"
    current.replace(legacy)

    assert store.read_extraction_artifact(ref.attachment_id, conversation_id="conversation-a") == payload
    assert store.delete(ref.attachment_id, conversation_id="conversation-a") is True
    assert not current.exists()
    assert not legacy.exists()


def test_conversation_cleanup_removes_artifact_and_conversation_key(tmp_path: Path) -> None:
    source = tmp_path / "cleanup.txt"
    source.write_bytes(b"source")
    store = ConversationAttachmentStore(tmp_path / "conversation-a", "conversation-a")
    ref = store.stage(source, source=AttachmentSource.PICKER)
    store.write_extraction_artifact(ref.attachment_id, b"preview", conversation_id="conversation-a")
    key_path = tmp_path / "conversation-a" / "attachments" / "artifact-key.json"
    assert key_path.exists()

    store.cleanup_conversation(conversation_id="conversation-a")

    assert not key_path.exists()
    with pytest.raises(AttachmentNotFoundError):
        store.read_extraction_artifact(ref.attachment_id, conversation_id="conversation-a")


def test_artifact_validation_rejects_another_source_blob() -> None:
    record = AttachmentArtifactRecord.from_extraction(
        _ref(b"first"),
        _extraction(status=ExtractionStatus.EXTRACTED.value, text="contenido"),
        preview="contenido",
    )
    with pytest.raises(ValueError, match="no corresponde"):
        record.validate(ref=_ref(b"second"))


def test_artifact_redacts_private_host_paths_but_preserves_application_routes() -> None:
    record = AttachmentArtifactRecord.from_extraction(
        _ref(),
        _extraction(status=ExtractionStatus.EXTRACTED.value, text="unused"),
        preview="C:\\Users\\Ana\\secret.txt\n/home/ana/private.txt\nGET /api/tasks",
    )
    assert "C:\\Users" not in record.preview
    assert "/home/ana" not in record.preview
    assert record.preview.count("[RUTA_LOCAL_REDACTADA]") == 2
    assert "GET /api/tasks" in record.preview
