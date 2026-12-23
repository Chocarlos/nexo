"""Cableado de attachment_semantics: ingesta de adjuntos con runtime local opcional y degradacion explicita."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.attachment_derived import LOCAL_SEMANTICS_ENV, local_semantic_analyzer_for
from nexo.attachment_semantics import LocalAttachmentSemanticAnalyzer
from nexo.attachment_turn_context import AttachmentTurnContextBuilder
from nexo.bridge.production_services import ConversationAttachmentServiceAdapter
from nexo.conversation_attachments import AttachmentSource, ConversationAttachmentStore
from nexo.conversation_scope import ConversationScopeStore
from nexo.core_turns import CoreTurnProcessingMixin
from nexo.ollama_client import ChatClientError, OllamaClient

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


# --- 2. attachment_semantics en la ingesta de adjuntos -------------------------------------------


def test_image_attachment_runs_local_vision_and_persists_semantic_artifact(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "diagrama.png", PNG_BYTES, "image/png")
    vision = _FakeVision()
    builder = AttachmentTurnContextBuilder(store, semantic_analyzer=_analyzer(vision))

    context = builder.build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x")

    item = context.context_bundle.items[0]
    assert "diagrama de arquitectura" in item.sanitized_preview
    assert item.metadata["extractor"] in {"image_vision", "image_ocr_vision"}
    record = store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a")
    assert record is not None and record.depth == "semantic" and record.phase == "ready"

    builder.build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x")
    assert vision.calls == 1  # el artefacto semantico se reutiliza, no se re-ejecuta el modelo


def test_image_attachment_without_local_vision_degrades_explicitly(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "diagrama.png", PNG_BYTES, "image/png")
    for analyzer in (_analyzer(_FakeVision(), model=None), _analyzer(_OfflineVision())):
        context = AttachmentTurnContextBuilder(store, semantic_analyzer=analyzer).build(
            conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x"
        )
        item = context.context_bundle.items[0]
        assert item.metadata["extractor"] not in {"image_vision", "image_ocr_vision"}
        assert any("Analisis semantico local no disponible" in w for w in item.metadata["warnings"])  # type: ignore[union-attr]
        record = store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a")
        assert record is not None and record.depth != "semantic"


def test_text_attachments_never_reach_the_semantic_runtime(tmp_path: Path) -> None:
    store = _store(tmp_path)
    vision = _FakeVision()
    text_ref = _stage(store, tmp_path, "nota.txt", b"hola", "text/plain")
    AttachmentTurnContextBuilder(store, semantic_analyzer=_analyzer(vision)).build(
        conversation_id="conversation-a", attachment_ids=[text_ref.attachment_id], user_input="x"
    )
    assert vision.calls == 0


def test_bridge_extraction_uses_injected_semantic_analyzer(tmp_path: Path) -> None:
    scope_store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = scope_store.create("semantica")
    source = (tmp_path / "foto.png").resolve()
    source.write_bytes(PNG_BYTES)
    vision = _FakeVision()
    adapter = ConversationAttachmentServiceAdapter(scope_store, semantic_analyzer=_analyzer(vision))
    ref = tuple(
        adapter.stage(
            scope,
            ({"source_path": str(source), "source": "picker"},),
            operation_id="stage:semantica-1",
            progress=lambda _value: None,
            cancel_event=threading.Event(),
        )
    )[0]

    extraction = dict(adapter.extraction(scope, ref.attachment_id))

    assert "diagrama de arquitectura" in str(extraction["text"])
    assert extraction["extractor"] in {"image_vision", "image_ocr_vision"}


def test_engine_turn_path_builds_semantic_analyzer_only_for_loopback_ollama(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LOCAL_SEMANTICS_ENV, "1")
    assert local_semantic_analyzer_for(OllamaClient(base_url="https://ollama.example.com", model="m")) is None
    assert local_semantic_analyzer_for(object()) is None
    client = OllamaClient(base_url="http://127.0.0.1:11434", model="m")
    assert isinstance(local_semantic_analyzer_for(client), LocalAttachmentSemanticAnalyzer)

    vision = _FakeVision()
    monkeypatch.setattr(OllamaClient, "list_models", lambda self, **_kwargs: ("texto:1", "vision:local"))
    monkeypatch.setattr(
        OllamaClient,
        "show_model",
        lambda self, model, **_kwargs: SimpleNamespace(capabilities=("vision",) if model == "vision:local" else ()),
    )
    monkeypatch.setattr(
        OllamaClient, "chat", lambda self, messages, model=None, **_kwargs: vision.chat(messages, model=model)
    )
    scope_store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = scope_store.create("turno")
    store = ConversationAttachmentStore(scope_store.conversation_dir(scope.conversation_id), scope.conversation_id)
    ref = _stage(store, tmp_path, "foto.png", PNG_BYTES, "image/png")
    host = SimpleNamespace(
        conversation_scope=scope,
        conversation_scope_store=scope_store,
        activity_logger=SimpleNamespace(info=lambda _message: None),
        settings=SimpleNamespace(max_context_tokens=3000, max_context_chars=2000),
        client=client,
    )

    context = CoreTurnProcessingMixin._build_attachment_turn_context(host, "describe", [ref.attachment_id])  # type: ignore[arg-type]

    assert "diagrama de arquitectura" in context.context_bundle.items[0].sanitized_preview
    assert vision.calls == 1


# --- Revision: el analisis nunca bloquea el turno, opt-in explicito, degradacion sin cryptography ---


class _SlowVision:
    def __init__(self, release: threading.Event) -> None:
        self.release = release
        self.calls = 0

    def chat(self, messages: list[dict[str, object]], *, model: str) -> str:
        self.calls += 1
        self.release.wait(30)
        return "Descripcion tardia de la imagen."


def test_slow_local_vision_never_blocks_the_turn_and_is_cached_for_later_turns(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "lenta.png", PNG_BYTES, "image/png")
    release = threading.Event()
    vision = _SlowVision(release)
    builder = AttachmentTurnContextBuilder(store, semantic_analyzer=_analyzer(vision))
    builder._derived._turn_wait_seconds = 0.2  # presupuesto corto del turno

    started = time.monotonic()
    first = builder.build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x")
    elapsed = time.monotonic() - started
    assert elapsed < 5  # el analizador sigue bloqueado: el turno no lo espera
    item = first.context_bundle.items[0]
    assert "Descripcion tardia" not in item.sanitized_preview
    assert any("en curso" in w for w in item.metadata["warnings"])  # type: ignore[union-attr]

    # Un segundo turno mientras sigue en vuelo no relanza el modelo.
    builder.build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x")
    release.set()
    deadline = time.monotonic() + 10
    record = None
    while time.monotonic() < deadline:
        record = store.load_artifact_record(ref.attachment_id, conversation_id="conversation-a")
        if record is not None and record.depth == "semantic":
            break
        time.sleep(0.05)
    assert record is not None and record.depth == "semantic"
    third = builder.build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x")
    assert "Descripcion tardia" in third.context_bundle.items[0].sanitized_preview
    assert vision.calls == 1


def test_local_semantics_is_off_by_default_without_probing_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(LOCAL_SEMANTICS_ENV, raising=False)
    probes: list[str] = []
    monkeypatch.setattr(OllamaClient, "list_models", lambda self, **_kwargs: probes.append("list") or ())
    assert local_semantic_analyzer_for(OllamaClient(base_url="http://127.0.0.1:11434", model="m")) is None
    assert probes == []


def test_attachment_turn_without_cryptography_keeps_extracting_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("cryptography", "cryptography.exceptions", "cryptography.hazmat.primitives.ciphers.aead"):
        monkeypatch.setitem(sys.modules, name, None)
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "nota.txt", b"hola mundo", "text/plain")

    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="x"
    )

    item = context.context_bundle.items[0]
    assert item.extraction_status == "extracted"
    assert "hola mundo" in item.sanitized_preview
    assert any("no persistido" in w for w in item.metadata["warnings"])  # type: ignore[union-attr]
