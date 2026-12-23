"""Coincidencia entre cancelacion y publicacion de un lote de adjuntos."""

from __future__ import annotations

import threading
from collections.abc import Callable


class AttachmentStageCancellation(threading.Event):
    """Lineariza una solicitud de cancelacion con el inicio de la publicacion."""

    def __init__(self) -> None:
        super().__init__()
        self._publication_lock = threading.Lock()
        self._publishing = False

    def request_cancel(self) -> bool:
        with self._publication_lock:
            if self._publishing:
                return False
            self.set()
            return True

    def begin_publication(self) -> bool:
        with self._publication_lock:
            if self.is_set():
                return False
            self._publishing = True
            return True


CancellationProbe = threading.Event | Callable[[], bool]


def cancelled(probe: CancellationProbe | None) -> bool:
    if probe is None:
        return False
    if isinstance(probe, threading.Event):
        return probe.is_set()
    return bool(probe())


def may_publish(probe: CancellationProbe | None) -> bool:
    if isinstance(probe, AttachmentStageCancellation):
        return probe.begin_publication()
    return not cancelled(probe)
