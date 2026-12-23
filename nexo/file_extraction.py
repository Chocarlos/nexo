from __future__ import annotations

import importlib
import io
import mimetypes
import struct
import threading
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree

from nexo.context_items import ExtractionStatus
from nexo.project_context import IMPORTANT_FILES, TEXT_EXTENSIONS
from nexo.risk_policy import ProjectRiskPolicy

# Guarda de conteo para total_lines en lecturas por rango o truncadas: contar
# mas alla de este piso no aporta al modelo y si cuesta IO sin acotar.
_MAX_COUNTED_LINES = 1_000_000


def _validate_line_range(start_line: int | None, end_line: int | None) -> None:
    """Rango 1-based inclusivo: se pide completo o no se pide."""
    if start_line is None and end_line is None:
        return
    if start_line is None or end_line is None:
        raise ValueError("start_line y end_line se requieren juntos")
    for name, value in (("start_line", start_line), ("end_line", end_line)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} debe ser entero")
        if value < 1:
            raise ValueError(f"{name} debe ser >= 1")
    if end_line < start_line:
        raise ValueError("end_line debe ser >= start_line")


@dataclass(frozen=True)
class FileExtractionLimits:
    max_chars: int = 200_000
    max_complex_file_bytes: int = 128 * 1024 * 1024
    max_pdf_pages: int = 64
    max_office_members: int = 2_048
    max_office_uncompressed_bytes: int = 32 * 1024 * 1024
    max_xml_member_bytes: int = 4 * 1024 * 1024
    max_image_pixels: int = 16_000_000
    ocr_timeout_seconds: int = 10


@dataclass(frozen=True)
class FileExtractionProgress:
    phase: str
    completed: int
    total: int


@dataclass(frozen=True)
class FileExtractionResult:
    path: Path | None
    text: str
    extractor: str
    mime_type: str
    metadata: dict[str, object] = field(default_factory=dict)
    degraded_reason: str = ""
    sensitive_category: str = ""
    extraction_status: str = ExtractionStatus.EXTRACTED.value
    warnings: tuple[str, ...] = ()
    # Ventana de lineas (solo ruta de texto; 1-based inclusivo). total_lines
    # se informa al truncar o al leer por rango para poder paginar.
    start_line: int | None = None
    end_line: int | None = None
    total_lines: int | None = None
    line_range_unsupported: bool = False

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reason)


@dataclass(frozen=True)
class PathFileExtractionResult(FileExtractionResult):
    """Result of path-based compatibility extraction with a proven path."""

    path: Path


class FileExtractionCancelled(RuntimeError):
    pass


ExtractionProgressCallback = Callable[[FileExtractionProgress], None]


class FileExtractionRegistry:
    """Format-aware, local-only extractor with explicit fidelity/status."""

    def __init__(self, *, extra_manager: object | None = None) -> None:
        self._extra_manager = extra_manager

    def extract(
        self,
        path: Path,
        *,
        max_chars: int,
        start_line: int | None = None,
        end_line: int | None = None,
        limits: FileExtractionLimits | None = None,
        cancellation: threading.Event | None = None,
        progress_callback: ExtractionProgressCallback | None = None,
    ) -> PathFileExtractionResult:
        _validate_line_range(start_line, end_line)
        target = path.resolve(strict=True)
        if not target.is_file():
            raise FileNotFoundError(f"No existe el archivo: {target}")
        mime_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        with target.open("rb") as handle:
            result = self.extract_stream(
                handle,
                display_name=target.name,
                mime_type=mime_type,
                size_bytes=target.stat().st_size,
                max_chars=max_chars,
                sensitive_category=_sensitive_category(target),
                limits=limits,
                cancellation=cancellation,
                progress_callback=progress_callback,
                start_line=start_line,
                end_line=end_line,
            )
        return PathFileExtractionResult(
            path=target,
            text=result.text,
            extractor=result.extractor,
            mime_type=result.mime_type,
            metadata=result.metadata,
            degraded_reason=result.degraded_reason,
            sensitive_category=result.sensitive_category,
            extraction_status=result.extraction_status,
            warnings=result.warnings,
            start_line=result.start_line,
            end_line=result.end_line,
            total_lines=result.total_lines,
            line_range_unsupported=result.line_range_unsupported,
        )

    def extract_stream(
        self,
        stream: BinaryIO,
        *,
        display_name: str,
        mime_type: str,
        size_bytes: int,
        max_chars: int,
        sensitive_category: str = "",
        limits: FileExtractionLimits | None = None,
        cancellation: threading.Event | None = None,
        progress_callback: ExtractionProgressCallback | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> FileExtractionResult:
        """Wrapper del dispatch de formatos: la ventana de lineas solo aplica
        a la ruta de texto; el resto ignora el rango y se marca
        ``line_range_unsupported`` para que el caller lo informe honestamente."""
        _validate_line_range(start_line, end_line)
        if start_line is not None:
            suffix = Path(display_name).suffix.casefold()
            normalized_mime = str(mime_type or "application/octet-stream").casefold()
            if _is_text_format(display_name, suffix, normalized_mime, sensitive_category):
                metadata: dict[str, object] = {
                    "name": str(display_name),
                    "size_bytes": int(size_bytes),
                    "suffix": suffix,
                }
                stream.seek(0)
                return self._extract_text_stream(
                    stream,
                    max_chars=max_chars,
                    mime_type=normalized_mime,
                    metadata=metadata,
                    sensitive_category=sensitive_category,
                    start_line=start_line,
                    end_line=end_line,
                )
            result = self._extract_stream_dispatch(
                stream,
                display_name=display_name,
                mime_type=mime_type,
                size_bytes=size_bytes,
                max_chars=max_chars,
                sensitive_category=sensitive_category,
                limits=limits,
                cancellation=cancellation,
                progress_callback=progress_callback,
            )
            return replace(result, line_range_unsupported=True)
        return self._extract_stream_dispatch(
            stream,
            display_name=display_name,
            mime_type=mime_type,
            size_bytes=size_bytes,
            max_chars=max_chars,
            sensitive_category=sensitive_category,
            limits=limits,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    def _extract_stream_dispatch(
        self,
        stream: BinaryIO,
        *,
        display_name: str,
        mime_type: str,
        size_bytes: int,
        max_chars: int,
        sensitive_category: str = "",
        limits: FileExtractionLimits | None = None,
        cancellation: threading.Event | None = None,
        progress_callback: ExtractionProgressCallback | None = None,
    ) -> FileExtractionResult:
        active_limits = limits or FileExtractionLimits()
        _validate_limits(max_chars, active_limits)
        _check_cancelled(cancellation)
        suffix = Path(display_name).suffix.casefold()
        normalized_mime = str(mime_type or "application/octet-stream").casefold()
        metadata: dict[str, object] = {
            "name": str(display_name),
            "size_bytes": int(size_bytes),
            "suffix": suffix,
        }
        stream.seek(0)

        if _is_text_format(display_name, suffix, normalized_mime, sensitive_category):
            return self._extract_text_stream(
                stream,
                max_chars=max_chars,
                mime_type=normalized_mime,
                metadata=metadata,
                sensitive_category=sensitive_category,
            )
        if size_bytes > active_limits.max_complex_file_bytes:
            return _degraded_metadata(
                None,
                normalized_mime,
                metadata,
                sensitive_category,
                "Extraccion omitida: el archivo excede el presupuesto seguro del parser.",
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        if suffix in {".doc", ".xls", ".ppt"}:
            return self._convert_legacy_office(
                stream,
                suffix=suffix,
                mime_type=normalized_mime,
                max_chars=max_chars,
                metadata=metadata,
                sensitive_category=sensitive_category,
                limits=active_limits,
                cancellation=cancellation,
            )
        if suffix == ".pdf" or normalized_mime == "application/pdf":
            return self._extract_pdf(
                stream,
                max_chars,
                normalized_mime,
                metadata,
                sensitive_category,
                active_limits,
                cancellation,
                progress_callback,
            )
        if suffix in {".docx", ".xlsx", ".pptx"}:
            return self._extract_office(
                stream,
                suffix,
                max_chars,
                normalized_mime,
                metadata,
                sensitive_category,
                active_limits,
                cancellation,
                progress_callback,
            )
        if normalized_mime.startswith("image/") or suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
            return self._extract_image(
                stream,
                max_chars,
                normalized_mime,
                metadata,
                sensitive_category,
                active_limits,
            )
        if self._extra_manager is not None:
            return self._extract_optional_universal(
                stream,
                display_name=display_name,
                mime_type=normalized_mime,
                size_bytes=size_bytes,
                max_chars=max_chars,
                metadata=metadata,
                sensitive_category=sensitive_category,
                limits=active_limits,
                cancellation=cancellation,
                progress_callback=progress_callback,
            )
        return _degraded_metadata(
            None,
            normalized_mime,
            metadata,
            sensitive_category,
            "No hay extractor de texto disponible para este formato; se muestran metadatos.",
            status=ExtractionStatus.UNSUPPORTED.value,
        )

    def _convert_legacy_office(
        self,
        stream: BinaryIO,
        *,
        suffix: str,
        mime_type: str,
        max_chars: int,
        metadata: dict[str, object],
        sensitive_category: str,
        limits: FileExtractionLimits,
        cancellation: threading.Event | None,
    ) -> FileExtractionResult:
        from nexo.extras.document_conversion import create_document_converter

        manager = self._extra_manager
        if manager is None:
            from nexo.extras import ExtraManager

            manager = ExtraManager(Path.cwd())
        converter = create_document_converter(manager)
        converted = converter.convert(
            stream.read(limits.max_complex_file_bytes + 1),
            source_suffix=suffix,
            max_output_bytes=limits.max_complex_file_bytes,
            timeout_seconds=30,
            cancellation=cancellation,
        )
        parsed = self.extract_stream(
            io.BytesIO(converted.payload),
            display_name=f"converted{converted.suffix}",
            mime_type={
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            }[converted.suffix],
            size_bytes=len(converted.payload),
            max_chars=max_chars,
            sensitive_category=sensitive_category,
            limits=limits,
            cancellation=cancellation,
        )
        return FileExtractionResult(
            path=None,
            text=parsed.text,
            extractor=f"{converted.converter}+{parsed.extractor}",
            mime_type=mime_type,
            metadata={**metadata, **parsed.metadata},
            degraded_reason=parsed.degraded_reason,
            sensitive_category=sensitive_category,
            extraction_status=parsed.extraction_status,
            warnings=parsed.warnings,
        )

    def _extract_optional_universal(
        self,
        stream: BinaryIO,
        *,
        display_name: str,
        mime_type: str,
        size_bytes: int,
        max_chars: int,
        metadata: dict[str, object],
        sensitive_category: str,
        limits: FileExtractionLimits,
        cancellation: threading.Event | None,
        progress_callback: ExtractionProgressCallback | None,
    ) -> FileExtractionResult:
        from nexo.extras.universal_file_extraction import (
            UniversalExtractionLimits,
            create_universal_file_extractor,
        )

        extractor = create_universal_file_extractor(self._extra_manager)
        universal_limits = UniversalExtractionLimits(
            max_chars=max_chars,
            max_complex_file_bytes=limits.max_complex_file_bytes,
            max_xml_member_bytes=limits.max_xml_member_bytes,
        )
        try:
            _detected, result = extractor.try_extract(
                stream,
                display_name=display_name,
                supplied_mime=mime_type,
                size_bytes=size_bytes,
                limits=universal_limits,
                cancellation=cancellation,
                progress_callback=(
                    (lambda phase, completed, total: _emit_progress(progress_callback, phase, completed, total))
                    if progress_callback is not None
                    else None
                ),
            )
        except ValueError as exc:
            # Los adaptadores del extra senalan presupuestos excedidos con
            # ValueError; se degrada a metadatos como el resto de parsers.
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                f"Extraccion omitida: el archivo excede el presupuesto seguro del parser ({exc}).",
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        if result is None:
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                "El extra de extraccion universal no admite este formato; se muestran metadatos.",
                status=ExtractionStatus.UNSUPPORTED.value,
            )
        return FileExtractionResult(
            path=None,
            text=result.text,
            extractor=result.extractor,
            mime_type=result.mime_type,
            metadata={**metadata, **result.metadata},
            degraded_reason=result.degraded_reason,
            sensitive_category=sensitive_category,
            extraction_status=result.status,
            warnings=result.warnings,
        )

    @staticmethod
    def _extract_text_stream(
        stream: BinaryIO,
        *,
        max_chars: int,
        mime_type: str,
        metadata: dict[str, object],
        sensitive_category: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> FileExtractionResult:
        if start_line is None:
            raw = stream.read(max_chars * 4 + 4)
            rendered = raw.decode("utf-8", errors="replace")
            text, truncated = _bounded_text(rendered, max_chars)
            total_lines = None
            if truncated:
                total_lines = _count_text_total_lines(rendered, stream)
            return FileExtractionResult(
                path=None,
                text=text,
                extractor="text",
                mime_type=mime_type,
                metadata=metadata,
                sensitive_category=sensitive_category,
                extraction_status=(ExtractionStatus.TRUNCATED if truncated else ExtractionStatus.EXTRACTED).value,
                total_lines=total_lines,
            )
        # Ventana por lineas: streaming, solo acumula el slice pedido y sigue
        # contando hasta EOF (con guarda) para poder informar el total.
        if start_line is None or end_line is None:  # defensa: firma ya validada por el wrapper
            raise ValueError("start_line y end_line se requieren juntos")
        selected: list[str] = []
        total = 0
        wrapper = io.TextIOWrapper(stream, encoding="utf-8", errors="replace")
        try:
            for line_no, line in enumerate(wrapper, start=1):
                total = line_no
                if line_no >= start_line and line_no <= end_line:
                    selected.append(line.rstrip("\n"))
                if line_no >= _MAX_COUNTED_LINES:
                    break
        finally:
            # detach: cierra el wrapper sin cerrar el stream binario, que
            # pertenece al caller (extract lo cierra con su ``with``).
            wrapper.detach()
        effective_end = min(end_line, total)
        # Corte por presupuesto sin el marcador de texto: la numeracion de
        # lineas del caller debe ser fiel al slice; el caller informa el
        # truncado del rango con su propia nota.
        joined = "\n".join(selected)
        truncated = len(joined) > max_chars
        text = joined[:max_chars] if truncated else joined
        return FileExtractionResult(
            path=None,
            text=text,
            extractor="text",
            mime_type=mime_type,
            metadata=metadata,
            sensitive_category=sensitive_category,
            extraction_status=(ExtractionStatus.TRUNCATED if truncated else ExtractionStatus.EXTRACTED).value,
            start_line=start_line,
            end_line=effective_end,
            total_lines=total,
        )

    @staticmethod
    def _extract_pdf(
        stream: BinaryIO,
        max_chars: int,
        mime_type: str,
        metadata: dict[str, object],
        sensitive_category: str,
        limits: FileExtractionLimits,
        cancellation: threading.Event | None,
        progress_callback: ExtractionProgressCallback | None,
    ) -> FileExtractionResult:
        try:
            pypdf = importlib.import_module("pypdf")
        except ImportError:
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                "Extractor PDF no disponible; instala pypdf para extraer texto localmente.",
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        try:
            stream.seek(0)
            reader = pypdf.PdfReader(stream)
            pages = reader.pages
            page_count = len(pages)
            metadata["pages"] = page_count
            if bool(getattr(reader, "is_encrypted", False)):
                return _degraded_metadata(
                    None,
                    mime_type,
                    metadata,
                    sensitive_category,
                    "PDF cifrado; solo se muestran metadatos.",
                    status=ExtractionStatus.METADATA_ONLY.value,
                )
            parts: list[str] = []
            used = 0
            truncated = page_count > limits.max_pdf_pages
            for index, page in enumerate(pages[: limits.max_pdf_pages]):
                _check_cancelled(cancellation)
                rendered = str(page.extract_text() or "")
                remaining = max_chars + 1 - used
                if remaining <= 0:
                    truncated = True
                    break
                parts.append(rendered[:remaining])
                used += min(len(rendered), remaining)
                if len(rendered) > remaining:
                    truncated = True
                    break
                _emit_progress(progress_callback, "pdf", index + 1, min(page_count, limits.max_pdf_pages))
        except FileExtractionCancelled:
            raise
        except Exception as exc:
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                f"No se pudo extraer el PDF ({type(exc).__name__}); solo se muestran metadatos.",
                status=ExtractionStatus.FAILED.value,
            )
        text, bounded = _bounded_text("\n\n".join(parts), max_chars)
        truncated = truncated or bounded
        if not text.strip():
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                "El PDF no contiene texto extraible; no se infiere contenido visual.",
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        return FileExtractionResult(
            path=None,
            text=text,
            extractor="pdf",
            mime_type=mime_type,
            metadata=metadata,
            sensitive_category=sensitive_category,
            extraction_status=(ExtractionStatus.TRUNCATED if truncated else ExtractionStatus.EXTRACTED).value,
        )

    @staticmethod
    def _extract_office(
        stream: BinaryIO,
        suffix: str,
        max_chars: int,
        mime_type: str,
        metadata: dict[str, object],
        sensitive_category: str,
        limits: FileExtractionLimits,
        cancellation: threading.Event | None,
        progress_callback: ExtractionProgressCallback | None,
    ) -> FileExtractionResult:
        prefixes = {
            ".docx": ("word/document.xml",),
            ".xlsx": ("xl/sharedStrings.xml", "xl/worksheets/"),
            ".pptx": ("ppt/slides/",),
        }[suffix]
        try:
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                infos = archive.infolist()
                if len(infos) > limits.max_office_members:
                    raise ValueError("too_many_members")
                if sum(info.file_size for info in infos) > limits.max_office_uncompressed_bytes:
                    raise ValueError("uncompressed_budget")
                selected = sorted(
                    (
                        info
                        for info in infos
                        if any(info.filename == prefix or info.filename.startswith(prefix) for prefix in prefixes)
                        and info.filename.endswith(".xml")
                    ),
                    key=lambda info: info.filename,
                )
                parts: list[str] = []
                used = 0
                truncated = False
                for index, info in enumerate(selected):
                    _check_cancelled(cancellation)
                    if info.file_size > limits.max_xml_member_bytes:
                        raise ValueError("xml_member_budget")
                    payload = archive.read(info)
                    if len(payload) > limits.max_xml_member_bytes:
                        raise ValueError("xml_member_budget")
                    root = ElementTree.fromstring(payload)
                    values = [
                        node.text or ""
                        for node in root.iter()
                        if node.tag.rsplit("}", 1)[-1] in {"t", "v"} and node.text
                    ]
                    rendered = "\n".join(values)
                    remaining = max_chars + 1 - used
                    if remaining <= 0:
                        truncated = True
                        break
                    parts.append(rendered[:remaining])
                    used += min(len(rendered), remaining)
                    if len(rendered) > remaining:
                        truncated = True
                        break
                    _emit_progress(progress_callback, "office", index + 1, len(selected))
        except FileExtractionCancelled:
            raise
        except (OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                f"No se pudo extraer el archivo Office ({type(exc).__name__}); solo se muestran metadatos.",
                status=ExtractionStatus.FAILED.value,
            )
        metadata["xml_parts"] = len(selected)
        metadata["fidelity"] = "basic_ooxml"
        text, bounded = _bounded_text("\n\n".join(parts), max_chars)
        truncated = truncated or bounded
        if not text.strip():
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                "El contenedor Office no ofrecio texto basico; solo se muestran metadatos.",
                extractor={".docx": "word", ".xlsx": "excel", ".pptx": "powerpoint"}[suffix],
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        return FileExtractionResult(
            path=None,
            text=text,
            extractor={".docx": "word", ".xlsx": "excel", ".pptx": "powerpoint"}[suffix],
            mime_type=mime_type,
            metadata=metadata,
            sensitive_category=sensitive_category,
            extraction_status=(ExtractionStatus.TRUNCATED if truncated else ExtractionStatus.EXTRACTED).value,
            warnings=("Extraccion OOXML basica; no interpreta formulas, graficos, macros ni formato.",),
        )

    @staticmethod
    def _extract_image(
        stream: BinaryIO,
        max_chars: int,
        mime_type: str,
        metadata: dict[str, object],
        sensitive_category: str,
        limits: FileExtractionLimits,
    ) -> FileExtractionResult:
        try:
            image_module = importlib.import_module("PIL.Image")
        except ImportError:
            dimensions = _png_dimensions(stream)
            if dimensions:
                metadata.update({"width": dimensions[0], "height": dimensions[1], "format": "PNG"})
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                "Pillow/OCR no disponibles; se muestran solo metadatos verificables.",
                extractor="image_metadata",
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        try:
            stream.seek(0)
            with image_module.open(stream) as image:
                width = int(image.width)
                height = int(image.height)
                metadata.update(
                    {"width": width, "height": height, "format": str(image.format or ""), "mode": str(image.mode or "")}
                )
                if width <= 0 or height <= 0 or width * height > limits.max_image_pixels:
                    return _degraded_metadata(
                        None,
                        mime_type,
                        metadata,
                        sensitive_category,
                        "Imagen excede el presupuesto seguro de pixeles; no se decodifica/OCR.",
                        extractor="image_metadata",
                        status=ExtractionStatus.METADATA_ONLY.value,
                    )
                try:
                    pytesseract = importlib.import_module("pytesseract")
                    ocr_text = str(pytesseract.image_to_string(image, timeout=limits.ocr_timeout_seconds) or "")
                except (ImportError, OSError, RuntimeError, TypeError):
                    ocr_text = ""
        except (OSError, ValueError, RuntimeError) as exc:
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                f"No se pudo inspeccionar la imagen ({type(exc).__name__}); solo hay metadatos basicos.",
                extractor="image_metadata",
                status=ExtractionStatus.FAILED.value,
            )
        if not ocr_text.strip():
            return _degraded_metadata(
                None,
                mime_type,
                metadata,
                sensitive_category,
                "OCR no disponible o sin texto; no se infiere contenido visual.",
                extractor="image_metadata",
                status=ExtractionStatus.METADATA_ONLY.value,
            )
        text, truncated = _bounded_text(ocr_text, max_chars)
        return FileExtractionResult(
            path=None,
            text=text,
            extractor="image_ocr",
            mime_type=mime_type,
            metadata=metadata,
            sensitive_category=sensitive_category,
            extraction_status=(ExtractionStatus.TRUNCATED if truncated else ExtractionStatus.EXTRACTED).value,
        )


def _is_text_format(display_name: str, suffix: str, mime_type: str, sensitive_category: str) -> bool:
    # A caller-controlled MIME hint cannot override an established complex format.
    if suffix in {".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".png", ".jpg", ".jpeg", ".gif", ".webp"}:
        return False
    return bool(
        suffix in TEXT_EXTENSIONS
        or display_name in IMPORTANT_FILES
        or sensitive_category
        or mime_type.startswith("text/")
        or suffix in {".csv", ".tsv", ".log"}
    )


def _sensitive_category(path: Path) -> str:
    normalized = path.name.casefold()
    if ProjectRiskPolicy.is_sensitive_path(path.as_posix()):
        if normalized.startswith(".env"):
            return "environment_secrets"
        if "credential" in normalized or "secret" in normalized:
            return "credentials"
        return "sensitive_file"
    return ""


def _bounded_text(raw: str, max_chars: int) -> tuple[str, bool]:
    if len(raw) > max_chars:
        return f"{raw[:max_chars]}\n\n[contenido truncado]", True
    return raw, False


def _count_text_total_lines(rendered_prefix: str, stream: BinaryIO) -> int:
    """Total de lineas de un texto ya truncado en byte: newlines del prefijo
    decodificado + newlines del resto del stream (el prefijo puede cortar a
    mitad de linea UTF-8, lo que no afecta el conteo). Guarda en
    ``_MAX_COUNTED_LINES`` para no pagar IO sin acotar en archivos enormes."""
    newlines = rendered_prefix.count("\n")
    ends_without_newline = bool(rendered_prefix) and not rendered_prefix.endswith("\n")
    while newlines < _MAX_COUNTED_LINES:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        newlines += chunk.count(b"\n")
        ends_without_newline = not chunk.endswith(b"\n")
    if newlines >= _MAX_COUNTED_LINES:
        return _MAX_COUNTED_LINES
    return newlines + (1 if ends_without_newline else 0)


def _degraded_metadata(
    target: Path | None,
    mime_type: str,
    metadata: dict[str, object],
    sensitive_category: str,
    reason: str,
    *,
    extractor: str = "metadata",
    status: str = ExtractionStatus.METADATA_ONLY.value,
) -> FileExtractionResult:
    rendered = "\n".join(f"{key}: {value}" for key, value in metadata.items())
    return FileExtractionResult(
        path=target,
        text=rendered,
        extractor=extractor,
        mime_type=mime_type,
        metadata=metadata,
        degraded_reason=reason,
        sensitive_category=sensitive_category,
        extraction_status=status,
    )


def _validate_limits(max_chars: int, limits: FileExtractionLimits) -> None:
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError("max_chars debe ser un entero positivo")
    if max_chars > limits.max_chars:
        raise ValueError(f"max_chars excede el limite de extraccion ({limits.max_chars})")


def _check_cancelled(cancellation: threading.Event | None) -> None:
    if cancellation is not None and cancellation.is_set():
        raise FileExtractionCancelled("Extraccion cancelada")


def _emit_progress(
    callback: ExtractionProgressCallback | None,
    phase: str,
    completed: int,
    total: int,
) -> None:
    if callback is not None:
        callback(FileExtractionProgress(phase=phase, completed=completed, total=total))


def _png_dimensions(stream: BinaryIO) -> tuple[int, int] | None:
    try:
        stream.seek(0)
        header = stream.read(24)
        if len(header) == 24 and header.startswith(b"\x89PNG\r\n\x1a\n") and header[12:16] == b"IHDR":
            return struct.unpack(">II", header[16:24])
    except (OSError, struct.error):
        return None
    return None
