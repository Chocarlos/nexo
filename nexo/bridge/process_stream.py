"""One scoped, cancellable process-output subscription per BridgeSession."""

from __future__ import annotations

import threading
import weakref
from typing import Any

from nexo.bridge.mission_extras import _text
from nexo.commands.proc_commands import background_process_manager


class ProcessStream:
    def __init__(self, session: Any, stream_id: str) -> None:
        self.stream_id = stream_id
        self.runner = session.engine.shell_runner
        self._session = weakref.ref(session)
        self._lock = threading.RLock()
        self._active = True
        manager = background_process_manager(self.runner, session.engine.project_context.profile.data_dir)
        self._unsubscribe = manager.output.subscribe(self._receive)

    def _receive(self, payload: dict[str, Any]) -> None:
        with self._lock:
            session = self._session()
            if not self._active or session is None:
                return
            if session.engine.shell_runner is not self.runner:
                self.close()
                return
            session._emit(
                {
                    "type": "proc.output",
                    "stream_id": self.stream_id,
                    "proc_id": _text(payload["proc_id"], 128),
                    "sequence": payload["sequence"],
                    "lines": [_text(line, 1000) for line in payload["lines"]],
                    "dropped": payload["dropped"],
                    "state": payload["state"],
                    "exit_code": payload["exit_code"],
                }
            )

    def close(self) -> None:
        with self._lock:
            self._active = False
        self._unsubscribe()


def reserve(session: Any, stream_id: str, *, subscribe: bool) -> int | None:
    """Record arrival order before the deferred executor can reorder requests."""
    with session._lock:
        if not subscribe and session._process_stream_requested != stream_id:
            return None
        session._process_stream_requested = stream_id if subscribe else None
        session._process_stream_sequence += 1
        return int(session._process_stream_sequence)


def configure(session: Any, stream_id: str, *, subscribe: bool, sequence: int | None) -> bool:
    with session._process_stream_lock:
        return _configure(session, stream_id, subscribe=subscribe, sequence=sequence)


def _configure(session: Any, stream_id: str, *, subscribe: bool, sequence: int | None) -> bool:
    with session._lock:
        if sequence is None or sequence != session._process_stream_sequence:
            return False
        if session._closed:
            raise ValueError("La conversacion esta cerrada")
        previous = session._process_stream
        if (
            subscribe
            and previous is not None
            and previous.stream_id == stream_id
            and previous.runner is session.engine.shell_runner
        ):
            return True
        session._process_stream = None
    if previous is not None:
        previous.close()
    if not subscribe:
        return False
    with session._lock:
        if sequence != session._process_stream_sequence:
            return False
        if session._closed:
            raise ValueError("La conversacion esta cerrada")
        session._process_stream = ProcessStream(session, stream_id)
    return True
