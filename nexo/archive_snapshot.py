"""ZIP privado y estable: verificar e instalar los mismos bytes, con RAM acotada."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, cast


class _SeekableBinaryStream:
    """Adaptador minimo para SpooledTemporaryFile en Python < 3.11 (zipfile exige seekable)."""

    def __init__(self, stream: object) -> None:
        self._stream = stream

    def seekable(self) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class _ZipSnapshot(tempfile.SpooledTemporaryFile[bytes]):
    # zipfile requiere seekable(), que SpooledTemporaryFile incorporo en 3.11.
    def seekable(self) -> bool:
        if self.closed:
            raise ValueError("El snapshot ZIP esta cerrado.")
        return True


@contextmanager
def archive_snapshot(path: Path) -> Iterator[tuple[BinaryIO, str]]:
    """Copia una sola lectura del origen; derrama a un temporal privado sobre 8 MiB.

    El hash pertenece a la copia que se entrega al lector ZIP. Renombrar,
    truncar o reemplazar el origen despues no cambia los bytes autorizados.
    El descriptor y el temporal se cierran tambien en rutas de error.
    """
    with _ZipSnapshot(max_size=8 * 1024 * 1024, mode="w+b") as snapshot:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                snapshot.write(chunk)
        snapshot.seek(0)
        exposed = snapshot if hasattr(snapshot, "seekable") else _SeekableBinaryStream(snapshot)
        yield cast(BinaryIO, exposed), digest.hexdigest()
