"""Propietario exclusivo de una conversacion mientras su engine sigue vivo.

El centinela vive fuera del scope: borrar una conversacion no cambia la identidad
del lock. No hay takeover por TTL; un proceso vivo conserva su lease hasta cerrar.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
from pathlib import Path
from typing import BinaryIO

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.conversation_scope import validate_conversation_id
from nexo.file_lock import _lock_file, _unlock_file
from nexo.storage import harden_directory

_LOCK = threading.RLock()
_OWNED: set[Path] = set()


class ConversationLeaseBusy(RuntimeError):
    """Otra instancia ya hospeda la conversacion."""


class ConversationLease:
    def __init__(self, path: Path, handle: BinaryIO) -> None:
        self.path = path
        self._handle: BinaryIO | None = handle

    @classmethod
    def acquire(cls, data_root: Path, conversation_id: str) -> ConversationLease:
        conversation_id = validate_conversation_id(conversation_id)
        root = data_root.resolve() / "conversation-leases"
        if is_link_or_reparse_point(root):
            raise OSError("El directorio de leases no puede ser un enlace")
        root.mkdir(parents=True, exist_ok=True)
        harden_directory(root)
        # casefold mantiene una sola autoridad tambien en sistemas case-sensitive.
        path = root / f"{conversation_id.casefold()}.lock"
        with _LOCK:
            if path in _OWNED:
                raise ConversationLeaseBusy("La conversacion esta abierta en otra instancia; abre otra conversacion")
            if is_link_or_reparse_point(path):
                raise OSError("El lease no puede ser un enlace")
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            handle = os.fdopen(os.open(path, flags, 0o600), "r+b")
            try:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise OSError("El lease debe ser un archivo regular")
                _lock_file(handle, blocking=False)
            except OSError as exc:
                handle.close()
                if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise ConversationLeaseBusy(
                        "La conversacion esta abierta en otra instancia; abre otra conversacion"
                    ) from exc
                raise
            except BaseException:
                handle.close()
                raise
            _OWNED.add(path)
            return cls(path, handle)

    def close(self) -> None:
        with _LOCK:
            handle = self._handle
            if handle is None:
                return
            self._handle = None
            try:
                _unlock_file(handle)
            finally:
                handle.close()
                _OWNED.discard(self.path)
