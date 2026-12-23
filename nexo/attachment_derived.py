"""Derived attachment artifacts: local semantic enrichment plus durable registration.

This is the production seam between ``AttachmentTurnContextBuilder`` and three
otherwise isolated contracts: ``AttachmentArtifactRecord`` (strict, encrypted
preview record stored through ``ConversationAttachmentStore``) and the optional
local semantic runtime (``LocalAttachmentSemanticAnalyzer``). Nothing here sends
bytes off-device and nothing materialises a plaintext attachment path.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import replace
from urllib.parse import urlparse

from nexo.attachment_artifacts import AttachmentArtifactRecord
from nexo.attachment_semantics import (
    MAX_MEDIA_BYTES,
    MAX_PDF_OCR_PAGES,
    MAX_VISION_IMAGE_BYTES,
    AttachmentSemanticAnalyzer,
    AttachmentSemanticUnavailable,
    LocalAttachmentSemanticAnalyzer,
    LocalSemanticResult,
)
from nexo.context_items import ExtractionStatus, redact_context_value
from nexo.conversation_attachments import AttachmentError, AttachmentRef, ConversationAttachmentStore
from nexo.file_extraction import FileExtractionResult
from nexo.ollama_client import ChatClientError, OllamaClient

LOGGER = logging.getLogger(__name__)

# Extractors whose output is expensive/non-deterministic: a stored record is reused
# instead of re-running the local model on every turn.
_CACHED_SEMANTIC_EXTRACTORS = frozenset(
    {"image_vision", "image_ocr_vision", "pdf_ocr", "audio_transcription", "video_semantic"}
)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Opt-in explicito: el analisis local carga un modelo de vision en Ollama (puede
# desalojar al modelo de chat) y tarda hasta minutos; por defecto no se activa.
LOCAL_SEMANTICS_ENV = "NEXO_ATTACHMENT_LOCAL_SEMANTICS"
# Presupuesto maximo que un turno espera al analisis; el resto corre en segundo
# plano y queda cacheado (artefacto cifrado) para los turnos siguientes.
DEFAULT_TURN_WAIT_SECONDS = 1.5
_PENDING_WARNING = "Analisis semantico local en curso; estara disponible en los turnos siguientes."
_INFLIGHT: set[tuple[str, str, str]] = set()
_INFLIGHT_LOCK = threading.Lock()


class DerivedAttachmentArtifacts:
    """Resolve, enrich and register derived previews for one conversation store."""

    def __init__(
        self,
        store: ConversationAttachmentStore,
        analyzer: AttachmentSemanticAnalyzer | None = None,
        *,
        turn_wait_seconds: float = DEFAULT_TURN_WAIT_SECONDS,
    ) -> None:
        self._store = store
        self._analyzer = analyzer
        self._turn_wait_seconds = max(0.0, float(turn_wait_seconds))

    def cached(self, ref: AttachmentRef) -> tuple[FileExtractionResult | None, tuple[str, ...]]:
        """Return a reusable stored derivation, or (None, warnings) explaining why not."""
        try:
            record = self._store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id)
        except Exception as exc:  # noqa: BLE001 - cache opcional (p. ej. sin cryptography): nunca rompe el turno
            return None, (f"Artefacto derivado previo descartado ({type(exc).__name__}); se regenera.",)
        if record is None:
            return None, ()
        reusable = record.corrected_at is not None or (
            record.phase == "ready" and record.extractor in _CACHED_SEMANTIC_EXTRACTORS
        )
        if not reusable:
            return None, ()
        status = ExtractionStatus.EXTRACTED if record.preview.strip() else ExtractionStatus.METADATA_ONLY
        return (
            FileExtractionResult(
                path=None,
                text=record.preview,
                extractor=record.extractor,
                mime_type=ref.mime_type,
                metadata={"name": ref.display_name, "size_bytes": ref.size_bytes},
                degraded_reason=record.degraded_reason or "",
                extraction_status=status.value,
                warnings=record.warnings,
            ),
            (),
        )

    def derive(
        self,
        ref: AttachmentRef,
        extraction: FileExtractionResult,
        *,
        sensitive_category: str = "",
    ) -> tuple[FileExtractionResult, tuple[str, ...]]:
        """Enrich + register without ever blocking the turn beyond ``turn_wait_seconds``.

        The local analysis runs in a daemon thread that persists its own record; if it
        does not finish within the budget the turn continues with the base extraction
        and an explicit warning, and later turns reuse the cached semantic artifact.
        """
        analyzer = self._analyzer
        runner = None
        if analyzer is not None and not sensitive_category:
            runner = self._runner_for(ref, extraction, analyzer, None)
        if runner is None:
            warning = self.register(ref, extraction)
            return extraction, (warning,) if warning else ()
        key = (ref.conversation_id, ref.attachment_id, ref.sha256)
        with _INFLIGHT_LOCK:
            if key in _INFLIGHT:
                return _with_warning(extraction, _PENDING_WARNING), ()
            _INFLIGHT.add(key)
        outcome: list[tuple[FileExtractionResult, str]] = []
        done = threading.Event()

        def _work() -> None:
            try:
                enriched = self._enrich(ref, extraction, runner)
                outcome.append((enriched, self.register(ref, enriched)))
            except Exception:  # noqa: BLE001 - hilo en segundo plano: se registra y se degrada
                LOGGER.warning("Analisis semantico local fallido para un adjunto.", exc_info=True)
                degraded = _with_warning(extraction, "Analisis semantico local no disponible.")
                outcome.append((degraded, self.register(ref, degraded)))
            finally:
                with _INFLIGHT_LOCK:
                    _INFLIGHT.discard(key)
                done.set()

        threading.Thread(target=_work, name="nexo-attachment-semantics", daemon=True).start()
        if done.wait(self._turn_wait_seconds) and outcome:
            enriched, warning = outcome[0]
            return enriched, (warning,) if warning else ()
        return _with_warning(extraction, _PENDING_WARNING), ()

    def _enrich(
        self,
        ref: AttachmentRef,
        extraction: FileExtractionResult,
        runner: tuple[int, Callable[[bytes], LocalSemanticResult]],
    ) -> FileExtractionResult:
        max_bytes, call = runner
        if ref.size_bytes > max_bytes:
            return _with_warning(extraction, "Analisis semantico local omitido: adjunto fuera del presupuesto seguro.")
        try:
            payload = self._store.read_bytes(
                ref.attachment_id, conversation_id=ref.conversation_id, max_bytes=max_bytes
            )
            result = call(payload)
        except AttachmentSemanticUnavailable as exc:
            return _with_warning(extraction, f"Analisis semantico local no disponible: {exc}")
        return _merge_semantic(extraction, result)

    def register(self, ref: AttachmentRef, extraction: FileExtractionResult) -> str:
        """Persist the derived preview with the strict contract; returns a warning on failure."""
        preview = redact_context_value(extraction.text).redacted_text
        try:
            record = AttachmentArtifactRecord.from_extraction(ref, extraction, preview=preview)
            try:
                current = self._store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id)
            except (AttachmentError, ValueError):
                current = None  # ilegible: ya se aviso en cached(); se sobrescribe con la derivacion nueva
            if current is not None and current.corrected_at is not None:
                return ""  # A late automatic derivation never replaces user-authored text.
            if current is not None and _same_derivation(current, record):
                return ""
            if current is not None:
                record = replace(record, revision=current.revision + 1)
            self._store.save_artifact_record(record, expected_revision=current.revision if current else 0)
        except Exception as exc:  # noqa: BLE001 - persistencia opcional (p. ej. sin cryptography)
            return f"Artefacto derivado no persistido ({type(exc).__name__})."
        return ""

    def _runner_for(
        self,
        ref: AttachmentRef,
        extraction: FileExtractionResult,
        analyzer: AttachmentSemanticAnalyzer,
        cancellation: threading.Event | None,
    ) -> tuple[int, Callable[[bytes], LocalSemanticResult]] | None:
        mime = ref.mime_type.casefold()
        if mime.startswith("image/"):
            return MAX_VISION_IMAGE_BYTES, lambda data: analyzer.analyze_image(
                data, mime_type=mime, cancellation=cancellation
            )
        if mime.startswith("audio/"):
            return MAX_MEDIA_BYTES, lambda data: analyzer.transcribe_audio(
                data, mime_type=mime, cancellation=cancellation
            )
        if mime.startswith("video/"):
            return MAX_MEDIA_BYTES, lambda data: analyzer.analyze_video(data, mime_type=mime, cancellation=cancellation)
        if mime == "application/pdf" and not (
            extraction.extraction_status == ExtractionStatus.EXTRACTED.value and extraction.text.strip()
        ):
            return MAX_MEDIA_BYTES, lambda data: analyzer.analyze_scanned_pdf(
                data, max_pages=MAX_PDF_OCR_PAGES, cancellation=cancellation
            )
        return None


def _same_derivation(current: AttachmentArtifactRecord, new: AttachmentArtifactRecord) -> bool:
    return (
        current.preview == new.preview
        and current.extractor == new.extractor
        and current.phase == new.phase
        and current.warnings == new.warnings
        and current.degraded_reason == new.degraded_reason
    )


def _with_warning(extraction: FileExtractionResult, warning: str) -> FileExtractionResult:
    return replace(extraction, warnings=(*extraction.warnings, warning))


def _merge_semantic(extraction: FileExtractionResult, result: LocalSemanticResult) -> FileExtractionResult:
    text = result.text.strip()
    if not text:
        return _with_warning(extraction, "Analisis semantico local sin contenido utilizable.")
    extractor = result.extractor
    rendered = text
    if extractor == "image_vision" and extraction.extractor == "image_ocr" and extraction.text.strip():
        rendered = f"{text}\n\n## Texto OCR\n{extraction.text.strip()}"
        extractor = "image_ocr_vision"
    metadata = {**extraction.metadata, **result.metadata}
    return replace(
        extraction,
        text=rendered,
        extractor=extractor,
        metadata=metadata,
        degraded_reason="",
        extraction_status=ExtractionStatus.EXTRACTED.value,
        warnings=(*extraction.warnings, *result.warnings),
    )


def local_semantic_analyzer_for(client: object) -> LocalAttachmentSemanticAnalyzer | None:
    """Build the local analyzer only on explicit opt-in and for a loopback Ollama.

    None keeps the previous metadata/OCR-only behavior (and no extra Ollama probes).
    """
    if os.environ.get(LOCAL_SEMANTICS_ENV, "").strip().casefold() not in {"1", "true", "yes", "on"}:
        return None
    if not isinstance(client, OllamaClient) or not _is_loopback(client.base_url):
        return None
    return LocalAttachmentSemanticAnalyzer(
        ollama_client=client,
        vision_model_resolver=lambda: _verified_vision_model(client),
    )


def _verified_vision_model(client: OllamaClient) -> str | None:
    try:
        for model in client.list_models():
            if "vision" in client.show_model(model).capabilities:
                return model
    except ChatClientError:
        LOGGER.info("Vision local no verificable: Ollama no respondio.")
    return None


def _is_loopback(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").casefold()
    if host in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
