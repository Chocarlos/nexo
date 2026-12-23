"""Local semantic analyzers for images, scanned PDFs, audio and video.

The adapters only accept bytes and never materialise plaintext attachment paths.
Optional runtimes fail with an explicit, user-facing reason; callers can then
publish metadata/structural depth without claiming semantic extraction.
"""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast

from nexo.ollama_client import ChatClientError

MAX_VISION_IMAGE_BYTES = 32 * 1024 * 1024
MAX_MEDIA_BYTES = 256 * 1024 * 1024
MAX_VIDEO_FRAMES = 4
MAX_PDF_OCR_PAGES = 32
_RAPID_OCR_LOCK = threading.Lock()
_RAPID_OCR_ENGINE: object | None = None


class AttachmentSemanticUnavailable(RuntimeError):
    """A safe local semantic runtime/model is not installed or configured."""


class VisionClient(Protocol):
    """Contrato multimodal real de OllamaClient: imagenes base64 en chat."""

    def chat(self, messages: list[dict[str, Any]], *, model: str) -> str: ...


class _WhisperModel(Protocol):
    def transcribe(
        self,
        audio: object,
        *,
        vad_filter: bool,
        beam_size: int,
    ) -> tuple[Iterable[object], object]: ...


@dataclass(frozen=True)
class LocalSemanticResult:
    text: str
    extractor: str
    metadata: dict[str, object] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


class AttachmentSemanticAnalyzer(Protocol):
    def analyze_image(
        self,
        payload: bytes,
        *,
        mime_type: str,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult: ...

    def analyze_scanned_pdf(
        self,
        payload: bytes,
        *,
        max_pages: int,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult: ...

    def transcribe_audio(
        self,
        payload: bytes,
        *,
        mime_type: str,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult: ...

    def analyze_video(
        self,
        payload: bytes,
        *,
        mime_type: str,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult: ...


VisionModelResolver = Callable[[], str | None]


class LocalAttachmentSemanticAnalyzer:
    """Concrete local-only OCR, Ollama vision, transcription and video adapter."""

    def __init__(
        self,
        *,
        ollama_client: VisionClient,
        vision_model_resolver: VisionModelResolver,
        resources_root: Path | None = None,
        media_timeout_seconds: int = 120,
    ) -> None:
        self._ollama = ollama_client
        self._vision_model_resolver = vision_model_resolver
        self._resources_root = resources_root or _resources_root()
        self._media_timeout_seconds = max(10, int(media_timeout_seconds))
        self._whisper_lock = threading.Lock()
        self._whisper_model: object | None = None

    def analyze_image(
        self,
        payload: bytes,
        *,
        mime_type: str,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult:
        _check_cancelled(cancellation)
        raw = bytes(payload)
        if not raw or len(raw) > MAX_VISION_IMAGE_BYTES:
            raise AttachmentSemanticUnavailable("Imagen fuera del presupuesto seguro de vision local.")
        model = self._vision_model_resolver()
        if not model:
            raise AttachmentSemanticUnavailable("No hay un modelo Ollama local con vision verificada.")
        try:
            description = self._ollama.chat(
                [
                    {
                        "role": "user",
                        "images": [base64.b64encode(raw).decode("ascii")],
                        "content": (
                            "Describe esta imagen con precision para usarla como contexto. "
                            "Transcribe texto visible, identifica tablas/diagramas y separa observaciones de incertidumbre."
                        ),
                    }
                ],
                model=model,
            )
        except ChatClientError as exc:
            raise AttachmentSemanticUnavailable(
                "El analisis de vision local no esta disponible en este momento."
            ) from exc
        _check_cancelled(cancellation)
        return LocalSemanticResult(
            text=description,
            extractor="image_vision",
            metadata={"vision_model": model, "vision_provider": "ollama", "input_mime": mime_type},
            warnings=("Analisis visual generado por un modelo Ollama local; conviene revisar la vista previa.",),
        )

    def analyze_scanned_pdf(
        self,
        payload: bytes,
        *,
        max_pages: int,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult:
        try:
            pdfium = __import__("pypdfium2")
        except ImportError as exc:
            raise AttachmentSemanticUnavailable(
                "OCR de PDF escaneado no disponible: falta PDFium/Pillow local."
            ) from exc
        try:
            document = pdfium.PdfDocument(bytes(payload))
            page_count = len(document)
            parts: list[str] = []
            pages_used = min(page_count, max(1, min(max_pages, MAX_PDF_OCR_PAGES)))
            for index in range(pages_used):
                _check_cancelled(cancellation)
                page = document[index]
                bitmap = page.render(scale=2.0)
                image = bitmap.to_pil()
                text = local_ocr_image(image, timeout_seconds=20).strip()
                if text:
                    parts.append(f"## Pagina {index + 1}\n{text}")
                image.close()
                page.close()
            document.close()
        except AttachmentSemanticUnavailable:
            raise
        except Exception as exc:
            raise AttachmentSemanticUnavailable(f"OCR local del PDF fallo ({type(exc).__name__}).") from exc
        if not parts:
            raise AttachmentSemanticUnavailable("OCR local completo sin texto reconocible en el PDF.")
        warnings = ()
        if page_count > pages_used:
            warnings = (f"OCR limitado a {pages_used} de {page_count} paginas.",)
        return LocalSemanticResult(
            text="\n\n".join(parts),
            extractor="pdf_ocr",
            metadata={"pages": page_count, "ocr_pages": pages_used},
            warnings=warnings,
        )

    def transcribe_audio(
        self,
        payload: bytes,
        *,
        mime_type: str,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult:
        _check_cancelled(cancellation)
        raw = bytes(payload)
        if not raw or len(raw) > MAX_MEDIA_BYTES:
            raise AttachmentSemanticUnavailable("Audio fuera del presupuesto seguro de transcripcion local.")
        model = cast(_WhisperModel, self._load_whisper_model())
        try:
            segments, info = model.transcribe(io.BytesIO(raw), vad_filter=True, beam_size=3)
            parts = []
            for segment in segments:
                _check_cancelled(cancellation)
                rendered = str(getattr(segment, "text", "") or "").strip()
                if rendered:
                    start = float(getattr(segment, "start", 0.0) or 0.0)
                    end = float(getattr(segment, "end", start) or start)
                    parts.append(f"[{start:.1f}-{end:.1f}] {rendered}")
        except Exception as exc:
            raise AttachmentSemanticUnavailable(f"Transcripcion local fallo ({type(exc).__name__}).") from exc
        if not parts:
            raise AttachmentSemanticUnavailable("Transcripcion local completa sin voz reconocible.")
        language = str(getattr(info, "language", "") or "")
        return LocalSemanticResult(
            text="\n".join(parts),
            extractor="audio_transcription",
            metadata={
                "transcription_model": self._whisper_model_path().name,
                "language": language,
                "input_mime": mime_type,
            },
            warnings=("Transcripcion local automatica; revisa nombres propios y marcas de tiempo.",),
        )

    def analyze_video(
        self,
        payload: bytes,
        *,
        mime_type: str,
        cancellation: threading.Event | None = None,
    ) -> LocalSemanticResult:
        raw = bytes(payload)
        if not raw or len(raw) > MAX_MEDIA_BYTES:
            raise AttachmentSemanticUnavailable("Video fuera del presupuesto seguro de analisis local.")
        ffmpeg = self._binary("ffmpeg")
        if ffmpeg is None:
            raise AttachmentSemanticUnavailable("FFmpeg local no esta disponible para analizar video.")
        _check_cancelled(cancellation)
        warnings: list[str] = []
        sections: list[str] = []
        metadata: dict[str, object] = {"input_mime": mime_type}

        audio = self._run_media(
            ffmpeg,
            ["-v", "error", "-i", "pipe:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1"],
            raw,
        )
        if audio:
            try:
                transcript = self.transcribe_audio(audio, mime_type="audio/wav", cancellation=cancellation)
                sections.append("## Transcripcion de audio\n" + transcript.text)
                metadata.update(transcript.metadata)
                warnings.extend(transcript.warnings)
            except AttachmentSemanticUnavailable as exc:
                warnings.append(str(exc))

        frame_bytes = self._run_media(
            ffmpeg,
            [
                "-v",
                "error",
                "-i",
                "pipe:0",
                "-vf",
                "fps=1/30,scale='min(1024,iw)':-2",
                "-frames:v",
                str(MAX_VIDEO_FRAMES),
                "-c:v",
                "mjpeg",
                "-q:v",
                "5",
                "-f",
                "image2pipe",
                "pipe:1",
            ],
            raw,
        )
        frames = _split_jpegs(frame_bytes, MAX_VIDEO_FRAMES)
        visual_parts = []
        for index, frame in enumerate(frames):
            _check_cancelled(cancellation)
            try:
                visual = self.analyze_image(frame, mime_type="image/jpeg", cancellation=cancellation)
            except AttachmentSemanticUnavailable as exc:
                warnings.append(str(exc))
                break
            visual_parts.append(f"### Fotograma {index + 1}\n{visual.text}")
            metadata.update(visual.metadata)
        if visual_parts:
            sections.append("## Muestreo visual\n" + "\n\n".join(visual_parts))
        metadata["sampled_frames"] = len(visual_parts)
        if not sections:
            reason = "; ".join(dict.fromkeys(warnings)) or "No hubo audio o fotogramas analizables."
            raise AttachmentSemanticUnavailable(reason)
        return LocalSemanticResult(
            text="\n\n".join(sections),
            extractor="video_semantic",
            metadata=metadata,
            warnings=tuple(dict.fromkeys(warnings)),
        )

    def _load_whisper_model(self):
        with self._whisper_lock:
            if self._whisper_model is not None:
                return self._whisper_model
            try:
                faster_whisper = __import__("faster_whisper", fromlist=["WhisperModel"])
            except ImportError as exc:
                raise AttachmentSemanticUnavailable("Runtime faster-whisper local no instalado.") from exc
            model_path = self._whisper_model_path()
            if not model_path.is_dir():
                raise AttachmentSemanticUnavailable(
                    "Modelo de transcripcion local no empaquetado/configurado; no se descarga automaticamente."
                )
            self._whisper_model = faster_whisper.WhisperModel(
                str(model_path),
                device="cpu",
                compute_type="int8",
                local_files_only=True,
            )
            return self._whisper_model

    def _whisper_model_path(self) -> Path:
        configured = os.getenv("NEXO_TRANSCRIPTION_MODEL_DIR", "").strip()
        if configured:
            return Path(configured).expanduser().resolve()
        return self._resources_root / "transcription" / "faster-whisper-small"

    def _binary(self, name: str) -> str | None:
        executable = f"{name}.exe" if os.name == "nt" else name
        bundled = self._resources_root / "media" / _platform_dir() / executable
        if bundled.is_file():
            return str(bundled)
        if name == "ffmpeg":
            try:
                imageio_ffmpeg = __import__("imageio_ffmpeg")
                provided = Path(str(imageio_ffmpeg.get_ffmpeg_exe())).resolve()
                if provided.is_file():
                    return str(provided)
            except (ImportError, OSError, RuntimeError, ValueError):
                pass
        return shutil.which(name)

    def _run_media(self, binary: str, arguments: list[str], payload: bytes) -> bytes:
        try:
            completed = subprocess.run(
                [binary, *arguments],
                input=payload,
                capture_output=True,
                check=False,
                timeout=self._media_timeout_seconds,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AttachmentSemanticUnavailable(f"FFmpeg local fallo ({type(exc).__name__}).") from exc
        return completed.stdout if completed.returncode == 0 else b""


def _resources_root() -> Path:
    configured = os.getenv("NEXO_DESKTOP_RESOURCES", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    frozen_root = getattr(sys, "_MEIPASS", "")
    if frozen_root:
        return Path(str(frozen_root)).resolve()
    return Path(__file__).resolve().parents[1] / "desktop" / "resources" / "runtime"


def _platform_dir() -> str:
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "mac"
    return "linux"


def _check_cancelled(cancellation: threading.Event | None) -> None:
    if cancellation is not None and cancellation.is_set():
        from nexo.file_extraction import FileExtractionCancelled

        raise FileExtractionCancelled("Extraccion semantica cancelada")


def _split_jpegs(payload: bytes, limit: int) -> tuple[bytes, ...]:
    frames: list[bytes] = []
    cursor = 0
    while len(frames) < limit:
        start = payload.find(b"\xff\xd8", cursor)
        if start < 0:
            break
        end = payload.find(b"\xff\xd9", start + 2)
        if end < 0:
            break
        frames.append(payload[start : end + 2])
        cursor = end + 2
    return tuple(frames)


def local_ocr_image(image: object, *, timeout_seconds: int) -> str:
    """OCR a PIL-compatible image using Tesseract or bundled RapidOCR."""

    try:
        pytesseract = __import__("pytesseract")
        rendered = str(pytesseract.image_to_string(image, timeout=max(1, timeout_seconds)) or "").strip()
        if rendered:
            return rendered
    except (ImportError, OSError, RuntimeError, TypeError):
        pass
    try:
        numpy = __import__("numpy")
        rapidocr = __import__("rapidocr_onnxruntime", fromlist=["RapidOCR"])
        global _RAPID_OCR_ENGINE
        with _RAPID_OCR_LOCK:
            if _RAPID_OCR_ENGINE is None:
                _RAPID_OCR_ENGINE = rapidocr.RapidOCR()
            engine = cast(Callable[[object], tuple[object, object]], _RAPID_OCR_ENGINE)
        convert = getattr(image, "convert", None)
        converted = convert("RGB") if callable(convert) else image
        result, _elapsed = engine(numpy.asarray(converted))
    except (ImportError, OSError, RuntimeError, TypeError, ValueError, AttributeError):
        return ""
    if not isinstance(result, list):
        return ""
    lines = []
    for item in result:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1]).strip():
            lines.append(str(item[1]).strip())
    return "\n".join(lines)
