from __future__ import annotations

import base64
import io
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import nexo.attachment_semantics as semantics
from nexo.attachment_semantics import (
    AttachmentSemanticUnavailable,
    LocalAttachmentSemanticAnalyzer,
    LocalSemanticResult,
    _split_jpegs,
)
from nexo.file_extraction import FileExtractionCancelled
from nexo.ollama_client import OllamaClient, OllamaClientError


def test_concrete_ollama_vision_uses_bytes_and_verified_local_model(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(
            status_code=200,
            raise_for_status=lambda: None,
            json=lambda: {"message": {"content": "descripcion verificable"}},
            close=lambda: None,
        )

    monkeypatch.setattr("nexo.ollama_client.requests.post", post)
    client = OllamaClient(base_url="http://127.0.0.1:11434", model="text-only")
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=client,
        vision_model_resolver=lambda: "gemma-vision:local",
    )
    result = analyzer.analyze_image(b"image-bytes", mime_type="image/png")
    assert result.text == "descripcion verificable"
    assert result.metadata["vision_model"] == "gemma-vision:local"
    assert calls[0][0] == "http://127.0.0.1:11434/api/chat"
    payload = calls[0][1]["json"]
    assert payload["model"] == "gemma-vision:local"
    assert base64.b64decode(payload["messages"][0]["images"][0]) == b"image-bytes"
    assert payload["stream"] is False


def test_concrete_ollama_vision_maps_offline_client_to_semantic_unavailable() -> None:
    class OfflineClient:
        @staticmethod
        def chat(messages, *, model: str) -> str:
            raise OllamaClientError("connection refused")

    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=OfflineClient(),
        vision_model_resolver=lambda: "gemma-vision:local",
    )

    with pytest.raises(AttachmentSemanticUnavailable, match="vision local"):
        analyzer.analyze_image(b"image-bytes", mime_type="image/png")


def test_audio_transcription_consumes_seekable_memory_without_plaintext_path(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    class Model:
        def transcribe(self, source, **options):
            seen.append((source, options))
            return iter((SimpleNamespace(start=0.0, end=1.2, text=" prueba local "),)), SimpleNamespace(language="es")

    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    monkeypatch.setattr(analyzer, "_load_whisper_model", lambda: Model())
    monkeypatch.setattr(analyzer, "_whisper_model_path", lambda: Path("faster-whisper-small"))
    result = analyzer.transcribe_audio(b"RIFF-memory-only", mime_type="audio/wav")
    assert result.extractor == "audio_transcription"
    assert "prueba local" in result.text
    assert isinstance(seen[0][0], io.BytesIO)


def test_video_combines_transcription_and_bounded_vision_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    first = b"\xff\xd8frame-one\xff\xd9"
    second = b"\xff\xd8frame-two\xff\xd9"
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: "vision",
    )
    monkeypatch.setattr(analyzer, "_binary", lambda name: "ffmpeg")
    outputs = iter((b"RIFF-audio", first + second))
    monkeypatch.setattr(analyzer, "_run_media", lambda binary, args, payload: next(outputs))
    monkeypatch.setattr(
        analyzer,
        "transcribe_audio",
        lambda payload, **kwargs: LocalSemanticResult("voz", "audio_transcription"),
    )
    monkeypatch.setattr(
        analyzer,
        "analyze_image",
        lambda payload, **kwargs: LocalSemanticResult(payload.decode("latin1"), "image_vision"),
    )
    result = analyzer.analyze_video(b"video", mime_type="video/mp4")
    assert "voz" in result.text and "frame-one" in result.text and "frame-two" in result.text
    assert result.metadata["sampled_frames"] == 2


def test_semantic_cancellation_and_unavailable_model_are_explicit() -> None:
    cancellation = threading.Event()
    cancellation.set()
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    with pytest.raises(FileExtractionCancelled):
        analyzer.analyze_image(b"image", mime_type="image/png", cancellation=cancellation)
    with pytest.raises(AttachmentSemanticUnavailable, match="vision"):
        analyzer.analyze_image(b"image", mime_type="image/png")


def test_jpeg_splitter_is_bounded_and_ignores_incomplete_frames() -> None:
    payload = b"garbage" + b"\xff\xd8one\xff\xd9" + b"\xff\xd8two\xff\xd9" + b"\xff\xd8partial"
    assert _split_jpegs(payload, 1) == (b"\xff\xd8one\xff\xd9",)
    assert _split_jpegs(payload, 3) == (b"\xff\xd8one\xff\xd9", b"\xff\xd8two\xff\xd9")


@pytest.mark.parametrize("payload", [b"", b"x"], ids=["empty", "oversized"])
def test_image_rejects_payload_outside_safe_budget(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> None:
    if payload:
        monkeypatch.setattr(semantics, "MAX_VISION_IMAGE_BYTES", 0)
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: "vision",
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="presupuesto seguro"):
        analyzer.analyze_image(payload, mime_type="image/png")


def test_scanned_pdf_ocr_is_bounded_and_reports_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[str] = []

    class Image:
        def close(self) -> None:
            closed.append("image")

    class Page:
        def render(self, *, scale: float):
            assert scale == 2.0
            return SimpleNamespace(to_pil=Image)

        def close(self) -> None:
            closed.append("page")

    class Document:
        def __len__(self) -> int:
            return 3

        def __getitem__(self, index: int) -> Page:
            assert index < 2
            return Page()

        def close(self) -> None:
            closed.append("document")

    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda name, *args, **kwargs: SimpleNamespace(PdfDocument=lambda _: Document()),
        raising=False,
    )
    texts = iter((" pagina uno ", "pagina dos"))
    monkeypatch.setattr(semantics, "local_ocr_image", lambda image, **kwargs: next(texts))

    result = analyzer.analyze_scanned_pdf(b"%PDF", max_pages=2)

    assert result.text == "## Pagina 1\npagina uno\n\n## Pagina 2\npagina dos"
    assert result.metadata == {"pages": 3, "ocr_pages": 2}
    assert result.warnings == ("OCR limitado a 2 de 3 paginas.",)
    assert closed == ["image", "page", "image", "page", "document"]


def test_scanned_pdf_reports_missing_runtime_and_ocr_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )

    def missing_runtime(name: str, *args, **kwargs):
        raise ImportError(name)

    monkeypatch.setattr(semantics, "__import__", missing_runtime, raising=False)
    with pytest.raises(AttachmentSemanticUnavailable, match="falta PDFium"):
        analyzer.analyze_scanned_pdf(b"%PDF", max_pages=1)

    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda name, *args, **kwargs: SimpleNamespace(PdfDocument=lambda _: (_ for _ in ()).throw(RuntimeError())),
        raising=False,
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="RuntimeError"):
        analyzer.analyze_scanned_pdf(b"%PDF", max_pages=1)


def test_scanned_pdf_rejects_ocr_without_text(monkeypatch: pytest.MonkeyPatch) -> None:
    page = SimpleNamespace(
        render=lambda **kwargs: SimpleNamespace(to_pil=lambda: SimpleNamespace(close=lambda: None)),
        close=lambda: None,
    )

    class Document:
        def __len__(self) -> int:
            return 1

        def __getitem__(self, index: int):
            return page

        def close(self) -> None:
            return None

    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda name, *args, **kwargs: SimpleNamespace(PdfDocument=lambda _: Document()),
        raising=False,
    )
    monkeypatch.setattr(semantics, "local_ocr_image", lambda image, **kwargs: "")
    with pytest.raises(AttachmentSemanticUnavailable, match="sin texto reconocible"):
        analyzer.analyze_scanned_pdf(b"%PDF", max_pages=0)

    monkeypatch.setattr(
        semantics,
        "local_ocr_image",
        lambda image, **kwargs: (_ for _ in ()).throw(AttachmentSemanticUnavailable("OCR unavailable")),
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="OCR unavailable"):
        analyzer.analyze_scanned_pdf(b"%PDF", max_pages=1)


@pytest.mark.parametrize("payload", [b"", b"x"], ids=["empty", "oversized"])
def test_audio_rejects_payload_outside_safe_budget(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> None:
    if payload:
        monkeypatch.setattr(semantics, "MAX_MEDIA_BYTES", 0)
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="presupuesto seguro"):
        analyzer.transcribe_audio(payload, mime_type="audio/wav")


def test_audio_reports_empty_transcript_and_runtime_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    empty_model = SimpleNamespace(
        transcribe=lambda *args, **kwargs: (
            iter((SimpleNamespace(text="   "),)),
            SimpleNamespace(language=""),
        )
    )
    monkeypatch.setattr(analyzer, "_load_whisper_model", lambda: empty_model)
    with pytest.raises(AttachmentSemanticUnavailable, match="sin voz reconocible"):
        analyzer.transcribe_audio(b"RIFF", mime_type="audio/wav")

    failing_model = SimpleNamespace(transcribe=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError()))
    monkeypatch.setattr(analyzer, "_load_whisper_model", lambda: failing_model)
    with pytest.raises(AttachmentSemanticUnavailable, match="RuntimeError"):
        analyzer.transcribe_audio(b"RIFF", mime_type="audio/wav")


def test_video_degrades_failed_audio_and_vision_to_safe_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = b"\xff\xd8frame\xff\xd9"
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: "vision",
    )
    monkeypatch.setattr(analyzer, "_binary", lambda name: "ffmpeg")
    outputs = iter((b"RIFF-audio", frame))
    monkeypatch.setattr(analyzer, "_run_media", lambda *args: next(outputs))
    monkeypatch.setattr(
        analyzer,
        "transcribe_audio",
        lambda *args, **kwargs: (_ for _ in ()).throw(AttachmentSemanticUnavailable("sin voz")),
    )
    monkeypatch.setattr(
        analyzer,
        "analyze_image",
        lambda *args, **kwargs: (_ for _ in ()).throw(AttachmentSemanticUnavailable("sin vision")),
    )

    with pytest.raises(AttachmentSemanticUnavailable, match="sin voz; sin vision"):
        analyzer.analyze_video(b"video", mime_type="video/mp4")


def test_video_rejects_bad_budget_missing_ffmpeg_and_empty_media(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="presupuesto seguro"):
        analyzer.analyze_video(b"", mime_type="video/mp4")
    monkeypatch.setattr(analyzer, "_binary", lambda name: None)
    with pytest.raises(AttachmentSemanticUnavailable, match="FFmpeg local no esta disponible"):
        analyzer.analyze_video(b"video", mime_type="video/mp4")
    monkeypatch.setattr(analyzer, "_binary", lambda name: "ffmpeg")
    monkeypatch.setattr(analyzer, "_run_media", lambda *args: b"")
    with pytest.raises(AttachmentSemanticUnavailable, match="No hubo audio o fotogramas"):
        analyzer.analyze_video(b"video", mime_type="video/mp4")


def test_whisper_loader_is_local_cached_and_fail_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    cached = object()
    analyzer._whisper_model = cached
    assert analyzer._load_whisper_model() is cached

    analyzer._whisper_model = None
    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda *args, **kwargs: (_ for _ in ()).throw(ImportError()),
        raising=False,
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="faster-whisper"):
        analyzer._load_whisper_model()

    model_dir = tmp_path / "model"
    monkeypatch.setattr(analyzer, "_whisper_model_path", lambda: model_dir)
    monkeypatch.setattr(semantics, "__import__", lambda *args, **kwargs: SimpleNamespace(), raising=False)
    with pytest.raises(AttachmentSemanticUnavailable, match="no empaquetado"):
        analyzer._load_whisper_model()

    model_dir.mkdir()
    created: list[tuple[object, ...]] = []
    runtime = SimpleNamespace(WhisperModel=lambda *args, **kwargs: created.append((args, kwargs)) or cached)
    monkeypatch.setattr(semantics, "__import__", lambda *args, **kwargs: runtime, raising=False)
    assert analyzer._load_whisper_model() is cached
    assert created == [((str(model_dir),), {"device": "cpu", "compute_type": "int8", "local_files_only": True})]


def test_runtime_paths_and_platform_mapping_are_explicit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
        resources_root=tmp_path,
    )
    monkeypatch.setenv("NEXO_TRANSCRIPTION_MODEL_DIR", str(tmp_path / "configured"))
    assert analyzer._whisper_model_path() == (tmp_path / "configured").resolve()
    monkeypatch.delenv("NEXO_TRANSCRIPTION_MODEL_DIR")
    assert analyzer._whisper_model_path() == tmp_path / "transcription" / "faster-whisper-small"

    monkeypatch.setenv("NEXO_DESKTOP_RESOURCES", str(tmp_path / "resources"))
    assert semantics._resources_root() == (tmp_path / "resources").resolve()
    monkeypatch.delenv("NEXO_DESKTOP_RESOURCES")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "frozen"), raising=False)
    assert semantics._resources_root() == (tmp_path / "frozen").resolve()
    monkeypatch.delattr(sys, "_MEIPASS")
    assert semantics._resources_root().name == "runtime"

    monkeypatch.setattr(sys, "platform", "win32")
    assert semantics._platform_dir() == "win"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert semantics._platform_dir() == "mac"
    monkeypatch.setattr(sys, "platform", "linux")
    assert semantics._platform_dir() == "linux"


def test_binary_resolution_prefers_bundle_then_imageio_and_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
        resources_root=tmp_path,
    )
    monkeypatch.setattr(semantics, "_platform_dir", lambda: "linux")
    executable = "ffmpeg.exe" if semantics.os.name == "nt" else "ffmpeg"
    bundled = tmp_path / "media" / "linux" / executable
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"binary")
    assert analyzer._binary("ffmpeg") == str(bundled)

    bundled.unlink()
    provided = tmp_path / "imageio-ffmpeg"
    provided.write_bytes(b"binary")
    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda name, *args, **kwargs: SimpleNamespace(get_ffmpeg_exe=lambda: str(provided)),
        raising=False,
    )
    assert analyzer._binary("ffmpeg") == str(provided.resolve())

    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda *args, **kwargs: (_ for _ in ()).throw(ImportError()),
        raising=False,
    )
    monkeypatch.setattr(semantics.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert analyzer._binary("ffmpeg") == "/usr/bin/ffmpeg"
    assert analyzer._binary("ffprobe") == "/usr/bin/ffprobe"


def test_media_runner_returns_stdout_only_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = LocalAttachmentSemanticAnalyzer(
        ollama_client=SimpleNamespace(),
        vision_model_resolver=lambda: None,
    )
    monkeypatch.setattr(
        semantics.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b"converted"),
    )
    assert analyzer._run_media("ffmpeg", ["-version"], b"input") == b"converted"
    monkeypatch.setattr(
        semantics.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=b"partial"),
    )
    assert analyzer._run_media("ffmpeg", [], b"input") == b""
    monkeypatch.setattr(
        semantics.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(subprocess.TimeoutExpired("ffmpeg", 1)),
    )
    with pytest.raises(AttachmentSemanticUnavailable, match="TimeoutExpired"):
        analyzer._run_media("ffmpeg", [], b"input")


def test_local_ocr_prefers_tesseract_then_uses_bounded_rapidocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda name, *args, **kwargs: SimpleNamespace(image_to_string=lambda image, timeout: " texto local "),
        raising=False,
    )
    assert semantics.local_ocr_image(object(), timeout_seconds=0) == "texto local"

    calls: list[object] = []

    def engine(image: object) -> tuple[list[object], float]:
        return [([0, 0], " linea uno "), ([0, 0], ""), "invalido"], 0.1

    def import_fallback(name: str, *args, **kwargs):
        if name == "pytesseract":
            raise ImportError(name)
        if name == "numpy":
            return SimpleNamespace(asarray=lambda image: calls.append(image) or image)
        return SimpleNamespace(RapidOCR=lambda: engine)

    image = SimpleNamespace(convert=lambda mode: f"converted-{mode}")
    monkeypatch.setattr(semantics, "__import__", import_fallback, raising=False)
    monkeypatch.setattr(semantics, "_RAPID_OCR_ENGINE", None)
    assert semantics.local_ocr_image(image, timeout_seconds=1) == "linea uno"
    assert calls == ["converted-RGB"]


def test_local_ocr_returns_empty_for_unavailable_or_invalid_rapidocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        semantics,
        "__import__",
        lambda *args, **kwargs: (_ for _ in ()).throw(ImportError()),
        raising=False,
    )
    assert semantics.local_ocr_image(object(), timeout_seconds=1) == ""

    def engine(image: object) -> tuple[dict[str, str], float]:
        return {"unexpected": "shape"}, 0.1

    def import_invalid(name: str, *args, **kwargs):
        if name == "pytesseract":
            raise ImportError(name)
        if name == "numpy":
            return SimpleNamespace(asarray=lambda image: image)
        return SimpleNamespace(RapidOCR=lambda: engine)

    monkeypatch.setattr(semantics, "__import__", import_invalid, raising=False)
    monkeypatch.setattr(semantics, "_RAPID_OCR_ENGINE", None)
    assert semantics.local_ocr_image(object(), timeout_seconds=1) == ""
