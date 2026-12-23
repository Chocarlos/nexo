"""Cableado de attachment_artifacts: el builder de contexto registra previews derivados via el store."""

from __future__ import annotations

from pathlib import Path

from nexo.attachment_semantics import LocalAttachmentSemanticAnalyzer
from nexo.attachment_turn_context import AttachmentTurnContextBuilder
from nexo.conversation_attachments import AttachmentSource, ConversationAttachmentStore
from nexo.ollama_client import ChatClientError

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-image-body"


def _store(tmp_path: Path, conversation_id: str = "conversation-a") -> ConversationAttachmentStore:
    return ConversationAttachmentStore(tmp_path / conversation_id, conversation_id)


def _stage(store: ConversationAttachmentStore, tmp_path: Path, name: str, payload: bytes, mime_type: str):
    source = tmp_path / "picker" / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(payload)
    return store.stage(source, source=AttachmentSource.PICKER, mime_type=mime_type)


class _FakeVision:
    def __init__(self, reply: str = "Un diagrama de arquitectura con tres cajas.") -> None:
        self.reply = reply
        self.calls = 0

    def chat(self, messages: list[dict[str, object]], *, model: str) -> str:
        self.calls += 1
        assert model == "vision:local"
        assert messages[0]["images"]
        return self.reply


class _OfflineVision:
    @staticmethod
    def chat(messages: list[dict[str, object]], *, model: str) -> str:
        raise ChatClientError("sin conexion")


def _analyzer(client: object, model: str | None = "vision:local") -> LocalAttachmentSemanticAnalyzer:
    return LocalAttachmentSemanticAnalyzer(ollama_client=client, vision_model_resolver=lambda: model)  # type: ignore[arg-type]


# --- 1. attachment_artifacts <-> ConversationAttachmentStore -------------------------------------


def test_turn_context_registers_derived_preview_as_encrypted_artifact_record(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "nota.txt", b"contenido local seguro", "text/plain")

    AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="resume"
    )

    record = store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a")
    assert record is not None
    assert record.phase == "ready" and record.depth == "semantic"
    assert record.preview == "contenido local seguro"
    assert record.source_sha256 == ref.sha256
    stored = next((tmp_path / "conversation-a" / "attachments" / "artifacts").iterdir()).read_bytes()
    assert b"contenido local seguro" not in stored  # cifrado en reposo


def test_artifact_record_is_not_rewritten_when_unchanged_and_corrections_survive(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "nota.txt", b"original", "text/plain")
    builder = AttachmentTurnContextBuilder(store)
    ids = [ref.attachment_id]
    builder.build(conversation_id="conversation-a", attachment_ids=ids, user_input="x")
    first = store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a")
    builder.build(conversation_id="conversation-a", attachment_ids=ids, user_input="x")
    assert store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a") == first

    assert first is not None
    store.save_artifact_record(first.corrected("texto corregido por el usuario", expected_revision=first.revision))
    context = builder.build(conversation_id="conversation-a", attachment_ids=ids, user_input="x")
    assert context.context_bundle.items[0].sanitized_preview == "texto corregido por el usuario"


def test_corrupt_artifact_record_is_regenerated_with_explicit_warning(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "nota.txt", b"contenido", "text/plain")
    store.write_extraction_artifact(ref.attachment_id, b"{no json", conversation_id="conversation-a")

    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x"
    )

    item = context.context_bundle.items[0]
    assert item.sanitized_preview == "contenido"
    assert any("descartado" in warning for warning in item.metadata["warnings"])  # type: ignore[union-attr]
    assert store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a") is not None
