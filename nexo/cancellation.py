from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager


class OperationCancelled(BaseException):
    """Control flow for cooperative turn cancellation.

    It intentionally follows the same BaseException strategy as modern
    cancellation primitives so broad ``except Exception`` provider fallbacks do
    not reinterpret a user cancellation as a provider failure.
    """


_STATE = threading.local()


@contextmanager
def cancellation_scope(cancel_event: threading.Event) -> Iterator[None]:
    previous = getattr(_STATE, "cancel_event", None)
    _STATE.cancel_event = cancel_event
    try:
        raise_if_cancelled()
        yield
    finally:
        _STATE.cancel_event = previous


def current_cancel_event() -> threading.Event | None:
    event = getattr(_STATE, "cancel_event", None)
    return event if isinstance(event, threading.Event) else None


def raise_if_cancelled() -> None:
    event = current_cancel_event()
    if event is not None and event.is_set():
        raise OperationCancelled
