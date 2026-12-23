"""Ejecuta ``POST /tick`` fuera de la hebra HTTP (ProjectMem #0001).

El servidor HTTP local atiende con una sola hebra. Si ``runtime.tick()`` corre
dentro de la peticion y un paso del runtime tarda (llamada a modelo, shell), toda
la API queda congelada. Este worker corre el tick en un hilo daemon, espera un
plazo acotado y deja que la peticion responda 202 si el tick sigue en curso.
Ticks pedidos mientras otro esta en curso se fusionan con el que ya corre.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

LOGGER = logging.getLogger(__name__)

TICK_WAIT_SECONDS = 2.0
# Espera acotada al cerrar: un paso largo (modelo, shell) no debe colgar el apagado.
TICK_CLOSE_WAIT_SECONDS = 5.0


class _TickRun:
    def __init__(self, tick: Callable[[], Any]) -> None:
        # Cada ejecucion fija el tick con el que nacio: un rebind posterior no la altera.
        self.tick = tick
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class CoalescingTickWorker:
    """Corre ``tick()`` en un hilo daemon; peticiones concurrentes comparten el mismo tick."""

    def __init__(self, tick: Callable[[], Any]) -> None:
        self._tick = tick
        self._lock = threading.Lock()
        self._current: _TickRun | None = None
        self._runs: set[_TickRun] = set()
        self._closed = False

    def rebind(self, tick: Callable[[], Any]) -> None:
        """Apunta los ticks futuros a ``tick`` (cambio de proyecto).

        Un tick ya en curso termina contra el runtime anterior, pero deja de ser
        fusionable: la siguiente peticion arranca un tick nuevo sobre ``tick``.
        """
        with self._lock:
            if tick == self._tick:
                # Mismo runtime (p.ej. resync tras un open_as_project fallido): el
                # tick en curso sigue siendo fusionable; no se lanza otro en paralelo.
                return
            self._tick = tick
            self._current = None

    def request(self, wait_seconds: float = TICK_WAIT_SECONDS) -> tuple[bool, Any]:
        """Lanza un tick (o se une al que corre) y espera hasta ``wait_seconds``.

        Devuelve ``(True, snapshot)`` si el tick termino en el plazo o
        ``(False, None)`` si sigue en curso. Re-lanza el error del tick.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("el servidor HTTP se esta cerrando")
            run = self._current
            if run is None or run.done.is_set():
                run = _TickRun(self._tick)
                self._current = run
                self._runs.add(run)
                threading.Thread(target=self._execute, args=(run,), name="nexo-http-tick", daemon=True).start()
        if not run.done.wait(wait_seconds):
            return False, None
        if run.error is not None:
            raise run.error
        return True, run.result

    def close(self, wait_seconds: float = TICK_CLOSE_WAIT_SECONDS) -> bool:
        """Rechaza ticks nuevos y espera, acotado, al tick en curso.

        Devuelve True si no queda tick en curso. Si vence el plazo, el tick sigue
        en su hilo daemon y se registra un aviso en vez de colgar el apagado.
        """
        with self._lock:
            self._closed = True
            pending = [run for run in self._runs if not run.done.is_set()]
        deadline = time.monotonic() + max(0.0, wait_seconds)
        if all(run.done.wait(max(0.0, deadline - time.monotonic())) for run in pending):
            return True
        LOGGER.warning("cierre HTTP: el tick en curso no termino en %.1f s; sigue en segundo plano", wait_seconds)
        return False

    def _execute(self, run: _TickRun) -> None:
        try:
            run.result = run.tick()
        except BaseException as exc:  # noqa: BLE001 - se re-lanza en la hebra HTTP que espera
            run.error = exc
            LOGGER.warning("tick HTTP fallo: %s", exc.__class__.__name__)
        finally:
            run.done.set()
            with self._lock:
                self._runs.discard(run)
