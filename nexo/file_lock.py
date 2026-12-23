"""Lock exclusivo del SO, reentrante en un hilo y compartido por ruta.

El centinela es estable: nunca se borra o reemplaza mientras pueda haber usuarios.
El SO libera el lock al morir el proceso. Si no se puede adquirir, no se ejecuta
la transaccion. En Windows, la espera acotada termina con OSError al agotarse.
"""

from __future__ import annotations

import errno
import math
import os
import stat
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from nexo.conversation_paths import is_link_or_reparse_point


@dataclass
class _Guard:
    mutex: threading.RLock = field(default_factory=threading.RLock)
    held: bool = False


_GUARDS_LOCK = threading.Lock()
_GUARDS: dict[Path, _Guard] = {}
_WINDOWS_LOCK_TIMEOUT = 10.0
_WINDOWS_LOCK_RETRY_INTERVAL = 0.015


def _lock_file(handle: BinaryIO, *, blocking: bool = True, windows_timeout: float = _WINDOWS_LOCK_TIMEOUT) -> None:
    handle.seek(0)
    if sys.platform != "win32":
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return

    import msvcrt

    fd = handle.fileno()
    if not blocking:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return

    if not math.isfinite(windows_timeout) or windows_timeout < 0:
        raise ValueError("windows_timeout debe ser un plazo finito y no negativo")
    deadline = time.perf_counter() + windows_timeout
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno != errno.EACCES:
                raise
            remaining = deadline - time.perf_counter()
            if remaining > 0:
                time.sleep(min(_WINDOWS_LOCK_RETRY_INTERVAL, remaining))
                if time.perf_counter() < deadline:
                    continue
            # Mantiene el errno que devolvía LK_LOCK cuando agotaba sus intentos.
            raise OSError(errno.EDEADLK, f"Plazo agotado al adquirir el lock ({windows_timeout:g} s)") from exc


def _unlock_file(handle: BinaryIO) -> None:
    handle.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def exclusive_file_lock(path: Path, *, windows_timeout: float = _WINDOWS_LOCK_TIMEOUT) -> Iterator[None]:
    """Adquiere el lock exclusivo del SO antes de ejecutar la transacción.

    En Windows, ``windows_timeout`` limita la espera por el lock del SO en
    segundos (10 por defecto). Cero permite un solo intento. En POSIX, la
    adquisición sigue siendo bloqueante.
    """
    # Canonicaliza el padre, no el centinela: resolverlo ocultaria un symlink.
    path = path.parent.resolve() / path.name
    with _GUARDS_LOCK:
        guard = _GUARDS.setdefault(path, _Guard())
    with guard.mutex:
        if guard.held:
            yield
            return
        if is_link_or_reparse_point(path):
            raise OSError("El centinela de bloqueo no puede ser un enlace")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o600), "r+b") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise OSError("El centinela de bloqueo debe ser un archivo regular")
            _lock_file(handle, windows_timeout=windows_timeout)
            guard.held = True
            try:
                yield
            finally:
                guard.held = False
                _unlock_file(handle)
