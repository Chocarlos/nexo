"""Pool global thread-safe de operaciones conversacionales del bridge."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

import nexo.bridge.protocol as protocol

_T = TypeVar("_T")

StartCallback = Callable[[], None]
ChangeCallback = Callable[["PoolSnapshot"], None]


@dataclass(frozen=True)
class PoolOperation:
    conversation_id: str
    operation_id: str
    start: StartCallback

    def __post_init__(self) -> None:
        protocol.validate_conversation_id(self.conversation_id)
        if not self.operation_id.strip():
            raise ValueError("operation_id es obligatorio")


@dataclass(frozen=True)
class PoolSubmission:
    accepted: bool
    state: str
    queued_position: int = 0


@dataclass(frozen=True)
class PoolSnapshot:
    parallelism: int
    active: tuple[dict[str, str], ...]
    queued: tuple[dict[str, Any], ...]
    recovery: tuple[dict[str, str], ...] = ()
    revision: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "parallelism": self.parallelism,
            "active": [dict(item) for item in self.active],
            "queued": [dict(item) for item in self.queued],
            "recovery": [dict(item) for item in self.recovery],
            "revision": self.revision,
        }


class ConversationRuntimePool:
    """Limita concurrencia global y preserva FIFO entre conversaciones.

    El pool nunca ejecuta callbacks bajo su lock. Un submit inmediato devuelve
    ``running`` y el caller arranca el callback despues de emitir ACK; los
    callbacks drenados desde cola se arrancan fuera del lock.
    """

    def __init__(
        self,
        parallelism: int = protocol.DEFAULT_PARALLELISM,
        *,
        restored_state: Mapping[str, object] | None = None,
        on_change: ChangeCallback | None = None,
    ) -> None:
        restored = dict(restored_state or {})
        raw_limit = restored.get("parallelism", parallelism)
        try:
            selected_limit = protocol.validate_parallelism(raw_limit)
        except ValueError:
            selected_limit = protocol.DEFAULT_PARALLELISM
        self._parallelism = selected_limit
        self._lock = threading.RLock()
        self._idle = threading.Condition(self._lock)
        self._active: dict[str, PoolOperation] = {}
        self._waiting_delegation: dict[str, PoolOperation] = {}
        self._reserved_child_loans: dict[str, str] = {}
        self._cancelled_delegations: set[str] = set()
        self._queue: deque[PoolOperation] = deque()
        self._closed = False
        self._revision = 0
        self._on_change = on_change
        self._recovery = _restore_interrupted(restored)

    @property
    def parallelism(self) -> int:
        with self._lock:
            return self._parallelism

    def submit(self, operation: PoolOperation) -> PoolSubmission:
        with self._lock:
            if self._closed:
                return PoolSubmission(False, protocol.RUNTIME_INTERRUPTED)
            if self._has_conversation_unlocked(operation.conversation_id):
                return PoolSubmission(False, protocol.EVT_BUSY)
            is_loaned_child = operation.conversation_id in self._reserved_child_loans
            can_start_now = (
                len(self._active) < self._parallelism
                if is_loaned_child
                else self._used_capacity_unlocked() < self._parallelism
            )
            if can_start_now:
                self._active[operation.conversation_id] = operation
                result = PoolSubmission(True, protocol.RUNTIME_RUNNING)
            else:
                self._queue.append(operation)
                result = PoolSubmission(True, protocol.RUNTIME_QUEUED, len(self._queue))
            self._revision += 1
            snapshot = self._snapshot_unlocked()
        self._notify(snapshot)
        return result

    def complete(self, conversation_id: str, operation_id: str) -> bool:
        operations: list[PoolOperation] = []
        with self._lock:
            current = self._active.get(conversation_id)
            if current is None or current.operation_id != operation_id:
                return False
            self._active.pop(conversation_id, None)
            if conversation_id not in self._reserved_child_loans:
                operations = self._drain_unlocked()
            self._revision += 1
            snapshot = self._snapshot_unlocked()
            self._idle.notify_all()
        self._notify(snapshot)
        self._start_operations(operations)
        return True

    def cancel_waiting_delegation(self, conversation_id: str) -> bool:
        with self._lock:
            if conversation_id not in self._waiting_delegation:
                return False
            self._cancelled_delegations.add(conversation_id)
            return True

    def run_delegated_with_slot_loan(
        self,
        parent_conversation_id: str,
        child_conversation_id: str,
        work: Callable[[], _T],
    ) -> _T:
        """Cede cooperativamente el slot activo del padre al hijo (anti-deadlock parallelism=1)."""
        if parent_conversation_id == child_conversation_id:
            raise ValueError("Un hilo no puede prestarse su propio slot")
        snapshot: PoolSnapshot | None = None
        parent_held = False
        with self._lock:
            if self._closed:
                raise RuntimeError("Pool cerrado")
            if child_conversation_id in self._reserved_child_loans:
                raise RuntimeError("El hilo destino ya tiene un prestamo de slot activo")
            parent_op = self._active.pop(parent_conversation_id, None)
            if parent_op is not None:
                parent_held = True
                self._waiting_delegation[parent_conversation_id] = parent_op
                self._reserved_child_loans[child_conversation_id] = parent_conversation_id
                self._revision += 1
                snapshot = self._snapshot_unlocked()
        if snapshot is not None:
            self._notify(snapshot)
        try:
            return work()
        finally:
            if parent_held:
                operations: list[PoolOperation] = []
                end_snapshot: PoolSnapshot | None = None
                with self._lock:
                    if self._reserved_child_loans.get(child_conversation_id) == parent_conversation_id:
                        self._reserved_child_loans.pop(child_conversation_id, None)
                    waiting_op = self._waiting_delegation.pop(parent_conversation_id, None)
                    was_cancelled = parent_conversation_id in self._cancelled_delegations
                    self._cancelled_delegations.discard(parent_conversation_id)
                    if waiting_op is not None and not self._closed and not was_cancelled:
                        if parent_conversation_id not in self._active:
                            self._active[parent_conversation_id] = waiting_op
                    else:
                        operations = self._drain_unlocked()
                    self._revision += 1
                    end_snapshot = self._snapshot_unlocked()
                    self._idle.notify_all()
                if end_snapshot is not None:
                    self._notify(end_snapshot)
                if operations:
                    self._start_operations(operations)

    def cancel_queued(self, conversation_id: str, operation_id: str = "") -> bool:
        with self._lock:
            kept: deque[PoolOperation] = deque()
            removed = False
            while self._queue:
                operation = self._queue.popleft()
                matches = operation.conversation_id == conversation_id and (
                    not operation_id or operation.operation_id == operation_id
                )
                if matches and not removed:
                    removed = True
                    continue
                kept.append(operation)
            self._queue = kept
            if not removed:
                return False
            self._revision += 1
            snapshot = self._snapshot_unlocked()
            self._idle.notify_all()
        self._notify(snapshot)
        return True

    def set_parallelism(self, parallelism: int) -> PoolSnapshot:
        selected = protocol.validate_parallelism(parallelism)
        operations: list[PoolOperation] = []
        with self._lock:
            self._parallelism = selected
            operations = self._drain_unlocked()
            self._revision += 1
            snapshot = self._snapshot_unlocked()
            self._idle.notify_all()
        self._notify(snapshot)
        self._start_operations(operations)
        return snapshot

    def has_operation(self, conversation_id: str) -> bool:
        with self._lock:
            return self._has_conversation_unlocked(conversation_id)

    def state_for(self, conversation_id: str) -> str:
        with self._lock:
            if conversation_id in self._active:
                return protocol.RUNTIME_RUNNING
            if conversation_id in self._waiting_delegation:
                return "waiting_delegation"
            if any(item.conversation_id == conversation_id for item in self._queue):
                return protocol.RUNTIME_QUEUED
            return protocol.RUNTIME_IDLE

    def snapshot(self) -> PoolSnapshot:
        with self._lock:
            return self._snapshot_unlocked()

    def clear_recovery(self) -> None:
        with self._lock:
            self._recovery = ()
            self._revision += 1
            snapshot = self._snapshot_unlocked()
        self._notify(snapshot)

    def close(self, *, notify: bool = True) -> tuple[PoolOperation, ...]:
        with self._lock:
            if self._closed:
                return ()
            self._closed = True
            queued = tuple(self._queue)
            recovery = list(self._recovery)
            recovery.extend(
                {
                    "conversation_id": operation.conversation_id,
                    "operation_id": operation.operation_id,
                    "status": protocol.RUNTIME_INTERRUPTED,
                    "prior_status": protocol.RUNTIME_RUNNING,
                }
                for operation in (*self._active.values(), *self._waiting_delegation.values())
            )
            recovery.extend(
                {
                    "conversation_id": operation.conversation_id,
                    "operation_id": operation.operation_id,
                    "status": protocol.RUNTIME_INTERRUPTED,
                    "prior_status": protocol.RUNTIME_QUEUED,
                }
                for operation in queued
            )
            unique = {(item["conversation_id"], item["operation_id"]): item for item in recovery}
            self._recovery = tuple(unique.values())
            self._queue.clear()
            self._revision += 1
            snapshot = self._snapshot_unlocked()
            self._idle.notify_all()
        if notify:
            self._notify(snapshot)
        return queued

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._idle:
            while self._active or self._queue or self._waiting_delegation:
                if deadline is None:
                    self._idle.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
            return True

    def _used_capacity_unlocked(self) -> int:
        pending_loans = sum(1 for cid in self._reserved_child_loans if cid not in self._active)
        return len(self._active) + pending_loans

    def _has_conversation_unlocked(self, conversation_id: str) -> bool:
        return (
            conversation_id in self._active
            or conversation_id in self._waiting_delegation
            or any(operation.conversation_id == conversation_id for operation in self._queue)
        )

    def _drain_unlocked(self) -> list[PoolOperation]:
        operations: list[PoolOperation] = []
        while not self._closed and self._queue and self._used_capacity_unlocked() < self._parallelism:
            operation = self._queue.popleft()
            self._active[operation.conversation_id] = operation
            operations.append(operation)
        return operations

    def _snapshot_unlocked(self) -> PoolSnapshot:
        active = tuple(
            {"conversation_id": operation.conversation_id, "operation_id": operation.operation_id}
            for operation in self._active.values()
        )
        queued = tuple(
            {
                "conversation_id": operation.conversation_id,
                "operation_id": operation.operation_id,
                "position": position,
            }
            for position, operation in enumerate(self._queue, start=1)
        )
        return PoolSnapshot(self._parallelism, active, queued, self._recovery, self._revision)

    def _notify(self, snapshot: PoolSnapshot) -> None:
        if self._on_change is not None:
            try:
                self._on_change(snapshot)
            except Exception:
                # El cambio del pool ya fue comprometido bajo lock. Un sink de
                # observabilidad/persistencia defectuoso no puede convertirlo
                # en una operacion fantasma ni abortar shutdown.
                pass

    def _start_operations(self, operations: list[PoolOperation]) -> None:
        for operation in operations:
            try:
                operation.start()
            except Exception:
                self.complete(operation.conversation_id, operation.operation_id)


def _restore_interrupted(state: Mapping[str, object]) -> tuple[dict[str, str], ...]:
    recovered: list[dict[str, str]] = []
    for key, prior_state in (("active", protocol.RUNTIME_RUNNING), ("queued", protocol.RUNTIME_QUEUED)):
        raw_items = state.get(key, ())
        if not isinstance(raw_items, (list, tuple)):
            continue
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            try:
                conversation_id = protocol.validate_conversation_id(item.get("conversation_id"))
            except ValueError:
                continue
            try:
                operation_id = protocol.validate_operation_id(item.get("operation_id"))
            except ValueError:
                continue
            recovered.append(
                {
                    "conversation_id": conversation_id,
                    "operation_id": operation_id,
                    "status": protocol.RUNTIME_INTERRUPTED,
                    "prior_status": prior_state,
                }
            )
    raw_recovery = state.get("recovery", ())
    if isinstance(raw_recovery, (list, tuple)):
        for item in raw_recovery:
            if not isinstance(item, Mapping):
                continue
            try:
                conversation_id = protocol.validate_conversation_id(item.get("conversation_id"))
            except ValueError:
                continue
            try:
                operation_id = protocol.validate_operation_id(item.get("operation_id"))
            except ValueError:
                continue
            prior_status = str(item.get("prior_status", "") or protocol.RUNTIME_RUNNING)
            if prior_status in {protocol.RUNTIME_RUNNING, protocol.RUNTIME_QUEUED}:
                recovered.append(
                    {
                        "conversation_id": conversation_id,
                        "operation_id": operation_id,
                        "status": protocol.RUNTIME_INTERRUPTED,
                        "prior_status": prior_status,
                    }
                )
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for item in recovered:
        unique[(item["conversation_id"], item["operation_id"])] = item
    return tuple(unique.values())
