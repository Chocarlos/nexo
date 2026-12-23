"""Bounded facts from this execution; never prompts, paths, or previous results."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from nexo.modes import MODE_PROMPTS
from nexo.provider_egress import EgressApprovalRequired
from nexo.provider_egress_journal import audit_dispatch
from nexo.redaction import redact_sensitive_text

CLOUD_DATA_CATEGORIES = ("prompt_text", "conversation_context", "attachments")
CLOUD_ROUTING_STATUSES = ("none", "returned", "unconfirmed", "awaiting_approval")


def identifier(value: object, fallback: str = "unknown") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,511}", value):
        return fallback
    if (
        ":/" in value
        or ".." in value
        or re.search(r"(?:^|/)(?:home|users|tmp|var|etc|private|opt|root)(?:/|$)", value, re.I)
    ):
        return fallback
    if re.search(r"\b(?:bearer|token|api[_-]?key|authorization|password|secret|credential)\b", value, re.I):
        return fallback
    return value


@dataclass
class _Attempt:
    alias: str
    model_id: str
    cloud: bool
    categories: tuple[str, ...]
    outcome: str = "unconfirmed"


@dataclass
class RoutingTrace:
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _active: bool = True
    _chain: list[str] = field(default_factory=list)
    _reasons: list[str] = field(default_factory=list)
    _categories: set[str] = field(default_factory=set)
    _cloud_states: set[str] = field(default_factory=set)
    _pending_cloud: int = 0
    _pending_categories: dict[int, tuple[str, ...]] = field(default_factory=dict)
    _last_model: str = "none"
    _mode: str | None = None
    _requested: str = "unknown"
    _count: int = 0
    _truncated: bool = False

    def focus(self, mode: str, requested: object) -> None:
        with self._lock:
            if self._active and mode in MODE_PROMPTS:
                self._mode = mode
                self._requested = identifier(requested)

    def selection(self, reason: str) -> None:
        with self._lock:
            if self._active and reason:
                if len(self._reasons) < 8:
                    clean = redact_sensitive_text(reason, 500)
                    self._reasons.append(clean if clean == reason else "Detalle de seleccion omitido por privacidad.")
                    if len(reason) > 500:
                        self._truncated = True
                else:
                    self._truncated = True

    def begin(self, attempt: _Attempt) -> None:
        with self._lock:
            if not self._active:
                return
            self._count += 1
            if attempt.cloud:
                self._pending_cloud += 1
                if len(self._pending_categories) < 64:
                    self._pending_categories[id(attempt)] = attempt.categories
                else:
                    self._truncated = True
            self._last_model = attempt.model_id
            if len(self._chain) < 64:
                self._chain.append(attempt.alias)
            else:
                self._truncated = True

    def finish(self, attempt: _Attempt, outcome: str) -> None:
        with self._lock:
            if not self._active:
                return
            if attempt.cloud:
                self._pending_cloud -= 1
                self._pending_categories.pop(id(attempt), None)
                self._cloud_states.add(outcome)
                if outcome != "awaiting_approval":
                    self._categories.update(attempt.categories)

    def seal(self) -> dict[str, object]:
        with self._lock:
            self._active = False
            states = self._cloud_states | ({"unconfirmed"} if self._pending_cloud else set())
            categories = self._categories | {c for group in self._pending_categories.values() for c in group}
            cloud_status = next((s for s in ("unconfirmed", "returned", "awaiting_approval") if s in states), "none")
            return {
                "requested_model_id": self._requested,
                "effective_model_id": self._last_model,
                "fallback_chain": self._chain.copy(),
                "reasons": self._reasons.copy(),
                "cloud_used": bool(states - {"awaiting_approval"}),
                "cloud_status": cloud_status,
                "data_sent": [c for c in CLOUD_DATA_CATEGORIES if c in categories],
                "effective_mode": self._mode,
                "mode_observed": self._mode is not None,
                "call_count": self._count,
                "truncated": self._truncated,
            }


_current: ContextVar[RoutingTrace | None] = ContextVar("model_routing_trace", default=None)


@contextmanager
def capture_routing() -> Iterator[RoutingTrace]:
    trace = RoutingTrace()
    token = _current.set(trace)
    try:
        yield trace
    finally:
        trace.seal()
        _current.reset(token)


def current_trace() -> RoutingTrace | None:
    return _current.get()


def record_focus(mode: str, requested: object = None) -> None:
    if (trace := _current.get()) is not None:
        trace.focus(mode, requested)


def record_selection(reason: str) -> None:
    if (trace := _current.get()) is not None:
        trace.selection(reason)


@contextmanager
def model_dispatch(
    *,
    alias: str,
    provider: str,
    model: str,
    cloud: bool,
    destination: str,
    messages: Sequence[object],
    attachments: bool,
    audit_path: Path | None = None,
    grant_expires_at: float | None = None,
) -> Iterator[None]:
    with audit_dispatch(
        audit_path,
        provider=provider,
        model=model,
        cloud=cloud,
        destination=destination,
        grant_expires_at=grant_expires_at,
        has_messages=bool(messages),
        has_context=len(messages) > 1,
        attachments=attachments,
    ):
        trace = _current.get()
        if trace is None:
            yield
            return
        categories = ["prompt_text"] if messages else []
        if len(messages) > 1:
            categories.append("conversation_context")
        if attachments:
            categories.append("attachments")
        attempt = _Attempt(identifier(alias), f"{identifier(provider)}:{identifier(model)}", cloud, tuple(categories))
        trace.begin(attempt)
        try:
            yield
        except EgressApprovalRequired:
            trace.finish(attempt, "awaiting_approval")
            raise
        except BaseException:
            trace.finish(attempt, "unconfirmed")
            raise
        else:
            trace.finish(attempt, "returned")
