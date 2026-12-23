"""Strict durable contract for locally derived attachment previews."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from nexo.context_items import ExtractionStatus
from nexo.contracts import JsonDict
from nexo.conversation_attachments import AttachmentRef
from nexo.file_extraction import FileExtractionResult
from nexo.jobs import utc_now
from nexo.redaction import redact_sensitive_text

ATTACHMENT_ARTIFACT_SCHEMA = "nexo.attachment_artifact"
ATTACHMENT_ARTIFACT_VERSION = 1
MAX_ARTIFACT_PREVIEW_CHARS = 100_000
MAX_ARTIFACT_WARNINGS = 32
MAX_WARNING_CHARS = 2_000

_PHASES = {"ready", "partial", "unsupported", "failed", "canceled"}
_DEPTHS = {"semantic", "structural", "metadata", "unsupported"}
_SEMANTIC_EXTRACTORS = {
    "text",
    "json",
    "jsonl",
    "yaml",
    "toml",
    "xml",
    "html",
    "rtf",
    "svg",
    "tabular",
    "notebook",
    "pdf",
    "word",
    "excel",
    "powerpoint",
    "odf_text",
    "odf_sheet",
    "odf_presentation",
    "email",
    "mailbox",
    "epub",
    "sqlite",
    "hdf5",
    "parquet",
    "netcdf",
    "image_ocr",
    "image_vision",
    "image_ocr_vision",
    "pdf_ocr",
    "audio_transcription",
    "video_semantic",
}
_STRUCTURAL_EXTRACTORS = {"archive", "legacy_office_structure", "office_metadata", "geospatial_raster"}
_WINDOWS_PRIVATE_PATH_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/][^\s<>\"'`]+)")
_POSIX_PRIVATE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])/(?:Users|home|root|tmp|var|etc|private|opt)/(?:[^\s<>\"'`]+)",
    re.IGNORECASE,
)


class AttachmentArtifactConflictError(RuntimeError):
    pass


@dataclass(frozen=True)
class AttachmentArtifactRecord:
    attachment_id: str
    source_sha256: str
    phase: str
    depth: str
    extractor: str
    preview: str
    warnings: tuple[str, ...]
    mime_type: str
    size_bytes: int
    degraded_reason: str | None
    revision: int
    generated_at: str
    corrected_at: str | None = None

    @classmethod
    def from_extraction(
        cls,
        ref: AttachmentRef,
        extraction: FileExtractionResult,
        *,
        preview: str,
    ) -> AttachmentArtifactRecord:
        normalized_preview = _redact_local_paths(str(preview))[:MAX_ARTIFACT_PREVIEW_CHARS]
        status = ExtractionStatus(extraction.extraction_status)
        if status is ExtractionStatus.EXTRACTED and normalized_preview.strip():
            phase = "ready"
        elif status is ExtractionStatus.UNSUPPORTED:
            phase = "unsupported"
        elif status is ExtractionStatus.FAILED:
            phase = "failed"
        else:
            phase = "partial"
        extractor = str(extraction.extractor or "metadata")[:128]
        if phase == "unsupported":
            depth = "unsupported"
        elif extractor in _SEMANTIC_EXTRACTORS and normalized_preview.strip():
            depth = "semantic"
        elif extractor in _STRUCTURAL_EXTRACTORS and normalized_preview.strip():
            depth = "structural"
        else:
            depth = "metadata"
        record = cls(
            attachment_id=ref.attachment_id,
            source_sha256=ref.sha256,
            phase=phase,
            depth=depth,
            extractor=extractor,
            preview=normalized_preview,
            warnings=tuple(
                _redact_local_paths(redact_sensitive_text(str(value), MAX_WARNING_CHARS))
                for value in extraction.warnings[:MAX_ARTIFACT_WARNINGS]
            ),
            mime_type=ref.mime_type,
            size_bytes=ref.size_bytes,
            degraded_reason=(
                _redact_local_paths(redact_sensitive_text(extraction.degraded_reason, MAX_WARNING_CHARS))
                if extraction.degraded_reason
                else None
            ),
            revision=1,
            generated_at=utc_now(),
        )
        record.validate(ref=ref)
        return record

    def corrected(self, preview: str, *, expected_revision: int) -> AttachmentArtifactRecord:
        if expected_revision != self.revision:
            raise AttachmentArtifactConflictError("El artefacto cambio antes de guardar la correccion")
        normalized = _redact_local_paths(str(preview))
        if len(normalized) > MAX_ARTIFACT_PREVIEW_CHARS:
            raise ValueError("La correccion excede el limite de preview")
        timestamp = utc_now()
        updated = replace(
            self,
            phase="ready" if normalized.strip() else "partial",
            depth="semantic" if normalized.strip() else "metadata",
            preview=normalized,
            warnings=(*self.warnings, "Preview corregido por el usuario antes del envio.")[:MAX_ARTIFACT_WARNINGS],
            revision=self.revision + 1,
            corrected_at=timestamp,
        )
        updated.validate()
        return updated

    def to_public_dict(self) -> JsonDict:
        self.validate()
        return {
            "phase": self.phase,
            "depth": self.depth,
            "extractor": self.extractor,
            "preview": self.preview,
            "warnings": list(self.warnings),
            "provenance": {
                "source": "local",
                "mime_type": self.mime_type,
                "size_bytes": self.size_bytes,
            },
            "degraded_reason": self.degraded_reason,
            "revision": self.revision,
            "corrected_at": self.corrected_at,
        }

    def to_dict(self) -> JsonDict:
        return {
            "schema": ATTACHMENT_ARTIFACT_SCHEMA,
            "schema_version": ATTACHMENT_ARTIFACT_VERSION,
            "attachment_id": self.attachment_id,
            "source_sha256": self.source_sha256,
            "phase": self.phase,
            "depth": self.depth,
            "extractor": self.extractor,
            "preview": self.preview,
            "warnings": list(self.warnings),
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "degraded_reason": self.degraded_reason,
            "revision": self.revision,
            "generated_at": self.generated_at,
            "corrected_at": self.corrected_at,
        }

    @classmethod
    def from_dict(cls, payload: object) -> AttachmentArtifactRecord:
        expected = {
            "schema",
            "schema_version",
            "attachment_id",
            "source_sha256",
            "phase",
            "depth",
            "extractor",
            "preview",
            "warnings",
            "mime_type",
            "size_bytes",
            "degraded_reason",
            "revision",
            "generated_at",
            "corrected_at",
        }
        if not isinstance(payload, dict) or set(payload) != expected:
            raise ValueError("Contrato de artefacto de adjunto invalido")
        if (
            payload.get("schema") != ATTACHMENT_ARTIFACT_SCHEMA
            or payload.get("schema_version") != ATTACHMENT_ARTIFACT_VERSION
        ):
            raise ValueError("Schema/version de artefacto no soportado")
        warnings = payload.get("warnings")
        if not isinstance(warnings, list) or not all(isinstance(value, str) for value in warnings):
            raise ValueError("warnings de artefacto invalidos")
        raw_size_bytes = payload.get("size_bytes")
        size_bytes = raw_size_bytes if isinstance(raw_size_bytes, int) and not isinstance(raw_size_bytes, bool) else -1
        raw_revision = payload.get("revision")
        revision = raw_revision if isinstance(raw_revision, int) and not isinstance(raw_revision, bool) else -1
        record = cls(
            attachment_id=str(payload.get("attachment_id", "")),
            source_sha256=str(payload.get("source_sha256", "")),
            phase=str(payload.get("phase", "")),
            depth=str(payload.get("depth", "")),
            extractor=str(payload.get("extractor", "")),
            preview=str(payload.get("preview", "")),
            warnings=tuple(warnings),
            mime_type=str(payload.get("mime_type", "")),
            size_bytes=size_bytes,
            degraded_reason=payload.get("degraded_reason") if isinstance(payload.get("degraded_reason"), str) else None,
            revision=revision,
            generated_at=str(payload.get("generated_at", "")),
            corrected_at=payload.get("corrected_at") if isinstance(payload.get("corrected_at"), str) else None,
        )
        if payload.get("degraded_reason") is not None and not isinstance(payload.get("degraded_reason"), str):
            raise ValueError("degraded_reason de artefacto invalido")
        if payload.get("corrected_at") is not None and not isinstance(payload.get("corrected_at"), str):
            raise ValueError("corrected_at de artefacto invalido")
        record.validate()
        return record

    def validate(self, *, ref: AttachmentRef | None = None) -> None:
        if not self.attachment_id.startswith("att_") or len(self.attachment_id) != 68:
            raise ValueError("attachment_id de artefacto invalido")
        if len(self.source_sha256) != 64 or any(value not in "0123456789abcdef" for value in self.source_sha256):
            raise ValueError("source_sha256 de artefacto invalido")
        if self.phase not in _PHASES or self.depth not in _DEPTHS:
            raise ValueError("fase/profundidad de artefacto invalida")
        if not self.extractor or len(self.extractor) > 128:
            raise ValueError("extractor de artefacto invalido")
        if len(self.preview) > MAX_ARTIFACT_PREVIEW_CHARS:
            raise ValueError("preview de artefacto excede el limite")
        if self.phase == "ready" and (not self.preview.strip() or self.depth not in {"semantic", "structural"}):
            raise ValueError("Un artefacto ready requiere contenido utilizable")
        if len(self.warnings) > MAX_ARTIFACT_WARNINGS or any(len(value) > MAX_WARNING_CHARS for value in self.warnings):
            raise ValueError("warnings de artefacto exceden el limite")
        if "/" not in self.mime_type or self.size_bytes < 0 or self.revision < 1 or not self.generated_at:
            raise ValueError("metadata de artefacto invalida")
        if self.degraded_reason is not None and len(self.degraded_reason) > MAX_WARNING_CHARS:
            raise ValueError("degraded_reason de artefacto excede el limite")
        if ref is not None and (
            self.attachment_id != ref.attachment_id
            or self.source_sha256 != ref.sha256
            or self.mime_type != ref.mime_type
            or self.size_bytes != ref.size_bytes
        ):
            raise ValueError("El artefacto no corresponde al blob de origen")


def _redact_local_paths(value: str) -> str:
    rendered = _WINDOWS_PRIVATE_PATH_RE.sub("[RUTA_LOCAL_REDACTADA]", str(value))
    return _POSIX_PRIVATE_PATH_RE.sub("[RUTA_LOCAL_REDACTADA]", rendered)
