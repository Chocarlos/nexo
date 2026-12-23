from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from nexo import activity
from nexo.activity import ActivityLogger
from nexo.attachment_thumbnails import (
    MAX_SOURCE_PIXELS,
    AttachmentContentTooLarge,
    AttachmentThumbnailService,
    ThumbnailUnavailableError,
    _validate_dimensions,
)
from nexo.conversation_attachments import DEFAULT_MAX_THUMBNAIL_BYTES


def test_activity_rotation_prunes_old_archives_and_survives_io_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    log_file = tmp_path / "logs" / "activity.log"
    logger = ActivityLogger(log_file)
    log_file.write_text("oversized", encoding="utf-8")

    with patch.object(activity, "ACTIVITY_LOG_MAX_BYTES", 1):
        logger.info("after rotation")

    archives = list(log_file.parent.glob("activity.log.*.old"))
    assert len(archives) == 1
    assert "after rotation" in log_file.read_text(encoding="utf-8")

    for index in range(5):
        (log_file.parent / f"activity.log.20000101_00000{index}.old").touch()
    logger._prune_archives()
    assert len(list(log_file.parent.glob("activity.log.*.old"))) == 3

    (log_file.parent / "activity.log.19990101_000000.old").touch()
    with patch.object(type(log_file), "unlink", side_effect=OSError("locked")):
        logger._prune_archives()

    with patch.object(type(log_file), "exists", side_effect=OSError("stat failed")):
        logger._rotate_if_needed()
    assert "No se pudo rotar activity.log" in caplog.text


class _ThumbnailStore:
    def __init__(self, *, mime_type: str = "image/png") -> None:
        self.ref = SimpleNamespace(mime_type=mime_type)
        self.payload = b""

    def metadata(self, attachment_id: str, *, conversation_id: str) -> SimpleNamespace:
        assert attachment_id == "att-1"
        assert conversation_id == "conversation-a"
        return self.ref

    def open_stream(self, attachment_id: str, *, conversation_id: str):
        return nullcontext(object())

    def write_thumbnail(self, attachment_id: str, payload: bytes, *, conversation_id: str, max_bytes: int) -> None:
        assert max_bytes <= DEFAULT_MAX_THUMBNAIL_BYTES
        self.payload = payload

    def read_thumbnail(self, attachment_id: str, *, conversation_id: str, max_bytes: int) -> bytes:
        return self.payload


class _FakeImage:
    def __init__(self, width: int, height: int, payload: bytes = b"png") -> None:
        self.width = width
        self.height = height
        self.size = (width, height)
        self.payload = payload

    def __enter__(self) -> _FakeImage:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def thumbnail(self, bounds: tuple[int, int]) -> None:
        self.width = min(self.width, bounds[0])
        self.height = min(self.height, bounds[1])
        self.size = (self.width, self.height)

    def convert(self, mode: str) -> _FakeImage:
        assert mode == "RGBA"
        return self

    def paste(self, source: _FakeImage, position: tuple[int, int]) -> None:
        assert position == (0, 0)

    def save(self, output, *, format: str, optimize: bool) -> None:
        assert format == "PNG"
        assert optimize is True
        output.write(self.payload)


def _image_module(source: _FakeImage, payload: bytes = b"png") -> SimpleNamespace:
    return SimpleNamespace(
        open=lambda stream: source,
        new=lambda mode, size: _FakeImage(size[0], size[1], payload),
    )


@pytest.mark.parametrize("dimensions", [(True, 1), (1.5, 1), (0, 1), (1, 513)])
def test_thumbnail_rejects_invalid_dimensions(dimensions: tuple[object, object]) -> None:
    with pytest.raises(ValueError):
        _validate_dimensions(*dimensions)  # type: ignore[arg-type]


def test_thumbnail_validates_limits_type_and_optional_dependency() -> None:
    service = AttachmentThumbnailService(_ThumbnailStore())  # type: ignore[arg-type]
    for invalid in (0, DEFAULT_MAX_THUMBNAIL_BYTES + 1):
        with pytest.raises(ValueError, match="max_bytes"):
            service.create("att-1", conversation_id="conversation-a", max_bytes=invalid)
        with pytest.raises(ValueError, match="max_bytes"):
            service.read("att-1", conversation_id="conversation-a", max_bytes=invalid)

    non_image = AttachmentThumbnailService(_ThumbnailStore(mime_type="text/plain"))  # type: ignore[arg-type]
    with pytest.raises(ThumbnailUnavailableError, match="no es una imagen"):
        non_image.create("att-1", conversation_id="conversation-a")

    with patch("nexo.attachment_thumbnails.importlib.import_module", side_effect=ImportError):
        with pytest.raises(ThumbnailUnavailableError, match="Pillow"):
            service.create("att-1", conversation_id="conversation-a")


def test_thumbnail_handles_unsafe_corrupt_oversized_and_successful_images() -> None:
    store = _ThumbnailStore()
    service = AttachmentThumbnailService(store)  # type: ignore[arg-type]

    unsafe = _FakeImage(MAX_SOURCE_PIXELS + 1, 1)
    with patch("nexo.attachment_thumbnails.importlib.import_module", return_value=_image_module(unsafe)):
        with pytest.raises(AttachmentContentTooLarge, match="pixeles"):
            service.create("att-1", conversation_id="conversation-a")

    corrupt_module = SimpleNamespace(open=Mock(side_effect=OSError("corrupt")))
    with patch("nexo.attachment_thumbnails.importlib.import_module", return_value=corrupt_module):
        with pytest.raises(ThumbnailUnavailableError, match="OSError"):
            service.create("att-1", conversation_id="conversation-a")

    source = _FakeImage(80, 40)
    with patch(
        "nexo.attachment_thumbnails.importlib.import_module",
        return_value=_image_module(source, b"too large"),
    ):
        with pytest.raises(AttachmentContentTooLarge, match="peso"):
            service.create("att-1", conversation_id="conversation-a", max_bytes=2)

    source = _FakeImage(80, 40)
    with patch(
        "nexo.attachment_thumbnails.importlib.import_module",
        return_value=_image_module(source, b"png"),
    ):
        result = service.create("att-1", conversation_id="conversation-a", max_width=32, max_height=32)
    assert (result.width, result.height, result.payload) == (32, 32, b"png")
    assert service.read("att-1", conversation_id="conversation-a") == b"png"
