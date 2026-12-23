"""Workspace authority for commands, independent of human approval."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from nexo.cancellation import cancellation_scope, current_cancel_event
from nexo.test_evidence_history import MUTATING_ACTIONS
from nexo.workspace_locks import WorkspaceLock, WorkspaceLockStateError

if TYPE_CHECKING:
    from nexo.tools import AgentToolRegistry, ToolResult

TRUSTED_TOOL_SOURCES = frozenset(
    {"agent_runtime", "runtime_job", "turn_prepass", "mission_controller", "command_context"}
)
_TEST_TOOLS = frozenset({"run_tests", "run_relevant_tests", "run_full_test_suite"})
_CONTEXT_TOOLS = frozenset({"read_file", "read_many_files", "search_repo", "retrieve_context", "list_dir"})
COMMAND_TOOLS = _TEST_TOOLS | {"run_command"}
TurnValidationAction = tuple[str, str, str, dict[str, object]]


@dataclass
class TurnTestWorkspace:
    job_id: str
    lock_result: object | None
    lock_required: bool
    actions: list[TurnValidationAction] = field(default_factory=list)

    def record(self, name: str, action_id: str, result: ToolResult) -> None:
        kind = "run_tests" if name in _TEST_TOOLS else name
        if kind != "run_tests" and kind not in MUTATING_ACTIONS and kind not in _CONTEXT_TOOLS:
            return
        metadata = (
            {
                key: result.artifacts[key]
                for key in ("command", "cwd", "returncode", "timed_out")
                if key in result.artifacts
            }
            if kind == "run_tests"
            else {}
        )
        status = "failed" if result.blocked_reason == "workspace_lock_lost" else result.status
        self.actions.append((kind, action_id, status, metadata))


_TURN_LOCK: ContextVar[TurnTestWorkspace | None] = ContextVar("turn_test_lock", default=None)


def current_turn_test_workspace() -> TurnTestWorkspace | None:
    return _TURN_LOCK.get()


@contextmanager
def turn_test_workspace(job_id: str, lock_result: object | None, *, lock_required: bool) -> Iterator[TurnTestWorkspace]:
    """Vincula las pruebas del turno al lock emitido para su job en el runtime."""
    state = TurnTestWorkspace(job_id, lock_result, lock_required)
    token = _TURN_LOCK.set(state)
    try:
        yield state
    finally:
        _TURN_LOCK.reset(token)


@dataclass
class CommandFence:
    failure: ToolResult | None = None
    lost: bool = False


def _blocked(name: str, reason: str) -> ToolResult:
    from nexo.tools import ToolResult

    return ToolResult(
        name, "blocked", "El comando no conserva autoridad de escritura sobre el workspace.", blocked_reason=reason
    )


@contextmanager
def command_workspace_fence(
    registry: AgentToolRegistry,
    name: str,
    *,
    source: str,
    job_id: str,
    lock_result: object | None,
    lock_required: bool,
) -> Iterator[CommandFence]:
    state = CommandFence()
    if name not in COMMAND_TOOLS:
        yield state
        return
    locks = registry.workspace_locks
    turn_lock = current_turn_test_workspace() if source == "turn_tool_loop" and name in _TEST_TOOLS else None
    if turn_lock is not None:
        job_id, lock_result, lock_required = turn_lock.job_id, turn_lock.lock_result, turn_lock.lock_required
    trusted_job = (turn_lock is not None or source in TRUSTED_TOOL_SOURCES) and bool(job_id)
    owner = job_id if trusted_job else f"command-{uuid4().hex}"
    borrowed: tuple[WorkspaceLock, ...] = ()
    fence: tuple[WorkspaceLock, ...] = ()
    try:
        with locks.mutation_guard():
            if trusted_job and (lock_required or lock_result is not None):
                if not locks.validate_write_access(job_id, targets=("*",), lock_result=lock_result):
                    state.failure = _blocked(name, "workspace_lock_fence_required")
            borrowed = tuple(
                lock
                for lock in locks.list_locks()
                if lock.owner_job_id == owner and lock.mode == "write" and lock.target in {"*", ".", "**"}
            )
            if state.failure is None:
                acquired = locks.acquire(job_id=owner, targets=("*",), mode="write", action_type=name, lease_seconds=30)
                if not acquired.ok:
                    state.failure = _blocked(name, "workspace_locked")
                fence = borrowed or acquired.acquired
            else:
                fence = ()
    except (OSError, WorkspaceLockStateError):
        state.failure = _blocked(name, "lock_check_failed")
    if state.failure is not None:
        yield state
        return
    parent_cancel = current_cancel_event()
    cancelled, stop = threading.Event(), threading.Event()
    if parent_cancel is not None and parent_cancel.is_set():
        cancelled.set()

    def watch() -> None:
        renew_at = time.monotonic() + 0.5
        while not stop.wait(0.05):
            if parent_cancel is not None and parent_cancel.is_set():
                cancelled.set()
                return
            if time.monotonic() < renew_at:
                continue
            try:
                renewed = locks.heartbeat_job(owner, lock_result=fence, lease_seconds=30)
            except Exception:
                renewed = None
            if renewed is None:
                state.lost = True
                cancelled.set()
                return
            renew_at = time.monotonic() + 0.5

    watcher = threading.Thread(target=watch, name="nexo-command-fence", daemon=True)
    watcher.start()
    try:
        with cancellation_scope(cancelled):
            yield state
    finally:
        stop.set()
        watcher.join(timeout=2)
        try:
            if not locks.validate_write_access(owner, targets=("*",), lock_result=fence):
                state.lost = True
        finally:
            if not borrowed:
                locks.release_job(owner, lock_result=fence)
