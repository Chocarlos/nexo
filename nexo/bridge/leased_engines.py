"""Fabrica de engines del bridge con reserva anterior a su construccion."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexo.conversation_lease import ConversationLease, ConversationLeaseBusy


@dataclass
class _Entry:
    lease: ConversationLease
    engine_alive: bool = False
    borrowers: int = 0


class LeasedEngineFactory:
    def __init__(self, build: Callable[[str], Any], data_root: Path) -> None:
        self._build = build
        self.data_root = data_root
        self._lock = threading.RLock()
        self._leases: dict[str, _Entry] = {}
        self._bootstrap: tuple[str, Any] | None = None
        self._closed = False

    def prime(self, conversation_id: str) -> Any:
        with self._lock:
            engine = self(conversation_id)
            self._bootstrap = (conversation_id, engine)
            return engine

    def __call__(self, conversation_id: str) -> Any:
        with self._lock:
            if self._closed:
                raise RuntimeError("Fabrica de engines cerrada")
            if self._bootstrap is not None and self._bootstrap[0] == conversation_id:
                _, engine = self._bootstrap
                self._bootstrap = None
                return engine
            entry = self._leases.get(conversation_id)
            if entry is not None and entry.engine_alive:
                raise ConversationLeaseBusy("La conversacion ya tiene un engine vivo")
            if entry is None:
                entry = _Entry(ConversationLease.acquire(self.data_root, conversation_id))
                self._leases[conversation_id] = entry
            entry.engine_alive = True
            try:
                engine = self._build(conversation_id)
            except BaseException:
                self.release(conversation_id)
                raise
            return engine

    def release(self, conversation_id: str) -> None:
        with self._lock:
            entry = self._leases.get(conversation_id)
            if entry is not None:
                entry.engine_alive = False
                self._release_if_unused(conversation_id, entry)

    def _release_if_unused(self, conversation_id: str, entry: _Entry) -> None:
        if not entry.engine_alive and not entry.borrowers:
            del self._leases[conversation_id]
            entry.lease.close()

    @contextmanager
    def guard(self, conversation_id: str) -> Iterator[None]:
        # Los prestadores conservan la reserva aunque el cierre del engine ocurra
        # en otro hilo. No retener el mutex mientras se esperan workers al borrar.
        with self._lock:
            entry = self._leases.get(conversation_id)
            if entry is None:
                entry = _Entry(ConversationLease.acquire(self.data_root, conversation_id))
                self._leases[conversation_id] = entry
            entry.borrowers += 1
        try:
            yield
        finally:
            with self._lock:
                entry.borrowers -= 1
                self._release_if_unused(conversation_id, entry)

    def close_unused(self) -> None:
        with self._lock:
            self._closed = True
            if self._bootstrap is None:
                return
            conversation_id, engine = self._bootstrap
            close = getattr(engine, "close", None)
            if callable(close):
                close()
            self._bootstrap = None
            self.release(conversation_id)

    def is_foreign(self, conversation_id: str) -> bool:
        try:
            with self.guard(conversation_id):
                return False
        except ConversationLeaseBusy:
            return True
