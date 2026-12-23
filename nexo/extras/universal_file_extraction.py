"""Bounded, local-only extractors for heterogeneous attachment families.

Every adapter consumes a seekable binary stream and returns text/metadata; it
never receives or creates a pathname.  Unsupported semantic depth is explicit
instead of being inferred from a filename extension.
"""

from __future__ import annotations

import csv
import gzip
import html
import importlib
import io
import json
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tarfile
import threading
import wave
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import BinaryIO, cast
from xml.etree import ElementTree


@dataclass(frozen=True)
class UniversalExtractionLimits:
    max_chars: int
    max_complex_file_bytes: int
    max_xml_member_bytes: int
    max_archive_members: int = 1_024
    max_archive_uncompressed_bytes: int = 64 * 1024 * 1024
    max_archive_member_bytes: int = 8 * 1024 * 1024
    max_archive_ratio: int = 200
    max_archive_depth: int = 3
    max_rows: int = 2_000
    max_cells: int = 20_000
    max_mail_messages: int = 256
    max_database_tables: int = 128
    media_probe_timeout_seconds: int = 12


@dataclass(frozen=True)
class DetectedFileType:
    family: str
    mime_type: str
    suffix: str
    signature: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class UniversalExtraction:
    text: str
    extractor: str
    mime_type: str
    metadata: dict[str, object] = field(default_factory=dict)
    degraded_reason: str = ""
    status: str = "extracted"
    warnings: tuple[str, ...] = ()


ProgressCallback = Callable[[str, int, int], None]
_ArchiveMember = tuple[str, int, int, Callable[[], bytes] | None, bool]


def preload_frozen_scientific_backends() -> tuple[str, ...]:
    """Load scientific C extensions before the frozen bridge starts workers.

    PyInstaller's Windows loader can leave a lazy C-extension import blocked
    when an optional reader is first imported from the attachment worker.  The
    packaged bridge calls this once on its main thread; source runs keep the
    existing lazy optional-dependency behavior.  A missing/broken backend is
    isolated so the other readers and the honest metadata fallback survive.
    """

    if not getattr(sys, "frozen", False):
        return ()
    loaded: list[str] = []
    for module_name in ("h5py", "netCDF4", "rasterio"):
        try:
            importlib.import_module(module_name)
        except (ImportError, OSError, RuntimeError, ValueError):
            continue
        loaded.append(module_name)
    return tuple(loaded)


_STRUCTURED_TEXT_SUFFIXES = {
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".ndjson",
    ".yaml",
    ".yml",
    ".toml",
    ".xml",
    ".html",
    ".htm",
    ".xhtml",
    ".rtf",
    ".ipynb",
    ".svg",
    ".geojson",
}
_ARCHIVE_SUFFIXES = {".zip", ".tar", ".tgz", ".gz", ".7z"}
_EMAIL_SUFFIXES = {".eml", ".mbox", ".mbx"}
_EBOOK_SUFFIXES = {".epub"}
_ODF_SUFFIXES = {".odt", ".ods", ".odp"}
_AUDIO_SUFFIXES = {".wav", ".wave", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"}
_VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".mpeg", ".mpg"}
_DATABASE_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".gpkg"}
_SCIENTIFIC_SUFFIXES = {".h5", ".hdf5", ".nc", ".netcdf", ".parquet", ".arrow", ".feather"}
_STATIC_SUFFIXES = {
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".elf",
    ".ttf",
    ".otf",
    ".woff",
    ".woff2",
    ".stl",
    ".obj",
    ".gltf",
    ".glb",
    ".step",
    ".stp",
    ".iges",
    ".igs",
    ".dwg",
    ".dxf",
    ".blend",
}
_OOXML_SUFFIXES = {".docx", ".xlsx", ".pptx"}
_LEGACY_OFFICE_SUFFIXES = {".doc", ".xls", ".ppt", ".msg"}
_IMAGE_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".avif",
    ".psd",
}


class UniversalFileExtractor:
    def try_extract(
        self,
        stream: BinaryIO,
        *,
        display_name: str,
        supplied_mime: str,
        size_bytes: int,
        limits: UniversalExtractionLimits,
        cancellation: threading.Event | None = None,
        progress_callback: ProgressCallback | None = None,
        archive_depth: int = 0,
    ) -> tuple[DetectedFileType, UniversalExtraction | None]:
        detected = detect_file_type(stream, display_name=display_name, supplied_mime=supplied_mime)
        _cancel(cancellation)
        suffix = detected.suffix
        base_metadata: dict[str, object] = {
            "family": detected.family,
            "signature": detected.signature,
            "detected_mime": detected.mime_type,
        }
        if suffix in _STRUCTURED_TEXT_SUFFIXES or detected.family in {"structured_text", "vector"}:
            result = self._structured_text(
                stream,
                suffix=suffix,
                mime_type=detected.mime_type,
                max_chars=limits.max_chars,
                limits=limits,
                metadata=base_metadata,
            )
        elif detected.family == "archive" or suffix in _ARCHIVE_SUFFIXES:
            result = self._archive(
                stream,
                display_name=display_name,
                suffix=suffix,
                mime_type=detected.mime_type,
                limits=limits,
                metadata=base_metadata,
                cancellation=cancellation,
                progress_callback=progress_callback,
                depth=archive_depth,
            )
        elif suffix in _EMAIL_SUFFIXES or detected.family == "email":
            result = self._email(
                stream,
                suffix=suffix,
                mime_type=detected.mime_type,
                limits=limits,
                metadata=base_metadata,
                cancellation=cancellation,
            )
        elif suffix in _EBOOK_SUFFIXES or detected.family == "ebook":
            result = self._epub(stream, detected.mime_type, limits, base_metadata, cancellation)
        elif suffix in _ODF_SUFFIXES or detected.family == "odf":
            result = self._odf(stream, suffix, detected.mime_type, limits, base_metadata, cancellation)
        elif suffix in _DATABASE_SUFFIXES or detected.family == "database":
            result = self._sqlite(stream, detected.mime_type, size_bytes, limits, base_metadata, cancellation)
        elif suffix in _SCIENTIFIC_SUFFIXES or detected.family == "scientific":
            result = self._scientific(stream, suffix, detected.mime_type, limits, base_metadata)
        elif suffix in _AUDIO_SUFFIXES or detected.family == "audio":
            result = self._media(stream, "audio", suffix, detected.mime_type, size_bytes, limits, base_metadata)
        elif suffix in _VIDEO_SUFFIXES or detected.family == "video":
            result = self._media(stream, "video", suffix, detected.mime_type, size_bytes, limits, base_metadata)
        elif suffix in _LEGACY_OFFICE_SUFFIXES or detected.family == "legacy_office":
            result = self._legacy_office(stream, suffix, detected.mime_type, limits, base_metadata)
        elif suffix in _STATIC_SUFFIXES or detected.family in {"executable", "font", "cad_3d"}:
            result = self._static_binary(stream, suffix, detected, size_bytes, limits, base_metadata)
        else:
            result = None
        if result is not None and detected.warnings:
            result = UniversalExtraction(
                text=result.text,
                extractor=result.extractor,
                mime_type=result.mime_type,
                metadata=result.metadata,
                degraded_reason=result.degraded_reason,
                status=result.status,
                warnings=(*detected.warnings, *result.warnings),
            )
        return detected, result

    def _structured_text(
        self,
        stream: BinaryIO,
        *,
        suffix: str,
        mime_type: str,
        max_chars: int,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
    ) -> UniversalExtraction:
        raw = _bounded_read(stream, min(limits.max_complex_file_bytes, max(max_chars * 8, 64 * 1024)))
        decoded, encoding, replacement = _decode_text(raw)
        metadata = {**metadata, "encoding": encoding}
        warnings: list[str] = []
        if replacement:
            warnings.append("La decodificacion reemplazo bytes invalidos; revisa el preview antes de enviar.")
        degraded_reason = ""
        try:
            if suffix in {".csv", ".tsv"}:
                text, rows, columns = _render_tabular(
                    decoded, delimiter="\t" if suffix == ".tsv" else None, limits=limits
                )
                metadata.update({"records": rows, "columns": columns})
                extractor = "tabular"
            elif suffix in {".json", ".geojson"}:
                value = json.loads(decoded)
                text = json.dumps(value, ensure_ascii=False, indent=2)
                metadata.update(_json_shape(value))
                extractor = "geojson" if suffix == ".geojson" else "json"
            elif suffix in {".jsonl", ".ndjson"}:
                values: list[object] = []
                for line in decoded.splitlines():
                    if line.strip():
                        if len(values) >= limits.max_rows:
                            warnings.append("Se alcanzo el limite de registros JSONL.")
                            break
                        values.append(json.loads(line))
                text = "\n".join(json.dumps(value, ensure_ascii=False) for value in values)
                metadata["records"] = len(values)
                extractor = "jsonl"
            elif suffix in {".yaml", ".yml"}:
                yaml = importlib.import_module("yaml")
                value = yaml.safe_load(decoded)
                text = decoded
                metadata.update(_json_shape(value))
                extractor = "yaml"
            elif suffix == ".toml":
                text = decoded
                loads = _toml_loads()
                if loads is None:
                    extractor = "text_fallback"
                    degraded_reason = "El parser TOML no esta disponible; se conserva texto acotado."
                else:
                    metadata.update(_json_shape(loads(decoded)))
                    extractor = "toml"
            elif suffix == ".ipynb":
                text, cell_count = _render_notebook(json.loads(decoded), limits=limits)
                metadata["cells"] = cell_count
                extractor = "notebook"
            elif suffix in {".html", ".htm", ".xhtml"}:
                parser = _VisibleHTMLParser()
                parser.feed(decoded)
                text = parser.text()
                metadata["links"] = parser.links
                extractor = "html"
            elif suffix == ".rtf":
                text = _strip_rtf(decoded)
                extractor = "rtf"
            elif suffix == ".svg":
                root = ElementTree.fromstring(decoded)
                text_nodes = [item.strip() for item in root.itertext() if item.strip()]
                text = "\n".join(text_nodes) or "SVG valido sin nodos de texto visibles."
                metadata["elements"] = sum(1 for _ in root.iter())
                extractor = "svg"
            else:
                root = ElementTree.fromstring(decoded)
                text = "\n".join(item.strip() for item in root.itertext() if item.strip())
                metadata["elements"] = sum(1 for _ in root.iter())
                extractor = "xml"
        except (ValueError, csv.Error, ElementTree.ParseError) as exc:
            text = decoded
            extractor = "text_fallback"
            warnings.append(
                f"El parser estructural rechazo el archivo ({type(exc).__name__}); se conserva texto acotado."
            )
        bounded, truncated = _bound(text, max_chars)
        return UniversalExtraction(
            bounded,
            extractor,
            mime_type,
            metadata,
            degraded_reason=degraded_reason,
            status="truncated" if truncated else "extracted",
            warnings=tuple(warnings),
        )

    def _archive(
        self,
        stream: BinaryIO,
        *,
        display_name: str,
        suffix: str,
        mime_type: str,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
        cancellation: threading.Event | None,
        progress_callback: ProgressCallback | None,
        depth: int,
    ) -> UniversalExtraction:
        if depth >= limits.max_archive_depth:
            return _metadata_result(
                mime_type,
                "archive",
                metadata,
                "Archivo anidado no expandido: se alcanzo el limite de recursion.",
                status="metadata_only",
            )
        try:
            members = self._archive_members(stream, suffix=suffix, limits=limits)
        except (OSError, ValueError, EOFError, zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile) as exc:
            return _metadata_result(
                mime_type,
                "archive",
                metadata,
                f"Contenedor comprimido invalido o inseguro ({type(exc).__name__}).",
                status="failed",
            )
        lines: list[str] = []
        extracted_parts: list[str] = []
        expanded = 0
        encrypted_members = 0
        for index, (name, declared_size, compressed_size, loader, is_encrypted) in enumerate(members):
            _cancel(cancellation)
            safe_name = _safe_archive_name(name)
            if safe_name is None:
                raise ValueError("archive_path_traversal")
            encryption_note = " [cifrado; contenido no extraido]" if is_encrypted else ""
            lines.append(f"- {safe_name} ({declared_size} bytes){encryption_note}")
            encrypted_members += int(is_encrypted)
            if loader is not None and declared_size <= limits.max_archive_member_bytes:
                payload = loader()
                if len(payload) != declared_size:
                    raise ValueError("archive_member_size_mismatch")
                expanded += len(payload)
                if expanded > limits.max_archive_uncompressed_bytes:
                    raise ValueError("archive_uncompressed_budget")
                child_detected, child = self.try_extract(
                    io.BytesIO(payload),
                    display_name=safe_name,
                    supplied_mime="application/octet-stream",
                    size_bytes=len(payload),
                    limits=limits,
                    cancellation=cancellation,
                    progress_callback=progress_callback,
                    archive_depth=depth + 1,
                )
                if child is not None and child.text.strip() and child.status in {"extracted", "truncated"}:
                    extracted_parts.append(f"## {safe_name} [{child_detected.family}]\n{child.text}")
            if progress_callback is not None:
                progress_callback("archive", index + 1, len(members))
            del compressed_size
        metadata.update(
            {
                "members": len(members),
                "expanded_bytes": expanded,
                "archive_depth": depth,
                "encrypted_members": encrypted_members,
            }
        )
        rendered = "Contenido del archivo:\n" + "\n".join(lines)
        if extracted_parts:
            rendered += "\n\nTexto extraido de miembros seguros:\n\n" + "\n\n".join(extracted_parts)
        bounded, truncated = _bound(rendered, limits.max_chars)
        degraded_reason = ""
        status = "truncated" if truncated else "extracted"
        warnings = ["Los archivos comprimidos se inspeccionan sin ejecutar ni importar su contenido."]
        if encrypted_members:
            degraded_reason = (
                f"{encrypted_members} miembro(s) cifrado(s): solo se obtuvieron nombres, tamanos y metadatos; "
                "su contenido no fue leido."
            )
            status = "metadata_only" if expanded == 0 else "truncated"
            warnings.append("El contenido cifrado requiere una clave y no se intento descifrar.")
        return UniversalExtraction(
            bounded,
            "archive",
            mime_type,
            metadata,
            degraded_reason=degraded_reason,
            status=status,
            warnings=tuple(warnings),
        )

    @staticmethod
    def _archive_members(
        stream: BinaryIO,
        *,
        suffix: str,
        limits: UniversalExtractionLimits,
    ) -> list[_ArchiveMember]:
        stream.seek(0)
        if suffix == ".7z":
            try:
                py7zr = importlib.import_module("py7zr")
            except ImportError as exc:
                raise ValueError("seven_zip_dependency_unavailable") from exc
            archive = py7zr.SevenZipFile(stream, mode="r")
            try:
                infos = [info for info in archive.list() if not bool(getattr(info, "is_directory", False))]
                if len(infos) > limits.max_archive_members:
                    raise ValueError("archive_member_budget")
                needs_password = archive.needs_password()
                seven_zip_members: list[_ArchiveMember] = [
                    (
                        str(info.filename),
                        int(info.uncompressed or 0),
                        int(info.compressed or 0),
                        None,
                        needs_password,
                    )
                    for info in infos
                ]
                _validate_archive_totals(seven_zip_members, limits)
                if not needs_password:
                    factory = _SevenZipMemoryFactory(
                        max_member_bytes=limits.max_archive_member_bytes,
                        max_total_bytes=limits.max_archive_uncompressed_bytes,
                    )
                    archive.extractall(factory=factory)
                    seven_zip_members = [
                        (
                            name,
                            plain,
                            compressed,
                            factory.products[name].getvalue
                            if plain <= limits.max_archive_member_bytes and name in factory.products
                            else None,
                            False,
                        )
                        for name, plain, compressed, _loader, _is_encrypted in seven_zip_members
                    ]
            finally:
                archive.close()
            return seven_zip_members
        if suffix in {".tar", ".tgz"}:
            raw = stream.read(limits.max_complex_file_bytes + 1)
            if len(raw) > limits.max_complex_file_bytes:
                raise ValueError("archive_input_budget")
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as archive:
                infos = [item for item in archive.getmembers() if item.isfile()]
                if len(infos) > limits.max_archive_members:
                    raise ValueError("archive_member_budget")
                tar_declared: list[_ArchiveMember] = [
                    (info.name, int(info.size), int(info.size), None, False) for info in infos
                ]
                _validate_archive_totals(tar_declared, limits)
                tar_members: list[_ArchiveMember] = []
                for info in infos:
                    payload = _read_tar_member(archive, info, limits.max_archive_member_bytes)
                    tar_members.append((info.name, int(info.size), int(info.size), lambda value=payload: value, False))
                return tar_members
        if suffix == ".gz":
            raw = stream.read(limits.max_complex_file_bytes + 1)
            if len(raw) > limits.max_complex_file_bytes:
                raise ValueError("archive_input_budget")
            with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as compressed:
                payload = compressed.read(limits.max_archive_uncompressed_bytes + 1)
            if len(payload) > limits.max_archive_uncompressed_bytes:
                raise ValueError("archive_uncompressed_budget")
            name = "contenido"
            return [(name, len(payload), len(raw), lambda value=payload: value, False)]
        with zipfile.ZipFile(stream) as archive:
            infos = [item for item in archive.infolist() if not item.is_dir()]
            if len(infos) > limits.max_archive_members:
                raise ValueError("archive_member_budget")
            zip_declared: list[_ArchiveMember] = [
                (
                    info.filename,
                    int(info.file_size),
                    int(info.compress_size),
                    None,
                    bool(info.flag_bits & 0x1),
                )
                for info in infos
            ]
            _validate_archive_totals(zip_declared, limits)
            zip_members: list[_ArchiveMember] = []
            for info in infos:
                is_encrypted = bool(info.flag_bits & 0x1)
                if is_encrypted:
                    loader = None
                elif info.file_size > limits.max_archive_member_bytes:
                    loader = None
                else:
                    payload = _read_zip_member(archive, info, limits.max_archive_member_bytes)
                    loader = _payload_loader(payload)
                zip_members.append((info.filename, int(info.file_size), int(info.compress_size), loader, is_encrypted))
            return zip_members

    @staticmethod
    def _email(
        stream: BinaryIO,
        *,
        suffix: str,
        mime_type: str,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
        cancellation: threading.Event | None,
    ) -> UniversalExtraction:
        raw = _bounded_read(stream, limits.max_complex_file_bytes)
        messages = []
        if suffix in {".mbox", ".mbx"}:
            chunks = re.split(rb"(?m)^From [^\r\n]*\r?\n", raw)
            messages = [BytesParser(policy=policy.default).parsebytes(chunk) for chunk in chunks if chunk.strip()]
            messages = messages[: limits.max_mail_messages]
        else:
            messages = [BytesParser(policy=policy.default).parsebytes(raw)]
        rendered: list[str] = []
        attachments = 0
        for index, message in enumerate(messages):
            _cancel(cancellation)
            headers = [
                f"De: {message.get('From', '')}",
                f"Para: {message.get('To', '')}",
                f"Fecha: {message.get('Date', '')}",
                f"Asunto: {message.get('Subject', '')}",
            ]
            bodies: list[str] = []
            for part in message.walk() if message.is_multipart() else (message,):
                if part.get_content_disposition() == "attachment":
                    attachments += 1
                    continue
                if part.get_content_type() == "text/plain":
                    try:
                        bodies.append(str(part.get_content()))
                    except (LookupError, UnicodeError):
                        raw_payload = part.get_payload(decode=True)
                        payload = raw_payload if isinstance(raw_payload, bytes) else b""
                        bodies.append(payload.decode("utf-8", errors="replace"))
            rendered.append(f"## Mensaje {index + 1}\n" + "\n".join(headers + ["", "\n".join(bodies)]))
        metadata.update({"messages": len(messages), "embedded_attachments": attachments})
        text, truncated = _bound("\n\n".join(rendered), limits.max_chars)
        return UniversalExtraction(
            text,
            "mailbox" if len(messages) > 1 else "email",
            mime_type,
            metadata,
            status="truncated" if truncated else "extracted",
            warnings=("Los adjuntos embebidos se enumeran pero no se ejecutan.",),
        )

    @staticmethod
    def _epub(
        stream: BinaryIO,
        mime_type: str,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
        cancellation: threading.Event | None,
    ) -> UniversalExtraction:
        try:
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                infos = [
                    info
                    for info in archive.infolist()
                    if not info.is_dir() and info.filename.casefold().endswith((".xhtml", ".html", ".htm"))
                ]
                if len(infos) > limits.max_archive_members:
                    raise ValueError("ebook_member_budget")
                parts = []
                total = 0
                for info in sorted(infos, key=lambda item: item.filename):
                    _cancel(cancellation)
                    if _safe_archive_name(info.filename) is None or info.file_size > limits.max_archive_member_bytes:
                        continue
                    raw = archive.read(info)
                    total += len(raw)
                    if total > limits.max_archive_uncompressed_bytes:
                        raise ValueError("ebook_uncompressed_budget")
                    parser = _VisibleHTMLParser()
                    parser.feed(_decode_text(raw)[0])
                    if parser.text():
                        parts.append(parser.text())
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            return _metadata_result(mime_type, "epub", metadata, f"EPUB invalido ({type(exc).__name__}).", "failed")
        metadata.update({"chapters": len(parts), "expanded_bytes": total})
        text, truncated = _bound("\n\n".join(parts), limits.max_chars)
        return UniversalExtraction(text, "epub", mime_type, metadata, status="truncated" if truncated else "extracted")

    @staticmethod
    def _odf(
        stream: BinaryIO,
        suffix: str,
        mime_type: str,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
        cancellation: threading.Event | None,
    ) -> UniversalExtraction:
        try:
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                info = archive.getinfo("content.xml")
                if info.file_size > limits.max_archive_member_bytes:
                    raise ValueError("odf_content_budget")
                _cancel(cancellation)
                root = ElementTree.fromstring(archive.read(info))
                values = [value.strip() for value in root.itertext() if value.strip()]
        except (KeyError, OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
            return _metadata_result(mime_type, "odf", metadata, f"ODF invalido ({type(exc).__name__}).", "failed")
        metadata["elements"] = sum(1 for _ in root.iter())
        text, truncated = _bound("\n".join(values), limits.max_chars)
        return UniversalExtraction(
            text,
            {".odt": "odf_text", ".ods": "odf_sheet", ".odp": "odf_presentation"}.get(suffix, "odf"),
            mime_type,
            metadata,
            status="truncated" if truncated else "extracted",
            warnings=("Extraccion ODF estructural; no reproduce formato, formulas ni objetos incrustados.",),
        )

    @staticmethod
    def _sqlite(
        stream: BinaryIO,
        mime_type: str,
        size_bytes: int,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
        cancellation: threading.Event | None,
    ) -> UniversalExtraction:
        if size_bytes > limits.max_complex_file_bytes:
            return _metadata_result(mime_type, "sqlite", metadata, "Base de datos excede el presupuesto seguro.")
        payload = _bounded_read(stream, limits.max_complex_file_bytes)
        connection = sqlite3.connect(":memory:")
        try:
            deserialize = getattr(connection, "deserialize", None)
            if not callable(deserialize):
                return _metadata_result(
                    mime_type, "sqlite", metadata, "Este Python no permite inspeccion SQLite en memoria."
                )
            deserialize(payload)
            connection.execute("PRAGMA query_only=ON")
            rows = connection.execute(
                "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') ORDER BY name LIMIT ?",
                (limits.max_database_tables,),
            ).fetchall()
            rendered = []
            sampled = 0
            for name, kind, sql in rows:
                _cancel(cancellation)
                rendered.append(f"## {kind}: {name}\n{sql or ''}")
                if kind == "table" and sampled < 10 and isinstance(name, str) and "\x00" not in name:
                    quoted = '"' + name.replace('"', '""') + '"'
                    try:
                        sample = connection.execute(f"SELECT * FROM {quoted} LIMIT 5").fetchall()
                    except sqlite3.DatabaseError:
                        sample = []
                    if sample:
                        rendered.append("Muestra: " + json.dumps(sample, ensure_ascii=False, default=str))
                    sampled += 1
        except sqlite3.DatabaseError as exc:
            return _metadata_result(mime_type, "sqlite", metadata, f"SQLite invalido ({type(exc).__name__}).", "failed")
        finally:
            connection.close()
        metadata.update(
            {
                "tables": sum(1 for _name, kind, _sql in rows if kind == "table"),
                "views": sum(1 for _name, kind, _sql in rows if kind == "view"),
            }
        )
        text, truncated = _bound("\n\n".join(rendered), limits.max_chars)
        return UniversalExtraction(
            text,
            "sqlite",
            mime_type,
            metadata,
            status="truncated" if truncated else "extracted",
            warnings=("Inspeccion read-only en memoria; no se ejecutan triggers, extensiones ni binarios.",),
        )

    @staticmethod
    def _scientific(
        stream: BinaryIO,
        suffix: str,
        mime_type: str,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
    ) -> UniversalExtraction:
        payload = _bounded_read(stream, limits.max_complex_file_bytes)
        try:
            if suffix in {".h5", ".hdf5"}:
                h5py = importlib.import_module("h5py")
                with h5py.File(io.BytesIO(payload), "r") as handle:
                    names: list[str] = []
                    handle.visit(lambda name: names.append(str(name)) if len(names) < 2_000 else None)
                metadata["datasets"] = len(names)
                rendered = "Objetos HDF5:\n" + "\n".join(f"- {name}" for name in names)
                extractor = "hdf5"
            elif suffix in {".parquet", ".arrow", ".feather"}:
                parquet = importlib.import_module("pyarrow.parquet")
                pyarrow = importlib.import_module("pyarrow")
                table = parquet.read_table(pyarrow.BufferReader(payload))
                metadata.update({"records": int(table.num_rows), "columns": int(table.num_columns)})
                rendered = str(table.schema) + "\n\n" + str(table.slice(0, min(20, table.num_rows)).to_pydict())
                extractor = "parquet"
            else:
                netcdf4 = importlib.import_module("netCDF4")
                dataset = netcdf4.Dataset("inmemory.nc", mode="r", memory=payload)
                try:
                    dimensions = {
                        str(name): len(dimension) for name, dimension in list(dataset.dimensions.items())[:2_000]
                    }
                    variables = []
                    for name, variable in list(dataset.variables.items())[:2_000]:
                        variables.append(
                            {
                                "name": str(name),
                                "dimensions": list(variable.dimensions),
                                "shape": list(variable.shape),
                                "dtype": str(variable.dtype),
                            }
                        )
                finally:
                    dataset.close()
                metadata.update({"dimensions": len(dimensions), "variables": len(variables)})
                rendered = json.dumps(
                    {"dimensions": dimensions, "variables": variables},
                    ensure_ascii=False,
                    indent=2,
                )
                extractor = "netcdf"
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            return _metadata_result(
                mime_type,
                "scientific_metadata",
                metadata,
                f"Extractor cientifico no disponible o archivo invalido ({type(exc).__name__}).",
            )
        text, truncated = _bound(rendered, limits.max_chars)
        return UniversalExtraction(
            text, extractor, mime_type, metadata, status="truncated" if truncated else "extracted"
        )

    @staticmethod
    def _media(
        stream: BinaryIO,
        family: str,
        suffix: str,
        mime_type: str,
        size_bytes: int,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
    ) -> UniversalExtraction:
        if size_bytes > limits.max_complex_file_bytes:
            return _metadata_result(
                mime_type, f"{family}_metadata", metadata, "Media excede el presupuesto local de analisis."
            )
        payload = _bounded_read(stream, limits.max_complex_file_bytes)
        warnings: list[str] = []
        if suffix in {".wav", ".wave"}:
            try:
                with wave.open(io.BytesIO(payload), "rb") as wav:
                    frames = wav.getnframes()
                    rate = wav.getframerate()
                    metadata.update(
                        {
                            "channels": wav.getnchannels(),
                            "sample_rate": rate,
                            "duration_seconds": round(frames / rate, 3) if rate else 0.0,
                        }
                    )
            except (EOFError, wave.Error):
                pass
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            try:
                completed = subprocess.run(
                    [
                        ffprobe,
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration,format_name:stream=index,codec_type,codec_name,width,height,sample_rate,channels",
                        "-of",
                        "json",
                        "pipe:0",
                    ],
                    input=payload,
                    capture_output=True,
                    check=False,
                    timeout=limits.media_probe_timeout_seconds,
                )
                probe = json.loads(completed.stdout.decode("utf-8")) if completed.returncode == 0 else {}
                if isinstance(probe, dict):
                    raw_format = probe.get("format")
                    format_info = cast(dict[str, object], raw_format) if isinstance(raw_format, dict) else {}
                    raw_streams = probe.get("streams")
                    streams = cast(list[object], raw_streams) if isinstance(raw_streams, list) else []
                    duration = format_info.get("duration")
                    if duration is not None:
                        metadata["duration_seconds"] = round(float(cast(str | int | float, duration)), 3)
                    metadata["streams"] = len(streams)
                    video = next(
                        (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "video"), None
                    )
                    if isinstance(video, dict):
                        metadata.update(
                            {"width": int(video.get("width", 0) or 0), "height": int(video.get("height", 0) or 0)}
                        )
            except (OSError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError):
                warnings.append("ffprobe no pudo completar la inspeccion acotada.")
        else:
            try:
                av = importlib.import_module("av")
                with av.open(io.BytesIO(payload), mode="r") as container:
                    metadata["streams"] = len(container.streams)
                    if container.duration is not None:
                        metadata["duration_seconds"] = round(float(container.duration) / 1_000_000, 3)
                    video = next((stream for stream in container.streams if stream.type == "video"), None)
                    if video is not None:
                        metadata.update({"width": int(video.width or 0), "height": int(video.height or 0)})
            except (ImportError, OSError, RuntimeError, ValueError, AttributeError):
                warnings.append("No hay ffprobe/PyAV disponible para metadata avanzada.")
        reason = (
            "Transcripcion local no configurada; se muestran metadatos de audio verificables."
            if family == "audio"
            else "Analisis de frames/transcripcion no configurados; se muestran metadatos de video verificables."
        )
        return _metadata_result(mime_type, f"{family}_metadata", metadata, reason, warnings=tuple(warnings))

    @staticmethod
    def _legacy_office(
        stream: BinaryIO,
        suffix: str,
        mime_type: str,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
    ) -> UniversalExtraction:
        payload = _bounded_read(stream, limits.max_complex_file_bytes)
        try:
            olefile = importlib.import_module("olefile")
            with olefile.OleFileIO(io.BytesIO(payload)) as ole:
                streams = ["/".join(parts) for parts in ole.listdir(streams=True, storages=False)]
            metadata["streams"] = len(streams)
            text = "Streams OLE validados:\n" + "\n".join(f"- {name}" for name in streams[:2_000])
            bounded, truncated = _bound(text, limits.max_chars)
            return UniversalExtraction(
                bounded,
                "legacy_office_structure",
                mime_type,
                metadata,
                degraded_reason="El formato Office legacy se inspecciona estructuralmente; no se afirma texto semantico completo.",
                status="truncated" if truncated else "metadata_only",
            )
        except (ImportError, OSError, ValueError) as exc:
            return _metadata_result(
                mime_type,
                "legacy_office_metadata",
                metadata,
                f"Extractor Office legacy no disponible o contenedor invalido ({type(exc).__name__}).",
            )

    @staticmethod
    def _static_binary(
        stream: BinaryIO,
        suffix: str,
        detected: DetectedFileType,
        size_bytes: int,
        limits: UniversalExtractionLimits,
        metadata: dict[str, object],
    ) -> UniversalExtraction:
        payload = _bounded_read(stream, min(limits.max_complex_file_bytes, 4 * 1024 * 1024))
        lines = [
            f"Familia: {detected.family}",
            f"Firma: {detected.signature}",
            f"Tamano: {size_bytes} bytes",
            f"Extension declarada: {suffix or '(ninguna)'}",
        ]
        if payload.startswith(b"MZ") and len(payload) >= 0x40:
            pe_offset = struct.unpack_from("<I", payload, 0x3C)[0]
            metadata["pe_header"] = bool(
                pe_offset + 4 <= len(payload) and payload[pe_offset : pe_offset + 4] == b"PE\0\0"
            )
        elif payload.startswith(b"\x7fELF") and len(payload) >= 6:
            metadata.update({"elf_class": int(payload[4]), "endianness": int(payload[5])})
        if suffix == ".obj":
            decoded = _decode_text(payload)[0]
            vertices = sum(1 for line in decoded.splitlines() if line.startswith("v "))
            faces = sum(1 for line in decoded.splitlines() if line.startswith("f "))
            metadata.update({"vertices": vertices, "faces": faces})
            lines.extend([f"Vertices: {vertices}", f"Caras: {faces}"])
        return UniversalExtraction(
            "\n".join(lines),
            "static_binary_metadata",
            detected.mime_type,
            metadata,
            degraded_reason="Inspeccion estatica solamente; el adjunto nunca se ejecuta, importa ni renderiza como codigo activo.",
            status="metadata_only",
        )


def create_universal_file_extractor(manager: object) -> UniversalFileExtractor:
    """Create the extractor only after verifying its explicitly installed extra."""
    from nexo.extras.availability import require_extra

    require_extra(manager, "universal-extraction")  # type: ignore[arg-type]
    return UniversalFileExtractor()


def detect_file_type(stream: BinaryIO, *, display_name: str, supplied_mime: str) -> DetectedFileType:
    suffix = Path(display_name).suffix.casefold()
    stream.seek(0)
    header = stream.read(4_096)
    stream.seek(0)
    signature = "unknown"
    family = _family_from_suffix(suffix, supplied_mime)
    mime = supplied_mime.casefold() or "application/octet-stream"
    if header.startswith(b"%PDF-"):
        signature, family, mime = "pdf", "pdf", "application/pdf"
    elif header.startswith(b"PK\x03\x04") or header.startswith(b"PK\x05\x06"):
        signature, family, mime = "zip", _zip_family(stream, suffix), "application/zip"
    elif header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        signature, family, mime = "ole-cfb", "legacy_office", "application/x-ole-storage"
    elif header.startswith(b"\x89PNG\r\n\x1a\n"):
        signature, family, mime = "png", "image", "image/png"
    elif header.startswith(b"\xff\xd8\xff"):
        signature, family, mime = "jpeg", "image", "image/jpeg"
    elif header.startswith((b"GIF87a", b"GIF89a")):
        signature, family, mime = "gif", "image", "image/gif"
    elif header.startswith((b"II*\x00", b"MM\x00*")):
        signature, family, mime = "tiff", "image", "image/tiff"
    elif header.startswith(b"SQLite format 3\x00"):
        signature, family, mime = "sqlite3", "database", "application/vnd.sqlite3"
    elif header.startswith(b"\x1f\x8b"):
        signature, family, mime = "gzip", "archive", "application/gzip"
    elif header.startswith(b"7z\xbc\xaf'\x1c"):
        signature, family, mime = "7zip", "archive", "application/x-7z-compressed"
    elif header.startswith(b"\x7fELF"):
        signature, family, mime = "elf", "executable", "application/x-elf"
    elif header.startswith(b"MZ"):
        signature, family, mime = "pe-dos", "executable", "application/vnd.microsoft.portable-executable"
    elif header.startswith(b"\x89HDF\r\n\x1a\n"):
        signature, family, mime = "hdf5", "scientific", "application/x-hdf5"
    elif header.startswith((b"CDF\x01", b"CDF\x02")):
        signature, family, mime = "netcdf", "scientific", "application/x-netcdf"
    elif header.startswith(b"PAR1"):
        signature, family, mime = "parquet", "scientific", "application/vnd.apache.parquet"
    elif header.startswith(b"RIFF") and header[8:12] == b"WAVE":
        signature, family, mime = "wave", "audio", "audio/wav"
    elif header.startswith(b"RIFF") and header[8:12] == b"AVI ":
        signature, family, mime = "avi", "video", "video/x-msvideo"
    elif header.startswith(b"fLaC"):
        signature, family, mime = "flac", "audio", "audio/flac"
    elif header.startswith(b"OggS"):
        signature, family, mime = "ogg", "audio", "audio/ogg"
    elif len(header) >= 12 and header[4:8] == b"ftyp":
        signature, family, mime = "iso-bmff", "video", "video/mp4"
    elif header.startswith(b"\x1aE\xdf\xa3"):
        signature, family, mime = "matroska", "video", "video/x-matroska"
    elif header.startswith((b"\x00\x01\x00\x00", b"OTTO", b"wOFF", b"wOF2")):
        signature, family, mime = "font", "font", "font/otf"
    elif header.lstrip().startswith(b"<svg") or b"<svg" in header[:512].lower():
        signature, family, mime = "svg", "vector", "image/svg+xml"
    warnings = []
    declared_family = _family_from_suffix(suffix, supplied_mime)
    if signature != "unknown" and declared_family not in {family, "unknown"}:
        warnings.append(
            f"La firma detectada ({signature}) no coincide con la familia declarada ({declared_family}); se usa la firma."
        )
    stream.seek(0)
    return DetectedFileType(family, mime, suffix, signature, tuple(warnings))


def _family_from_suffix(suffix: str, mime: str) -> str:
    normalized_mime = str(mime or "").casefold()
    if suffix == ".pdf" or normalized_mime == "application/pdf":
        return "pdf"
    if suffix in _OOXML_SUFFIXES:
        return "office"
    if suffix in _LEGACY_OFFICE_SUFFIXES:
        return "legacy_office"
    if suffix in _STRUCTURED_TEXT_SUFFIXES:
        return "vector" if suffix == ".svg" else "structured_text"
    if suffix in _ARCHIVE_SUFFIXES:
        return "archive"
    if suffix in _EMAIL_SUFFIXES:
        return "email"
    if suffix in _EBOOK_SUFFIXES:
        return "ebook"
    if suffix in _ODF_SUFFIXES:
        return "odf"
    if suffix in _IMAGE_SUFFIXES or normalized_mime.startswith("image/"):
        return "image"
    if suffix in _AUDIO_SUFFIXES or normalized_mime.startswith("audio/"):
        return "audio"
    if suffix in _VIDEO_SUFFIXES or normalized_mime.startswith("video/"):
        return "video"
    if suffix in _DATABASE_SUFFIXES:
        return "database"
    if suffix in _SCIENTIFIC_SUFFIXES:
        return "scientific"
    if suffix in _STATIC_SUFFIXES:
        if suffix in {".exe", ".dll", ".so", ".dylib", ".elf"}:
            return "executable"
        if suffix in {".ttf", ".otf", ".woff", ".woff2"}:
            return "font"
        return "cad_3d"
    if normalized_mime.startswith("text/"):
        return "text"
    return "unknown"


def _zip_family(stream: BinaryIO, suffix: str) -> str:
    try:
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            names = {info.filename for info in archive.infolist()[:4_096]}
        if "word/document.xml" in names or any(name.startswith("word/") for name in names):
            return "office"
        if "xl/workbook.xml" in names or any(name.startswith("xl/") for name in names):
            return "office"
        if "ppt/presentation.xml" in names or any(name.startswith("ppt/") for name in names):
            return "office"
        if "META-INF/container.xml" in names or suffix == ".epub":
            return "ebook"
        if "content.xml" in names and "META-INF/manifest.xml" in names:
            return "odf"
    except (OSError, zipfile.BadZipFile):
        pass
    finally:
        stream.seek(0)
    return "archive"


class _SevenZipMemoryBuffer:
    """Thread-safe bounded Py7zIO-compatible in-memory writer."""

    def __init__(self, factory: _SevenZipMemoryFactory, *, keep: bool) -> None:
        self._factory = factory
        self._keep = keep
        self._buffer = bytearray()
        self._position = 0
        self._size = 0
        self._lock = threading.Lock()

    def write(self, payload: bytes | bytearray) -> int:
        raw = bytes(payload)
        with self._lock:
            end = self._position + len(raw)
            growth = max(0, end - self._size)
            self._factory.reserve(growth)
            if self._keep:
                if end > self._factory.max_member_bytes:
                    raise ValueError("archive_member_budget")
                if end > len(self._buffer):
                    self._buffer.extend(b"\0" * (end - len(self._buffer)))
                self._buffer[self._position : end] = raw
            self._position = end
            self._size = max(self._size, end)
            return len(raw)

    def read(self, size: int | None = None) -> bytes:
        with self._lock:
            wanted = self._size - self._position if size is None or size < 0 else min(size, self._size - self._position)
            if wanted <= 0 or not self._keep:
                return b""
            output = bytes(self._buffer[self._position : self._position + wanted])
            self._position += wanted
            return output

    def seek(self, offset: int, whence: int = 0) -> int:
        with self._lock:
            if whence == 0:
                position = offset
            elif whence == 1:
                position = self._position + offset
            elif whence == 2:
                position = self._size + offset
            else:
                raise ValueError("archive_seek_whence")
            if position < 0:
                raise ValueError("archive_seek_negative")
            self._position = position
            return position

    def flush(self) -> None:
        return None

    def size(self) -> int:
        return self._size

    def getvalue(self) -> bytes:
        with self._lock:
            return bytes(self._buffer[: self._size]) if self._keep else b""


class _SevenZipMemoryFactory:
    """WriterFactory-compatible global budget for py7zr extraction."""

    def __init__(self, *, max_member_bytes: int, max_total_bytes: int) -> None:
        self.max_member_bytes = max_member_bytes
        self.max_total_bytes = max_total_bytes
        self.products: dict[str, _SevenZipMemoryBuffer] = {}
        self._total = 0
        self._lock = threading.Lock()

    def create(self, filename: str) -> _SevenZipMemoryBuffer:
        name = str(filename)
        if _safe_archive_name(name) is None:
            raise ValueError("archive_path_traversal")
        buffer = _SevenZipMemoryBuffer(self, keep=True)
        self.products[name] = buffer
        return buffer

    def reserve(self, size: int) -> None:
        if size <= 0:
            return
        with self._lock:
            if self._total + size > self.max_total_bytes:
                raise ValueError("archive_uncompressed_budget")
            self._total += size


class _VisibleHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._hidden = 0
        self._parts: list[str] = []
        self.links = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() in {"script", "style", "noscript"}:
            self._hidden += 1
        if tag.casefold() == "a":
            self.links += 1
        if tag.casefold() in {"p", "div", "br", "li", "h1", "h2", "h3", "tr"}:
            self._parts.append("\n")
        del attrs

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() in {"script", "style", "noscript"} and self._hidden:
            self._hidden -= 1
        if tag.casefold() in {"p", "div", "li", "tr"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden and data.strip():
            self._parts.append(html.unescape(data.strip()) + " ")

    def text(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", "".join(self._parts)).strip()


def _render_tabular(raw: str, *, delimiter: str | None, limits: UniversalExtractionLimits) -> tuple[str, int, int]:
    sample = raw[:64_000]
    dialect = csv.excel_tab if delimiter == "\t" else csv.Sniffer().sniff(sample, delimiters=",;\t|")
    reader = csv.reader(io.StringIO(raw), dialect=dialect)
    rows: list[list[str]] = []
    cells = 0
    columns = 0
    for row in reader:
        if len(rows) >= limits.max_rows or cells + len(row) > limits.max_cells:
            break
        normalized = [str(value)[:4_000] for value in row]
        rows.append(normalized)
        cells += len(normalized)
        columns = max(columns, len(normalized))
    rendered = "\n".join("\t".join(value.replace("\n", " ") for value in row) for row in rows)
    return rendered, len(rows), columns


def _render_notebook(value: object, *, limits: UniversalExtractionLimits) -> tuple[str, int]:
    if not isinstance(value, dict) or not isinstance(value.get("cells"), list):
        raise ValueError("notebook_invalid")
    parts = []
    for index, cell in enumerate(value["cells"][: limits.max_rows]):
        if not isinstance(cell, dict):
            continue
        kind = str(cell.get("cell_type", "unknown"))
        source = cell.get("source", [])
        body = "".join(str(item) for item in source) if isinstance(source, list) else str(source)
        parts.append(f"## Celda {index + 1} ({kind})\n{body}")
        outputs = cell.get("outputs", [])
        if kind == "code" and isinstance(outputs, list):
            snippets = []
            for output in outputs[:20]:
                if not isinstance(output, dict):
                    continue
                text = output.get("text")
                if isinstance(text, list):
                    snippets.append("".join(str(item) for item in text))
                elif isinstance(text, str):
                    snippets.append(text)
            if snippets:
                parts.append("Salida:\n" + "\n".join(snippets))
    return "\n\n".join(parts), len(parts)


def _strip_rtf(raw: str) -> str:
    rendered = re.sub(r"\\'[0-9a-fA-F]{2}", "?", raw)
    rendered = re.sub(r"\\(?:par|line)\b", "\n", rendered)
    rendered = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", rendered)
    return re.sub(r"[{}]", "", rendered).strip()


def _decode_text(raw: bytes) -> tuple[str, str, bool]:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16", False
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(encoding), encoding, False
        except UnicodeDecodeError:
            continue
    try:
        module = importlib.import_module("charset_normalizer")
        best = module.from_bytes(raw).best()
        if best is not None:
            return str(best), str(best.encoding or "detected"), False
    except (ImportError, RuntimeError, ValueError):
        pass
    return raw.decode("utf-8", errors="replace"), "utf-8-replacement", True


def _toml_loads() -> Callable[[str], object] | None:
    for parser_module in ("tomllib", "tomli"):
        try:
            parser = importlib.import_module(parser_module)
        except ImportError:
            continue
        return cast(Callable[[str], object], parser.loads)
    return None


def _json_shape(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return {"records": 1, "columns": len(value)}
    if isinstance(value, list):
        columns = max((len(item) for item in value if isinstance(item, dict)), default=0)
        return {"records": len(value), "columns": columns}
    return {"records": 1, "columns": 1}


def _safe_archive_name(name: str) -> str | None:
    candidate = str(name).replace("\\", "/")
    pure = PurePosixPath(candidate)
    if (
        pure.is_absolute()
        or not candidate
        or "\x00" in candidate
        or any(part in {"", ".", ".."} for part in pure.parts)
    ):
        return None
    if re.match(r"^[A-Za-z]:", candidate):
        return None
    return "/".join(pure.parts)[:512]


def _validate_archive_totals(
    values: Iterable[_ArchiveMember],
    limits: UniversalExtractionLimits,
) -> None:
    total = 0
    for name, plain, compressed, _loader, _is_encrypted in values:
        if _safe_archive_name(name) is None or plain < 0 or compressed < 0:
            raise ValueError("archive_member_invalid")
        total += plain
        if total > limits.max_archive_uncompressed_bytes:
            raise ValueError("archive_uncompressed_budget")
        if compressed == 0 and plain > 0 or compressed > 0 and plain / compressed > limits.max_archive_ratio:
            raise ValueError("archive_ratio_budget")


def _read_zip_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    if info.file_size > limit:
        raise ValueError("archive_member_budget")
    with archive.open(info, "r") as handle:
        payload = handle.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("archive_member_budget")
    return payload


def _read_tar_member(archive: tarfile.TarFile, info: tarfile.TarInfo, limit: int) -> bytes:
    if info.size > limit:
        raise ValueError("archive_member_budget")
    handle = archive.extractfile(info)
    if handle is None:
        return b""
    with handle:
        payload = handle.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("archive_member_budget")
    return payload


def _payload_loader(payload: bytes) -> Callable[[], bytes]:
    def load() -> bytes:
        return payload

    return load


def _bounded_read(stream: BinaryIO, limit: int) -> bytes:
    stream.seek(0)
    payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("input_budget")
    return payload


def _bound(value: str, max_chars: int) -> tuple[str, bool]:
    if len(value) <= max_chars:
        return value, False
    return value[:max_chars] + "\n\n[contenido truncado]", True


def _metadata_result(
    mime_type: str,
    extractor: str,
    metadata: dict[str, object],
    reason: str,
    status: str = "metadata_only",
    *,
    warnings: tuple[str, ...] = (),
) -> UniversalExtraction:
    text = "\n".join(f"{key}: {value}" for key, value in metadata.items())
    return UniversalExtraction(text, extractor, mime_type, metadata, reason, status, warnings)


def _cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        from nexo.file_extraction import FileExtractionCancelled

        raise FileExtractionCancelled("Extraccion cancelada")
