from __future__ import annotations

from pathlib import Path

import pytest

from nexo.conversation_attachments import (
    MAX_STAGED_ATTACHMENT_BYTES,
    MAX_STAGED_BATCH_ITEMS,
    AttachmentContentTooLarge,
    AttachmentStageItem,
    ConversationAttachmentStore,
)
from nexo.file_extraction import FileExtractionRegistry


def test_attachment_names_reject_traversal_ads_and_dos_devices(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_text("safe", encoding="utf-8")
    store = ConversationAttachmentStore(tmp_path / "store", "conversation-a")
    for name in ("../secret", "a\\..\\secret", "file.txt:secret", "CON.txt", "LPT1.log", "name."):
        with pytest.raises(ValueError):
            store.stage(source, source="picker", display_name=name)


def test_attachment_stage_limits_file_size_and_batch_count(tmp_path: Path) -> None:
    oversized = tmp_path / "large.bin"
    with oversized.open("wb") as handle:
        handle.truncate(MAX_STAGED_ATTACHMENT_BYTES + 1)
    store = ConversationAttachmentStore(tmp_path / "store", "conversation-a")
    with pytest.raises(AttachmentContentTooLarge):
        store.stage(oversized, source="picker")

    source = tmp_path / "small.txt"
    source.write_text("x", encoding="utf-8")
    items = [AttachmentStageItem(source, "picker") for _ in range(MAX_STAGED_BATCH_ITEMS + 1)]
    with pytest.raises(AttachmentContentTooLarge):
        store.stage_many(items, operation_id="bounded-batch")


def test_false_text_mime_does_not_override_pdf_extension() -> None:
    import io

    result = FileExtractionRegistry().extract_stream(
        io.BytesIO(b"%PDF-1.7\nnot plain text"),
        display_name="document.pdf",
        mime_type="text/plain",
        size_bytes=24,
        max_chars=100,
    )
    assert result.extractor != "text"


def test_persisted_refs_with_legacy_names_still_load() -> None:
    # Refs guardadas antes de 8481144 (p. ej. nombres de Linux con ':') no deben
    # dejar ilegible todo el indice de la conversacion.
    from nexo.conversation_attachments import AttachmentRef

    for name in ("acta 10:30.txt", "CON.txt", "informe."):
        ref = AttachmentRef(
            attachment_id="att_" + "a" * 64,
            conversation_id="conversation-a",
            display_name=name,
            mime_type="text/plain",
            size_bytes=1,
            sha256="0" * 64,
            source="picker",
            extraction_status="pending",
            created_at="2026-10-06T00:00:00Z",
        )
        assert ref.display_name == name


def test_real_file_names_are_sanitized_not_rejected() -> None:
    from nexo.conversation_attachments import _portable_display_name

    assert _portable_display_name("acta 10:30.txt") == "acta 10_30.txt"
    assert _portable_display_name("informe.") == "informe"
    assert _portable_display_name("CON.txt") == "_CON.txt"
    assert _portable_display_name("normal.pdf") == "normal.pdf"
