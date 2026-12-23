"""Attachment metadata and validation for staging and stored references."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from nexo.attachment_source_policy import AttachmentSource
from nexo.context_items import ExtractionStatus
from nexo.redaction import redact_sensitive_text

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_ATTACHMENT_ID_RE = re.compile(r"^att_[0-9a-f]{64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MIME_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


@dataclass(frozen=True)
class AttachmentStageProgress:
    operation_id: str
    conversation_id: str
    display_name: str
    bytes_copied: int
    total_bytes: int
    batch_bytes_copied: int
    item_index: int = 0
    item_count: int = 1


@dataclass(frozen=True)
class AttachmentStageBatchResult:
    """Atomic batch result with ordered refs and explicit provenance."""

    operation_id: str
    refs: tuple[AttachmentRef, ...]
    created_refs: tuple[AttachmentRef, ...]
    preexisting_refs: tuple[AttachmentRef, ...]


@dataclass(frozen=True)
class AttachmentRef:
    attachment_id: str
    conversation_id: str
    display_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    source: str
    extraction_status: str
    created_at: str

    def __post_init__(self) -> None:
        string_fields = {
            "attachment_id": self.attachment_id,
            "conversation_id": self.conversation_id,
            "display_name": self.display_name,
            "mime_type": self.mime_type,
            "sha256": self.sha256,
            "source": self.source,
            "extraction_status": self.extraction_status,
            "created_at": self.created_at,
        }
        if any(not isinstance(value, str) for value in string_fields.values()):
            raise ValueError("Los campos textuales de AttachmentRef deben ser strings")
        _validate_attachment_id(self.attachment_id)
        _validate_conversation_id(self.conversation_id)
        _validate_display_name(self.display_name)
        if not _MIME_RE.fullmatch(self.mime_type):
            raise ValueError("mime_type invalido")
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int) or self.size_bytes < 0:
            raise ValueError("size_bytes debe ser un entero no negativo")
        if not _SHA256_RE.fullmatch(self.sha256):
            raise ValueError("sha256 invalido")
        try:
            AttachmentSource(self.source)
        except ValueError as exc:
            raise ValueError("source invalido") from exc
        if self.extraction_status not in {item.value for item in ExtractionStatus}:
            raise ValueError("extraction_status invalido")
        _validate_created_at(self.created_at)

    def to_dict(self) -> dict[str, object]:
        return {
            "attachment_id": self.attachment_id,
            "conversation_id": self.conversation_id,
            "display_name": self.display_name,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "source": self.source,
            "extraction_status": self.extraction_status,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: object) -> AttachmentRef:
        if not isinstance(payload, dict):
            raise ValueError("AttachmentRef requiere un objeto JSON")
        required = {
            "attachment_id",
            "conversation_id",
            "display_name",
            "mime_type",
            "size_bytes",
            "sha256",
            "source",
            "extraction_status",
            "created_at",
        }
        if not all(isinstance(key, str) for key in payload):
            raise ValueError("AttachmentRef solo admite claves textuales")
        keys = set(payload)
        if keys != required:
            missing = sorted(required - keys)
            unexpected = sorted(keys - required)
            raise ValueError(f"AttachmentRef invalido; faltan={missing}, sobran={unexpected}")
        size = payload["size_bytes"]
        if isinstance(size, bool) or not isinstance(size, int):
            raise ValueError("size_bytes debe ser un entero")
        for key in required - {"size_bytes"}:
            if not isinstance(payload[key], str):
                raise ValueError(f"{key} debe ser un string")
        return cls(
            attachment_id=payload["attachment_id"],
            conversation_id=payload["conversation_id"],
            display_name=payload["display_name"],
            mime_type=payload["mime_type"],
            size_bytes=size,
            sha256=payload["sha256"],
            source=payload["source"],
            extraction_status=payload["extraction_status"],
            created_at=payload["created_at"],
        )


def _validate_conversation_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("conversation_id debe ser un string")
    normalized = value.strip()
    if normalized != value or not _CONVERSATION_ID_RE.fullmatch(normalized):
        raise ValueError("conversation_id invalido")
    return normalized


def _validate_operation_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("operation_id debe ser un string")
    normalized = value.strip()
    if normalized != value or not _OPERATION_ID_RE.fullmatch(normalized):
        raise ValueError("operation_id invalido")
    return normalized


def _validate_attachment_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("attachment_id debe ser un string")
    normalized = value.strip()
    if normalized != value or not _ATTACHMENT_ID_RE.fullmatch(normalized):
        raise ValueError("attachment_id invalido")
    return normalized


def _validate_display_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("display_name debe ser un string")
    rendered = value
    if not rendered or rendered != rendered.strip() or rendered in {".", ".."} or len(rendered) > 255:
        raise ValueError("display_name invalido")
    if any(ord(char) < 32 for char in rendered) or "/" in rendered or "\\" in rendered:
        raise ValueError("display_name debe ser un nombre, no una ruta")
    return rendered


def _is_reserved_device_name(name: str) -> bool:
    device = name.split(".", 1)[0].upper().rstrip(" .")
    return device in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", device) is not None


def _normalize_display_name(value: str) -> str:
    """Nombre explicito del caller: se rechaza si no es portable (ADS, dispositivos DOS)."""
    rendered = _validate_display_name(redact_sensitive_text(str(value or "").strip()))
    if ":" in rendered or rendered.endswith((".", " ")):
        raise ValueError("display_name contiene un nombre no portable")
    if _is_reserved_device_name(rendered):
        raise ValueError("display_name usa un dispositivo reservado")
    return rendered


def _portable_display_name(value: str) -> str:
    """Nombre tomado del archivo real: se sanea en vez de rechazar un adjunto legitimo."""
    rendered = redact_sensitive_text(str(value or "").strip()).replace(":", "_").rstrip(" .")
    if _is_reserved_device_name(rendered):
        rendered = f"_{rendered}"
    return _validate_display_name(rendered or "adjunto")


def _normalize_mime_type(value: str | None) -> str:
    rendered = str(value or "application/octet-stream").strip().lower()
    if not _MIME_RE.fullmatch(rendered):
        raise ValueError("mime_type invalido")
    return rendered


def _validate_created_at(value: str) -> None:
    rendered = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(rendered.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("created_at invalido") from exc
    if parsed.tzinfo is None:
        raise ValueError("created_at debe incluir zona horaria")
