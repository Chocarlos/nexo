from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from nexo.conversation_attachments import ConversationAttachmentStore, ConversationDirectoryPort
from nexo.llm_providers.base import (
    AttachmentDeliveryMetadata,
    AttachmentDeliveryStream,
    NonFallbackProviderError,
)


class ConversationAttachmentContentSource(Protocol):
    """Structural subset of Front 3 consumed by the delivery adapter."""

    def metadata(self, attachment_id: str, *, conversation_id: str) -> object: ...

    def read_bytes(self, attachment_id: str, *, conversation_id: str, max_bytes: int) -> bytes: ...

    def iter_bytes(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int,
    ) -> Iterator[bytes]: ...


class ConversationAttachmentDeliveryAdapter:
    """Narrow Front 3 -> provider adapter with ownership and TOCTOU checks.

    ``AttachmentRef`` remains owned by Front 3. This adapter never recreates or
    persists that domain object; it only takes a delivery snapshot and validates
    the byte stream against it before exposing a provider-facing lease.
    """

    def __init__(
        self,
        source: ConversationAttachmentContentSource,
        *,
        spool_limit_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self._source = source
        self._spool_limit_bytes = max(64 * 1024, int(spool_limit_bytes))

    def describe(
        self,
        *,
        attachment_id: str,
        conversation_id: str,
    ) -> AttachmentDeliveryMetadata:
        normalized_attachment = _required_id(attachment_id, "attachment_id")
        normalized_conversation = _required_id(conversation_id, "conversation_id")
        reference = self._source.metadata(normalized_attachment, conversation_id=normalized_conversation)
        _assert_reference_identity(reference, normalized_attachment, normalized_conversation)
        media_type = _reference_media_type(reference)
        return AttachmentDeliveryMetadata(
            sha256=_required_text(reference, "sha256").lower(),
            size_bytes=_reference_size(reference),
            media_type=media_type,
            display_name=_reference_display_name(reference, media_type),
        )

    @contextmanager
    def open_stream(
        self,
        *,
        attachment_id: str,
        conversation_id: str,
        expected: AttachmentDeliveryMetadata,
    ) -> Iterator[AttachmentDeliveryStream]:
        current = self.describe(attachment_id=attachment_id, conversation_id=conversation_id)
        _assert_unchanged(expected, current)
        digest = hashlib.sha256()
        size_bytes = 0
        with tempfile.SpooledTemporaryFile(max_size=self._spool_limit_bytes, mode="w+b") as stream:
            for chunk in self._source.iter_bytes(
                attachment_id,
                conversation_id=conversation_id,
                max_bytes=expected.size_bytes,
            ):
                if not isinstance(chunk, bytes):
                    raise NonFallbackProviderError("Front 3 devolvio un chunk de adjunto invalido.")
                size_bytes += len(chunk)
                if size_bytes > expected.size_bytes:
                    raise NonFallbackProviderError("El adjunto cambio de tamano antes del delivery.")
                digest.update(chunk)
                stream.write(chunk)
            if size_bytes != expected.size_bytes or digest.hexdigest() != expected.sha256.lower():
                raise NonFallbackProviderError("El adjunto cambio de sha256 o tamano antes del delivery.")
            final = self.describe(attachment_id=attachment_id, conversation_id=conversation_id)
            _assert_unchanged(expected, final)
            stream.seek(0)
            yield AttachmentDeliveryStream(
                sha256=expected.sha256,
                size_bytes=expected.size_bytes,
                media_type=expected.media_type,
                display_name=expected.display_name,
                stream=stream,
            )


class ScopedConversationAttachmentSource:
    """Resuelve el store F3 de cada conversacion via el scope store confiable.

    El engine es por conversacion pero el puerto de entrega recibe ``conversation_id``
    en cada llamada; este origen liga siempre a una conversacion existente (nunca
    recrea su root) y deja la validacion de propiedad al store.
    """

    def __init__(self, scope_store: ConversationDirectoryPort) -> None:
        self._scope_store = scope_store

    def _store(self, conversation_id: str) -> ConversationAttachmentStore:
        return ConversationAttachmentStore.for_existing_scope(self._scope_store, conversation_id)

    def metadata(self, attachment_id: str, *, conversation_id: str) -> object:
        return self._store(conversation_id).metadata(attachment_id, conversation_id=conversation_id)

    def read_bytes(self, attachment_id: str, *, conversation_id: str, max_bytes: int) -> bytes:
        return self._store(conversation_id).read_bytes(
            attachment_id, conversation_id=conversation_id, max_bytes=max_bytes
        )

    def iter_bytes(self, attachment_id: str, *, conversation_id: str, max_bytes: int) -> Iterator[bytes]:
        return self._store(conversation_id).iter_bytes(
            attachment_id, conversation_id=conversation_id, max_bytes=max_bytes
        )


def build_attachment_delivery_port(
    scope_store: ConversationDirectoryPort | None,
) -> ConversationAttachmentDeliveryAdapter | None:
    """Puerto de entrega a proveedor para el engine; None si no hay conversacion persistente.

    Conectar este puerto NO autoriza egress: cada proveedor cloud sigue exigiendo un
    ``EgressDecisionPort`` explicito (opt-in) antes de subir un solo byte.
    """
    if scope_store is None:
        return None
    return ConversationAttachmentDeliveryAdapter(ScopedConversationAttachmentSource(scope_store))


def _assert_reference_identity(reference: object, attachment_id: str, conversation_id: str) -> None:
    if _required_text(reference, "attachment_id") != attachment_id:
        raise NonFallbackProviderError("Front 3 devolvio un AttachmentRef de otro adjunto.")
    if _required_text(reference, "conversation_id") != conversation_id:
        raise NonFallbackProviderError("Front 3 devolvio un AttachmentRef de otra conversacion.")


def _assert_unchanged(expected: AttachmentDeliveryMetadata, actual: AttachmentDeliveryMetadata) -> None:
    if (
        expected.sha256.lower() != actual.sha256.lower()
        or expected.size_bytes != actual.size_bytes
        or expected.media_type.lower() != actual.media_type.lower()
        or expected.display_name != actual.display_name
    ):
        raise NonFallbackProviderError("El AttachmentRef cambio despues de autorizarse (TOCTOU).")


def _required_id(value: str, field: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field} es obligatorio.")
    return normalized


def _required_text(reference: object, field: str) -> str:
    value = str(getattr(reference, field, "") or "").strip()
    if not value:
        raise NonFallbackProviderError(f"AttachmentRef no contiene {field} autoritativo.")
    return value


def _reference_size(reference: object) -> int:
    value = getattr(reference, "size_bytes", None)
    if isinstance(value, bool) or not isinstance(value, int):
        raise NonFallbackProviderError("AttachmentRef no contiene size_bytes autoritativo.")
    if value < 0:
        raise NonFallbackProviderError("AttachmentRef contiene size_bytes invalido.")
    return value


def _reference_media_type(reference: object) -> str:
    # Front 3 names the field ``mime_type``; ``media_type`` remains accepted so
    # the adapter can be tested independently without importing its domain type.
    value = str(getattr(reference, "mime_type", "") or getattr(reference, "media_type", "") or "").strip()
    if not value:
        raise NonFallbackProviderError("AttachmentRef no contiene MIME autoritativo.")
    return value


def _reference_display_name(reference: object, media_type: str) -> str:
    value = str(
        getattr(reference, "display_name", "")
        or getattr(reference, "filename", "")
        or _generic_display_name(media_type)
    ).strip()
    if not value or "/" in value or "\\" in value:
        raise NonFallbackProviderError("AttachmentRef contiene display_name inseguro.")
    return value


def _generic_display_name(media_type: str) -> str:
    suffix = {
        "application/pdf": "pdf",
        "image/gif": "gif",
        "image/jpeg": "jpg",
        "image/png": "png",
        "image/webp": "webp",
    }.get(media_type.lower(), "bin")
    return f"attachment.{suffix}"
