"""Redacted observation pages with a turn-local lifetime and storage budget."""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING
from uuid import uuid4

from nexo.cancellation import raise_if_cancelled
from nexo.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from nexo.tools import ToolResult, ToolSpec

MAX_OBSERVATION_STORE_BYTES = 4 * 1024 * 1024
_MAX_RECORDS = 128
_DEFAULT_TTL_SECONDS = 600.0
_MAX_READ_CHARS = 1_800
_MAX_PATTERN_CHARS = 128
_MAX_MATCHES = 8
_SEARCH_CHARS = 256 * 1024
OBSERVATION_TOOL_NAMES = frozenset({"read_tool_output", "grep_tool_output"})


@dataclass(frozen=True)
class ObservationRef:
    obs_id: str
    chars: int
    bytes: int
    retained_bytes: int


@dataclass(frozen=True)
class _Observation:
    ref: ObservationRef
    payload: bytes
    expires: float
    digest: bytes


class TurnObservationStore:
    def __init__(
        self,
        *,
        max_bytes: int = MAX_OBSERVATION_STORE_BYTES,
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not 1 <= max_bytes <= MAX_OBSERVATION_STORE_BYTES or ttl_seconds <= 0:
            raise ValueError("Limites invalidos para el almacen de observaciones.")
        self.max_bytes = max_bytes
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._records: OrderedDict[str, _Observation] = OrderedDict()
        self._ids_by_digest: dict[bytes, str] = {}
        self._size = 0

    def retain(self, text: str) -> ObservationRef:
        redacted = redact_sensitive_text(text)
        payload = redacted.encode("utf-8", errors="replace")
        digest = hashlib.sha256(payload).digest()
        now = self._clock()
        for obs_id, record in tuple(self._records.items()):
            if record.expires <= now:
                self._remove(obs_id)
        previous = self._ids_by_digest.get(digest)
        if previous is not None:
            self._records.move_to_end(previous)
            return self._records[previous].ref
        # Drop a partial UTF-8 codepoint at the storage boundary.
        retained = payload[: self.max_bytes].decode("utf-8", errors="ignore").encode("utf-8")
        while self._size + len(retained) > self.max_bytes or len(self._records) >= _MAX_RECORDS:
            self._remove(next(iter(self._records)))
        obs_id = f"obs_{uuid4().hex[:24]}"
        ref = ObservationRef(obs_id, len(redacted), len(payload), len(retained))
        self._records[obs_id] = _Observation(ref, retained, now + self.ttl_seconds, digest)
        self._ids_by_digest[digest] = obs_id
        self._size += len(retained)
        return ref

    def get(self, obs_id: str) -> str | None:
        if not isinstance(obs_id, str) or len(obs_id) != 28 or not obs_id.startswith("obs_"):
            return None
        record = self._records.get(obs_id)
        if record is None:
            return None
        if record.expires <= self._clock():
            self._remove(obs_id)
            return None
        self._records.move_to_end(obs_id)
        return record.payload.decode("utf-8")

    def clear(self) -> None:
        self._records.clear()
        self._ids_by_digest.clear()
        self._size = 0

    def _remove(self, obs_id: str) -> None:
        record = self._records.pop(obs_id)
        self._ids_by_digest.pop(record.digest)
        self._size -= len(record.payload)


_ACTIVE: ContextVar[TurnObservationStore | None] = ContextVar("nexo_turn_observations", default=None)


@contextmanager
def observation_scope() -> Iterator[TurnObservationStore]:
    store = TurnObservationStore()
    token = _ACTIVE.set(store)
    try:
        yield store
    finally:
        store.clear()
        _ACTIVE.reset(token)


def retain_observation(text: str) -> ObservationRef | None:
    store = _ACTIVE.get()
    return store.retain(text) if store is not None else None


def _observation_text(obs_id: str) -> str | None:
    raise_if_cancelled()
    store = _ACTIVE.get()
    return store.get(obs_id) if store is not None else None


def _missing(tool: str) -> ToolResult:
    from nexo.tools import ToolResult

    return ToolResult(
        tool,
        "blocked",
        "Observacion desconocida, expirada o fuera del turno actual. Usa el resumen previo si esta disponible.",
        blocked_reason="observation_unavailable",
    )


def _check_integer(value: int, name: str, lower: int, upper: int) -> None:
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{name} debe ser un entero entre {lower} y {upper}.")


def read_tool_output(obs_id: str, offset: int = 0, limit: int = _MAX_READ_CHARS) -> ToolResult:
    from nexo.tools import ToolResult

    _check_integer(offset, "offset", 0, MAX_OBSERVATION_STORE_BYTES)
    _check_integer(limit, "limit", 1, _MAX_READ_CHARS)
    text = _observation_text(obs_id)
    if text is None:
        return _missing("read_tool_output")
    page = text[offset : offset + limit]
    next_offset = offset + len(page) if offset + len(page) < len(text) else None
    notice = f"\n[Siguiente offset: {next_offset}]" if next_offset is not None else ""
    return ToolResult(
        "read_tool_output", "ok", f"{page}{notice}", {"offset": offset, "next_offset": next_offset, "chars": len(text)}
    )


def grep_tool_output(obs_id: str, pattern: str, offset: int = 0, limit: int = _MAX_MATCHES) -> ToolResult:
    from nexo.tools import ToolResult

    _check_integer(offset, "offset", 0, MAX_OBSERVATION_STORE_BYTES)
    _check_integer(limit, "limit", 1, _MAX_MATCHES)
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= _MAX_PATTERN_CHARS:
        raise ValueError(f"pattern debe contener entre 1 y {_MAX_PATTERN_CHARS} caracteres.")
    text = _observation_text(obs_id)
    if text is None:
        return _missing("grep_tool_output")
    matches: list[dict[str, object]] = []
    page_end = min(len(text), offset + _SEARCH_CHARS)
    end = min(len(text), page_end + len(pattern) - 1)
    position = offset
    while position < page_end and len(matches) < limit:
        raise_if_cancelled()
        found = text.find(pattern, position, end)
        if found < 0 or found >= page_end:
            position = page_end
            break
        snippet = text[max(0, found - 40) : found + len(pattern) + 40]
        matches.append({"offset": found, "excerpt": snippet.replace("\n", " ")})
        position = found + len(pattern)
    next_offset = position if position < len(text) else None
    lines = [f"{item['offset']}: {item['excerpt']}" for item in matches] or ["Sin coincidencias en esta pagina."]
    if next_offset is not None:
        lines.append(f"[Siguiente offset: {next_offset}]")
    return ToolResult("grep_tool_output", "ok", "\n".join(lines), {"matches": matches, "next_offset": next_offset})


def observation_tool_specs() -> tuple[ToolSpec, ...]:
    from nexo.tools import ToolSpec

    page = {"obs_id": "string", "offset": "int?", "limit": "int?"}
    return (
        ToolSpec(
            "read_tool_output",
            "Lee una pagina de una observacion del turno por obs_id. offset cuenta caracteres desde 0.",
            "READ_ONLY",
            input_schema=dict(page),
            handler=read_tool_output,
            http_exposed=False,
        ),
        ToolSpec(
            "grep_tool_output",
            "Busca texto literal en una observacion del turno. Usa next_offset para continuar.",
            "READ_ONLY",
            input_schema={**page, "pattern": "string"},
            handler=grep_tool_output,
            http_exposed=False,
        ),
    )
