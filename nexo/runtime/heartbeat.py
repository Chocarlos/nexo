"""Heartbeat y revocacion cooperativa de la autoridad de un worker."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from nexo.workspace_locks import WorkspaceLockStateError

LOGGER = logging.getLogger(__name__)


def start_runtime_lock_heartbeat(
    runtime: Any,
    job_id: str,
    *,
    generation: int,
    ttl_seconds: float,
    lock_lost: threading.Event,
    workspace_lock_result: object | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    interval = max(0.02, ttl_seconds / 3)

    def lost() -> None:
        if stop.is_set():
            return
        lock_lost.set()
        if cancel_event is not None:
            cancel_event.set()
        runtime._emit_runtime_lock_lost(job_id, generation)

    def heartbeat() -> None:
        last_renewed = time.monotonic()
        while not stop.wait(interval):
            try:
                renewed = runtime.job_store.renew_runtime_lock(job_id, runtime.runtime_id, generation)
            except TimeoutError:
                LOGGER.warning("heartbeat: guard ocupado al renovar el lock de %s; reintento", job_id)
                if time.monotonic() - last_renewed <= ttl_seconds:
                    continue
                renewed = None
            if renewed is None:
                lost()
                return
            last_renewed = time.monotonic()
            if workspace_lock_result is not None:
                try:
                    renewed_workspace = runtime.workspace_locks.heartbeat_job(job_id, lock_result=workspace_lock_result)
                except WorkspaceLockStateError as exc:
                    LOGGER.warning("Heartbeat de workspace lock fallo para job %s: %s", job_id, exc)
                    renewed_workspace = None
                if renewed_workspace is None:
                    lost()
                    return

    thread = threading.Thread(target=heartbeat, name=f"nexo-runtime-lock-{job_id[:12]}", daemon=True)
    thread.start()
    return stop, thread
