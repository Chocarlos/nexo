"""Immutable skill restrictions local to one turn or job execution."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from nexo.skills.loader import SkillRecord


@dataclass(frozen=True)
class SkillExecutionScope:
    root: Path
    records: tuple[SkillRecord, ...]
    mode: str = "ANY"
    job_id: str = ""
    invalid_reason: str = ""
    allowed_tools: tuple[str, ...] | None = None


_SCOPES: ContextVar[tuple[SkillExecutionScope, ...]] = ContextVar("nexo_skill_scopes", default=())


def current_skill_scopes() -> tuple[SkillExecutionScope, ...]:
    return _SCOPES.get()


def current_skill_ids() -> tuple[str, ...]:
    scopes = current_skill_scopes()
    return tuple(record.manifest.skill_id for record in scopes[-1].records) if scopes else ()


@contextmanager
def skill_scopes(scopes: tuple[SkillExecutionScope, ...]) -> Iterator[None]:
    # Appending preserves a parent's restrictions, including approved retries.
    token = _SCOPES.set((*current_skill_scopes(), *scopes))
    try:
        yield
    finally:
        _SCOPES.reset(token)
