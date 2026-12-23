from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.storage import JsonlStore

LOGGER = logging.getLogger(__name__)
JsonDict = dict[str, Any]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class AgentEvent:
    event_type: str
    source: str
    payload: JsonDict = field(default_factory=dict)
    job_id: str = ""
    severity: str = "info"
    # Datos exclusivamente efimeros para superficies locales. No forman parte
    # de to_dict(), por lo que nunca llegan al JsonlStore ni a replay().
    ephemeral_payload: JsonDict = field(default_factory=dict, compare=False, repr=False)
    event_id: str = field(default_factory=lambda: f"evt_{uuid4().hex[:12]}")
    created_at: str = field(default_factory=_now)

    def to_dict(self) -> JsonDict:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "source": self.source,
            "job_id": self.job_id,
            "payload": self.payload,
            "created_at": self.created_at,
            "severity": self.severity,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> AgentEvent:
        return cls(
            event_id=str(payload.get("event_id", "")) or f"evt_{uuid4().hex[:12]}",
            event_type=str(payload.get("event_type", "")),
            source=str(payload.get("source", "")),
            job_id=str(payload.get("job_id", "")),
            payload=dict(payload.get("payload", {}) if isinstance(payload.get("payload"), dict) else {}),
            created_at=str(payload.get("created_at", "")) or _now(),
            severity=str(payload.get("severity", "info") or "info"),
        )


class EventBus:
    def __init__(self, *, store: JsonlStore | None = None) -> None:
        self.store = store
        self._subscribers: dict[str, list[Callable[[AgentEvent], None]]] = {}
        # Los emisores viven en hilos del runtime (tick, scheduler) mientras
        # suscriptores como la TUI se dan de alta/baja desde el hilo principal.
        self._subscribers_lock = threading.RLock()

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> EventBus:
        return cls(store=JsonlStore(data_dir / "events.jsonl"))

    def subscribe(self, event_type: str, handler: Callable[[AgentEvent], None]) -> None:
        with self._subscribers_lock:
            self._subscribers.setdefault(event_type, []).append(handler)

    def unsubscribe(self, event_type: str, handler: Callable[[AgentEvent], None]) -> bool:
        """Remove a previously subscribed handler. Returns False if absent."""
        with self._subscribers_lock:
            handlers = self._subscribers.get(event_type, [])
            try:
                handlers.remove(handler)
            except ValueError:
                return False
            if not handlers:
                self._subscribers.pop(event_type, None)
            return True

    def emit(self, event: AgentEvent) -> AgentEvent:
        if self.store:
            try:
                payload = event.to_dict()
                payload["payload"] = _redact_persisted_payload(event.payload)
                self.store.append(payload)
            except Exception:
                LOGGER.exception(
                    "EventBus store append failed for event_type=%s event_id=%s",
                    event.event_type,
                    event.event_id,
                )
        with self._subscribers_lock:
            handlers = tuple(self._subscribers.get(event.event_type, ())) + tuple(self._subscribers.get("*", ()))
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                LOGGER.exception(
                    "EventBus subscriber failed for event_type=%s event_id=%s",
                    event.event_type,
                    event.event_id,
                )
        return event

    def replay(self, event_type: str | None = None) -> tuple[AgentEvent, ...]:
        if not self.store:
            return ()
        events = tuple(AgentEvent.from_dict(row) for row in self.store.read_all() if row.get("event_type"))
        if event_type is None:
            return events
        return tuple(event for event in events if event.event_type == event_type)


def _redact_persisted_payload(value: Any) -> Any:
    """Redacta telemetria persistente sin degradar eventos efimeros de UI."""

    from nexo.redaction import redact_sensitive_text

    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, dict):
        return {str(key): _redact_persisted_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_persisted_payload(item) for item in value]
    return value
