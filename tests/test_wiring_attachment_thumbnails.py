"""Cableado de attachment_thumbnails: el bridge resuelve attachment.thumbnail con AttachmentThumbnailService."""

from __future__ import annotations

import base64
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import nexo.bridge.protocol as protocol
from nexo.attachment_thumbnails import ThumbnailUnavailableError
from nexo.bridge.multiplexer import _bounded_thumbnail
from nexo.bridge.production_services import ConversationAttachmentServiceAdapter
from nexo.conversation_scope import ConversationScopeStore
from tests.test_coverage_activity_thumbnails_benchmark import _FakeImage, _image_module


def _stage(adapter: ConversationAttachmentServiceAdapter, scope, source: Path, op: str):
    return tuple(
        adapter.stage(
            scope,
            ({"source_path": str(source.resolve()), "source": "picker"},),
            operation_id=op,
            progress=lambda _value: None,
            cancel_event=threading.Event(),
        )
    )[0]


def test_bridge_thumbnail_is_generated_on_demand_by_the_service_and_then_served_from_store(tmp_path: Path) -> None:
    scope_store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = scope_store.create("miniaturas")
    source = tmp_path / "foto.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\n-cuerpo")
    adapter = ConversationAttachmentServiceAdapter(scope_store)
    ref = _stage(adapter, scope, source, "stage:thumb-1")

    module = _image_module(_FakeImage(2000, 1000), b"png-miniatura")
    with patch("nexo.attachment_thumbnails.importlib.import_module", return_value=module):
        first = dict(adapter.thumbnail(scope, ref.attachment_id, max_bytes=protocol.MAX_THUMBNAIL_BYTES))
    assert base64.b64decode(str(first["data_base64"])) == b"png-miniatura"
    assert (first["width"], first["height"]) == (512, 512)
    bounded = _bounded_thumbnail(first)
    assert bounded["mime_type"] == "image/png"

    # Segunda lectura: sin Pillow, sale del store (ya persistida por el servicio).
    with patch("nexo.attachment_thumbnails.importlib.import_module", side_effect=ImportError):
        second = dict(adapter.thumbnail(scope, ref.attachment_id, max_bytes=protocol.MAX_THUMBNAIL_BYTES))
    assert base64.b64decode(str(second["data_base64"])) == b"png-miniatura"


def test_bridge_thumbnail_fails_explicitly_without_pillow_or_for_non_images(tmp_path: Path) -> None:
    scope_store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = scope_store.create("miniaturas-b")
    image = tmp_path / "foto.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n-cuerpo")
    text = tmp_path / "nota.txt"
    text.write_text("hola", encoding="utf-8")
    adapter = ConversationAttachmentServiceAdapter(scope_store)
    image_ref = _stage(adapter, scope, image, "stage:thumb-2")
    text_ref = _stage(adapter, scope, text, "stage:thumb-3")

    with patch("nexo.attachment_thumbnails.importlib.import_module", side_effect=ImportError):
        with pytest.raises(ThumbnailUnavailableError, match="Pillow"):
            adapter.thumbnail(scope, image_ref.attachment_id, max_bytes=protocol.MAX_THUMBNAIL_BYTES)
    with pytest.raises(ThumbnailUnavailableError, match="no es una imagen"):
        adapter.thumbnail(scope, text_ref.attachment_id, max_bytes=protocol.MAX_THUMBNAIL_BYTES)


def test_bridge_thumbnail_never_uses_store_read_thumbnail_directly(tmp_path: Path) -> None:
    scope_store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = scope_store.create("miniaturas-c")
    image = tmp_path / "foto.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n-cuerpo")
    adapter = ConversationAttachmentServiceAdapter(scope_store)
    ref = _stage(adapter, scope, image, "stage:thumb-4")
    calls: list[str] = []
    with patch("nexo.bridge.production_services.AttachmentThumbnailService") as service_cls:
        service_cls.return_value.read.side_effect = lambda *a, **k: calls.append("read") or b"png"
        adapter.thumbnail(scope, ref.attachment_id, max_bytes=protocol.MAX_THUMBNAIL_BYTES)
    assert calls == ["read"]
