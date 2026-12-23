"""Serializacion de mutaciones del runtime entre hilos.

El runtime puede mutarse desde el hilo del daemon (`tick`) y desde el hilo del
servidor HTTP a la vez (modo `--daemon --http-port`). Estos metodos hacen
read-modify-write sobre el `JobStore` y sobre estado en memoria, asi que se
serializan con un `RLock` compartido (`self._mutation_lock`).
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

F = TypeVar("F", bound=Callable[..., object])

_lock_wait = threading.local()


class RuntimeBusyError(RuntimeError):
    """El runtime esta ocupado (otro hilo retiene ``_mutation_lock``) y se agoto la espera."""


@contextmanager
def bounded_lock_wait(seconds: float) -> Iterator[None]:
    """Acota, solo en el hilo actual, cuanto espera un metodo ``@synchronized``.

    Lo usa la hebra unica del servidor HTTP: si un tick largo retiene el lock,
    la peticion falla rapido con ``RuntimeBusyError`` en vez de congelar toda la
    API (ProjectMem #0001). Otros hilos (daemon de ticks) no cambian.
    """
    previous = getattr(_lock_wait, "seconds", None)
    _lock_wait.seconds = seconds
    try:
        yield
    finally:
        _lock_wait.seconds = previous


def synchronized(method: F) -> F:
    """Serializa el metodo bajo ``self._mutation_lock`` si existe.

    Reentrante (RLock): permite que un metodo sincronizado llame a otro en el
    mismo hilo (p.ej. ``tick()`` -> ``run_next()``). Si la instancia no tiene
    lock (mocks parciales en tests), se ejecuta sin serializar.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        lock = getattr(self, "_mutation_lock", None)
        if lock is None:
            return method(self, *args, **kwargs)
        limit = getattr(_lock_wait, "seconds", None)
        if limit is None:
            with lock:
                return method(self, *args, **kwargs)
        if not lock.acquire(timeout=limit):
            raise RuntimeBusyError("runtime ocupado: otra operacion retiene el lock; reintenta en unos segundos")
        try:
            return method(self, *args, **kwargs)
        finally:
            lock.release()

    return wrapper  # type: ignore[return-value]
