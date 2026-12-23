"""Bounded process output fanout, independent of any UI or transport."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from nexo.redaction import redact_sensitive_text

MAX_OUTPUT_CHARS = 4096
MAX_OUTPUT_LINES = 32
MAX_LINE_CHARS = 1000
MAX_OUTPUT_PROCESSES = 24
COALESCE_SECONDS = 0.15
LOGGER = logging.getLogger(__name__)


class ProcessOutput:
    def __init__(self) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._listeners: dict[object, Callable[[dict[str, Any]], None]] = {}
        self._pending: dict[str, dict[str, Any]] = {}
        self._worker: threading.Thread | None = None
        self._sequence = 0

    def subscribe(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        key = object()
        with self._condition:
            self._listeners[key] = callback
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="nexo-process-output", daemon=True)
                self._worker.start()

        def unsubscribe() -> None:
            with self._condition:
                self._listeners.pop(key, None)
                worker = self._worker if not self._listeners else None
                self._condition.notify_all()
            if worker is not None and worker is not threading.current_thread():
                worker.join(timeout=1)

        return unsubscribe

    def append(self, proc_id: str, line: str) -> None:
        self._put(proc_id, redact_sensitive_text(line))

    def finish(self, proc_id: str, state: str, exit_code: int | None) -> None:
        self._put(proc_id, None, state=state, exit_code=exit_code)

    def _put(self, proc_id: str, line: str | None, *, state: str = "running", exit_code: int | None = None) -> None:
        with self._condition:
            if not self._listeners:
                return
            if proc_id not in self._pending and len(self._pending) >= MAX_OUTPUT_PROCESSES:
                return
            item = self._pending.setdefault(proc_id, {"proc_id": proc_id, "lines": [], "dropped": 0})
            if line is not None:
                if len(line) > MAX_LINE_CHARS:
                    line = line[: MAX_LINE_CHARS - 1] + "…"
                    item["dropped"] += 1
                item["lines"].append(line)
                while len(item["lines"]) > MAX_OUTPUT_LINES or sum(map(len, item["lines"])) > MAX_OUTPUT_CHARS:
                    item["lines"].pop(0)
                    item["dropped"] += 1
            item.update(state=state, exit_code=exit_code)
            self._condition.notify_all()

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._listeners and not self._pending:
                    self._condition.wait()
                if not self._listeners:
                    self._pending.clear()
                    self._worker = None
                    return
                # Notifications from producers do not extend the fixed window.
                self._condition.wait_for(lambda: not self._listeners, timeout=COALESCE_SECONDS)
                if not self._listeners:
                    continue
                pending = tuple(self._pending.values())
                self._pending.clear()
                for item in pending:
                    self._sequence += 1
                    item["sequence"] = self._sequence
                listeners = tuple(self._listeners.items())
            for item in pending:
                for key, callback in listeners:
                    with self._condition:
                        if self._listeners.get(key) is not callback:
                            continue
                    try:
                        callback({**item, "lines": list(item["lines"])})
                    except Exception:  # noqa: BLE001 - a slow/broken consumer cannot kill pipe draining
                        LOGGER.debug("Fallo del observador de salida de proceso")

    def close(self) -> None:
        with self._condition:
            self._listeners.clear()
            self._condition.notify_all()
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=1)
