"""Bounded thumbnail generation addressed only by validated attachment IDs."""

from __future__ import annotations

import importlib
import io
from dataclasses import dataclass

from nexo.conversation_attachments import (
    DEFAULT_MAX_THUMBNAIL_BYTES,
    AttachmentContentTooLarge,
    ConversationAttachmentStore,
)

MAX_THUMBNAIL_EDGE = 512
MAX_SOURCE_PIXELS = 16_000_000


class ThumbnailUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class AttachmentThumbnail:
    attachment_id: str
    conversation_id: str
    width: int
    height: int
    mime_type: str
    size_bytes: int
    payload: bytes


class AttachmentThumbnailService:
    def __init__(self, store: ConversationAttachmentStore) -> None:
        self._store = store

    def create(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_width: int = MAX_THUMBNAIL_EDGE,
        max_height: int = MAX_THUMBNAIL_EDGE,
        max_bytes: int = DEFAULT_MAX_THUMBNAIL_BYTES,
    ) -> AttachmentThumbnail:
        _validate_dimensions(max_width, max_height)
        if max_bytes <= 0 or max_bytes > DEFAULT_MAX_THUMBNAIL_BYTES:
            raise ValueError("max_bytes de miniatura fuera del contrato")
        ref = self._store.metadata(attachment_id, conversation_id=conversation_id)
        if not ref.mime_type.startswith("image/"):
            raise ThumbnailUnavailableError("El adjunto no es una imagen")
        try:
            image_module = importlib.import_module("PIL.Image")
        except ImportError as exc:
            raise ThumbnailUnavailableError("Pillow no esta disponible para generar miniaturas") from exc
        try:
            with self._store.open_stream(attachment_id, conversation_id=conversation_id) as stream:
                with image_module.open(stream) as image:
                    width = int(image.width)
                    height = int(image.height)
                    if width <= 0 or height <= 0 or width * height > MAX_SOURCE_PIXELS:
                        raise AttachmentContentTooLarge("Imagen excede el presupuesto seguro de pixeles")
                    image.thumbnail((max_width, max_height))
                    # Re-rendering pixels into a fresh image intentionally strips EXIF/GPS.
                    rendered = image_module.new("RGBA", image.size)
                    source = image.convert("RGBA")
                    rendered.paste(source, (0, 0))
                    output = io.BytesIO()
                    rendered.save(output, format="PNG", optimize=True)
        except AttachmentContentTooLarge:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise ThumbnailUnavailableError(f"No se pudo generar la miniatura ({type(exc).__name__})") from exc
        payload = output.getvalue()
        if len(payload) > max_bytes:
            raise AttachmentContentTooLarge("Miniatura generada excede el limite de peso")
        self._store.write_thumbnail(
            attachment_id,
            payload,
            conversation_id=conversation_id,
            max_bytes=max_bytes,
        )
        return AttachmentThumbnail(
            attachment_id=attachment_id,
            conversation_id=conversation_id,
            width=int(rendered.width),
            height=int(rendered.height),
            mime_type="image/png",
            size_bytes=len(payload),
            payload=payload,
        )

    def read(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_THUMBNAIL_BYTES,
    ) -> bytes:
        if max_bytes <= 0 or max_bytes > DEFAULT_MAX_THUMBNAIL_BYTES:
            raise ValueError("max_bytes de miniatura fuera del contrato")
        return self._store.read_thumbnail(
            attachment_id,
            conversation_id=conversation_id,
            max_bytes=max_bytes,
        )


def _validate_dimensions(width: int, height: int) -> None:
    if any(isinstance(value, bool) or not isinstance(value, int) for value in (width, height)):
        raise ValueError("Dimensiones de miniatura invalidas")
    if width <= 0 or height <= 0 or width > MAX_THUMBNAIL_EDGE or height > MAX_THUMBNAIL_EDGE:
        raise ValueError("Dimensiones de miniatura fuera del contrato")
