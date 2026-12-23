"""Immutable, execution-local restrictions; approval never broadens them."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import ParamSpec, TypeVar

from nexo.action_contracts import FILE_MUTATION_ACTIONS, normalize_action_kind
from nexo.mission_mode import MissionMode

_P = ParamSpec("_P")
_T = TypeVar("_T")
READONLY_MODES = frozenset({MissionMode.EXPLORE, MissionMode.PLAN, MissionMode.REVIEW})
WRITE_MODES = frozenset({"BUILD", "DEBUG", "AUTONOMOUS"})
_EFFECT_ACTIONS = FILE_MUTATION_ACTIONS | {
    "run_command",
    "run_read_only_command",
    "run_tests",
    "run_relevant_tests",
    "run_full_test_suite",
    "run_lsp_check",
    "verify_patch",
    "rollback_patch",
    "restore_patch",
    "repair_patch",
    "add_working_directory",
    "open_as_project",
}
_READONLY_TOOL_PASSTHROUGH = frozenset(
    {
        "delegate_subagents",
        "goto_definition",
        "find_references",
        "workspace_symbols",
        "document_symbols",
        "summarize_changes",
        "summarize_validation",
        "detect_project_type",
        "summarize_project",
        "read_tool_output",
        "grep_tool_output",
        "thread_list",
        "thread_read",
    }
)
DENIAL = "mission_mode_read_only"
DENIAL_MESSAGE = "El modo actual permite lectura y propuestas; cambia a Construir para ejecutar efectos."


@dataclass(frozen=True)
class ExecutionCapabilities:
    mode: str = ""
    read_only: bool = False


_UNRESTRICTED = ExecutionCapabilities()
_CURRENT: ContextVar[ExecutionCapabilities | None] = ContextVar("nexo_execution_capabilities", default=None)


def current_capabilities() -> ExecutionCapabilities:
    return _CURRENT.get() or _UNRESTRICTED


@contextmanager
def capability_scope(mode: object = None, *, artifacts: Mapping[str, object] | None = None) -> Iterator[None]:
    parent = current_capabilities()
    artifacts = artifacts or {}
    raw = mode if mode is not None else artifacts.get("mission_mode")
    selected = ""
    restricted = artifacts.get("execution_read_only") is True
    if raw:
        try:
            parsed = raw if isinstance(raw, MissionMode) else MissionMode.from_value(raw)
            selected = parsed.value
            restricted = restricted or parsed in READONLY_MODES
        except ValueError:
            # Invalid persisted jobs do not regain write authority after restart.
            selected, restricted = "INVALID", True
    cap = (
        parent if parent.read_only or (not selected and not restricted) else ExecutionCapabilities(selected, restricted)
    )
    token = _CURRENT.set(cap)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def effect_denial(action: str, *, side_effects: bool = False) -> str:
    if not current_capabilities().read_only:
        return ""
    if side_effects:
        return DENIAL
    if action in _READONLY_TOOL_PASSTHROUGH:
        return ""
    return DENIAL if normalize_action_kind(action) in _EFFECT_ACTIONS else ""


def require_effects(*, origin_mode: str = "") -> None:
    current = current_capabilities()
    if current.read_only or (origin_mode and current.mode not in WRITE_MODES):
        raise PermissionError(f"{DENIAL}: {DENIAL_MESSAGE}")


def bounded_turn(function: Callable[_P, _T]) -> Callable[_P, _T]:
    @wraps(function)
    def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        intent = kwargs.get("classified_intent")
        mode = kwargs.get("mission_mode") or getattr(intent, "mission_mode", None)
        origin = getattr(kwargs.get("approved_plan"), "origin_mode", "")
        if origin and current_capabilities().mode not in WRITE_MODES:
            mode = origin
        with capability_scope(mode):
            return function(*args, **kwargs)

    return wrapped


def bounded_job(function: Callable[_P, _T]) -> Callable[_P, _T]:
    @wraps(function)
    def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        job = args[1] if len(args) > 1 else kwargs.get("job")
        artifacts = getattr(job, "artifacts", {})
        with capability_scope(artifacts=artifacts if isinstance(artifacts, Mapping) else {}):
            return function(*args, **kwargs)

    return wrapped
