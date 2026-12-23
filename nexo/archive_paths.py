"""Validacion portable de nombres de miembros ZIP y copia acotada anti-ZipBomb."""

from __future__ import annotations

import os
import re
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# Nombres de dispositivo de Windows (incluye CONIN$/CONOUT$ de la consola y
# CLOCK$; COM0/LPT0 figuran como reservados en la documentacion de Win32).
_RESERVED_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"})

_ZIP_CHUNK_BYTES = 64 * 1024  # 64 KiB
_RATIO_GRACE_BYTES = 32 * 1024  # Evita falsos positivos en archivos pequenos (<= 32 KiB)


@dataclass(frozen=True)
class ZipExtractionLimits:
    """Topes reales de extraccion para paquetes ZIP."""

    max_members: int
    max_member_bytes: int
    max_total_bytes: int
    max_ratio: int = 100


def zip_stream_size(bundle: zipfile.ZipFile) -> int | None:
    """Tamano real en bytes del stream ZIP subyacente si permite seek."""
    fp = getattr(bundle, "fp", None)
    if fp is None or not callable(getattr(fp, "seek", None)) or not callable(getattr(fp, "tell", None)):
        return None
    try:
        current = int(fp.tell())
        fp.seek(0, os.SEEK_END)
        total = int(fp.tell())
        fp.seek(current, os.SEEK_SET)
        return max(0, total)
    except OSError:
        return None


def validate_zip_member_count(members: Sequence[zipfile.ZipInfo], limits: ZipExtractionLimits) -> None:
    """Verifica que el ZIP no supere el tope maximo de miembros."""
    if len(members) > limits.max_members:
        raise ValueError("el archivo excede el numero maximo de miembros permitido")


def _stream_zip_member(
    bundle: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    sink: Callable[[bytes], object],
    *,
    limits: ZipExtractionLimits,
    total_written: int = 0,
    archive_bytes: int | None = None,
) -> int:
    member_written = 0
    running_total = total_written
    raw_compressed = max(0, int(getattr(info, "compress_size", 0) or 0))
    effective_compressed = min(raw_compressed, archive_bytes) if archive_bytes is not None else raw_compressed

    with bundle.open(info) as source:
        while True:
            chunk = source.read(_ZIP_CHUNK_BYTES)
            if not chunk:
                break
            chunk_len = len(chunk)
            member_written += chunk_len
            running_total += chunk_len
            if member_written > limits.max_member_bytes:
                raise ValueError(f"el archivo excede el tamano maximo por miembro: {info.filename}")
            if running_total > limits.max_total_bytes:
                raise ValueError("el archivo excede el tamano total descomprimido permitido")
            if member_written > 0 and effective_compressed == 0:
                raise ValueError(f"ratio de compresion invalido en miembro: {info.filename}")
            if member_written > _RATIO_GRACE_BYTES and member_written > effective_compressed * limits.max_ratio:
                raise ValueError(f"el archivo excede el ratio maximo de compresion: {info.filename}")
            if (
                archive_bytes is not None
                and running_total > _RATIO_GRACE_BYTES
                and (archive_bytes <= 0 or running_total > archive_bytes * limits.max_ratio)
            ):
                raise ValueError("el archivo excede el ratio total de compresion permitido")
            sink(chunk)
    return member_written


def copy_zip_member_bounded(
    bundle: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    destination: Path,
    *,
    limits: ZipExtractionLimits,
    total_written: int = 0,
    archive_bytes: int | None = None,
) -> int:
    """Extrae un miembro ZIP por bloques de 64 KiB con contabilidad real.

    Ignora ``info.file_size`` y acota ``info.compress_size`` al tamano real del
    archivo cuando se conoce, imponiendo topes por miembro, total descomprimido
    y ratio de compresion (<= ``limits.max_ratio``:1). Si falla, elimina el
    archivo destino parcial antes de propagar ``ValueError``.
    """
    try:
        with destination.open("wb") as sink:
            return _stream_zip_member(
                bundle,
                info,
                sink.write,
                limits=limits,
                total_written=total_written,
                archive_bytes=archive_bytes,
            )
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def read_zip_member_bounded(
    bundle: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
    max_ratio: int = 100,
    total_written: int = 0,
    max_total_bytes: int | None = None,
    archive_bytes: int | None = None,
) -> bytes:
    """Lee en memoria un miembro ZIP pequeno aplicando los mismos topes reales."""
    limits = ZipExtractionLimits(
        max_members=1,
        max_member_bytes=max_bytes,
        max_total_bytes=max_total_bytes if max_total_bytes is not None else total_written + max_bytes,
        max_ratio=max_ratio,
    )
    chunks: list[bytes] = []
    _stream_zip_member(
        bundle,
        info,
        chunks.append,
        limits=limits,
        total_written=total_written,
        archive_bytes=archive_bytes,
    )
    return b"".join(chunks)


def verify_zip_archive_bounds(
    bundle: zipfile.ZipFile,
    members: Sequence[zipfile.ZipInfo],
    *,
    limits: ZipExtractionLimits,
    archive_bytes: int | None = None,
) -> int:
    """Verifica el ZIP sin escribir a disco ni confiar en ``info.file_size``."""
    validate_zip_member_count(members, limits)
    resolved_archive_bytes = zip_stream_size(bundle) if archive_bytes is None else archive_bytes
    total_written = 0
    for info in members:
        if info.is_dir():
            continue
        total_written += _stream_zip_member(
            bundle,
            info,
            lambda _chunk: None,
            limits=limits,
            total_written=total_written,
            archive_bytes=resolved_archive_bytes,
        )
    return total_written


def safe_archive_member(name: str) -> Path:
    normalized = name.replace("\\", "/")
    path = Path(normalized)
    if (
        not normalized
        or normalized.startswith("/")
        or PurePosixPath(normalized).is_absolute()
        or path.is_absolute()
        or bool(path.anchor)
        or ".." in path.parts
        or ":" in normalized
    ):
        raise ValueError("el archivo contiene una ruta insegura")
    if any(part in {"", "."} for part in path.parts):
        raise ValueError("el archivo contiene una ruta invalida")
    for part in path.parts:
        if part.endswith((".", " ")):
            raise ValueError("el archivo contiene un nombre inseguro")
        device = part.split(".", 1)[0].upper().rstrip(" .")
        if device in _RESERVED_DEVICES or re.fullmatch(r"(?:COM|LPT)[0-9¹²³]", device):
            raise ValueError("el archivo contiene un nombre de dispositivo reservado")
    return Path(*path.parts)
