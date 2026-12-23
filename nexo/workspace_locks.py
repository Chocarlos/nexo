from __future__ import annotations

import json
import logging
import os
import posixpath
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

if os.name == "nt":  # pragma: no cover - platform branch
    import msvcrt

    fcntl = None
else:  # pragma: no cover - platform branch
    msvcrt = None
    try:
        import fcntl  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover
        fcntl = None

from nexo.storage import atomic_write_json

LOGGER = logging.getLogger(__name__)

READ = "read"
WRITE = "write"
LOCK_STATES = {
    "free",
    "locked_read",
    "locked_write",
    "conflict_pending",
    "waiting",
    "released",
    "expired",
    "merged",
    "cancelled",
    "force_released",
}

# Lock scope, inferred from the target shape.
SCOPE_FILE = "file"
SCOPE_FOLDER = "folder"
SCOPE_WORKSPACE = "workspace"

DEFAULT_LEASE_SECONDS = 3600  # orphan locks expire after 1h by default


class WorkspaceLockStateError(RuntimeError):
    """Raised when the lock file cannot be trusted for a mutating decision."""


def _coerce_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _format_ts(value: datetime) -> str:
    return _coerce_utc(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _format_ts(_utc_now())


def _parse_ts(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _coerce_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool | int | float | str):
        try:
            return int(value or default)
        except (TypeError, ValueError):
            return default
    return default


def scope_for_target(target: str) -> str:
    normalized = normalize_target(target)
    if not normalized or normalized in {".", "*", "**"}:
        return SCOPE_WORKSPACE
    # A target with no extension and no trailing file-ish segment is a folder.
    last = normalized.rsplit("/", 1)[-1]
    if "." not in last:
        return SCOPE_FOLDER
    return SCOPE_FILE


@dataclass(frozen=True)
class WorkspaceLock:
    target: str
    owner_job_id: str
    mode: str
    action_type: str = ""
    risk_class: str = ""
    state: str = "locked_write"
    created_at: str = field(default_factory=_now)
    expires_at: str = ""
    scope: str = ""
    heartbeat_at: str = ""
    generation: int = 0
    lock_token: str = ""

    def __post_init__(self) -> None:
        if not self.scope:
            object.__setattr__(self, "scope", scope_for_target(self.target))
        if not self.heartbeat_at:
            object.__setattr__(self, "heartbeat_at", self.created_at)
        if not self.expires_at:
            created = _parse_ts(self.created_at) or datetime.now(timezone.utc)
            object.__setattr__(self, "expires_at", _format_ts(created + timedelta(seconds=DEFAULT_LEASE_SECONDS)))

    @property
    def is_expired(self) -> bool:
        return self.is_expired_at(_utc_now())

    def is_expired_at(self, now: datetime) -> bool:
        deadline = _parse_ts(self.expires_at)
        if deadline is None:
            return False
        return _coerce_utc(now) >= deadline

    def to_dict(self, *, include_token: bool = True, now: datetime | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "target": self.target,
            "owner_job_id": self.owner_job_id,
            "mode": self.mode,
            "action_type": self.action_type,
            "risk_class": self.risk_class,
            "state": self.state,
            "scope": self.scope,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "heartbeat_at": self.heartbeat_at,
            "generation": int(self.generation),
            "expired": self.is_expired_at(now or _utc_now()),
        }
        if include_token:
            payload["lock_token"] = self.lock_token
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> WorkspaceLock:
        mode = str(payload.get("mode", WRITE)).lower()
        state = str(payload.get("state", "locked_write"))
        generation = _coerce_int(payload.get("generation", 0))
        return cls(
            target=normalize_target(str(payload.get("target", ""))),
            owner_job_id=str(payload.get("owner_job_id", "")),
            mode=READ if mode == READ else WRITE,
            action_type=str(payload.get("action_type", "")),
            risk_class=str(payload.get("risk_class", "")),
            state=state if state in LOCK_STATES else "conflict_pending",
            created_at=str(payload.get("created_at", "")) or _now(),
            expires_at=str(payload.get("expires_at", "")),
            scope=str(payload.get("scope", "")),
            heartbeat_at=str(payload.get("heartbeat_at", "")),
            generation=generation,
            lock_token=str(payload.get("lock_token", "")),
        )


@dataclass(frozen=True)
class LockAcquireResult:
    acquired: tuple[WorkspaceLock, ...] = ()
    conflicts: tuple[WorkspaceLock, ...] = ()
    state: str = "free"

    @property
    def ok(self) -> bool:
        return not self.conflicts

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "state": self.state,
            "acquired": [item.to_dict(include_token=True) for item in self.acquired],
            "conflicts": [item.to_dict(include_token=False) for item in self.conflicts],
        }


class WorkspaceLockManager:
    def __init__(
        self, lock_file: Path, *, clock: Callable[[], datetime] | None = None, create_parent: bool = True
    ) -> None:
        self.lock_file = lock_file
        self._create_parent = create_parent
        if create_parent:
            self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        self._guard_file = lock_file.with_suffix(f"{lock_file.suffix}.lock")
        self._thread_lock = threading.RLock()
        self._guard_state = threading.local()
        self._clock = clock or _utc_now

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> WorkspaceLockManager:
        return cls(data_dir / "workspace_locks.json")

    def _now_dt(self) -> datetime:
        return _coerce_utc(self._clock())

    def _now(self) -> str:
        return _format_ts(self._now_dt())

    def acquire(
        self,
        *,
        job_id: str,
        targets: tuple[str, ...],
        mode: str,
        action_type: str = "",
        risk_class: str = "",
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> LockAcquireResult:
        normalized_mode = READ if str(mode).lower() == READ else WRITE
        with self._exclusive_access(mutating=True):
            current, fence_generation = self._read_document()
            wanted = tuple(dict.fromkeys(normalize_target(target) for target in targets if normalize_target(target)))
            conflicts = tuple(
                lock
                for lock in current
                if lock.owner_job_id != job_id
                and _targets_overlap(lock.target, wanted)
                and _modes_conflict(lock.mode, normalized_mode)
                and lock.state in {"locked_read", "locked_write", "conflict_pending"}
            )
            if conflicts:
                return LockAcquireResult(conflicts=conflicts, state="conflict_pending")
            existing_by_key = {(lock.owner_job_id, lock.target, lock.mode): lock for lock in current}
            acquired: list[WorkspaceLock] = []
            mutated = False
            for target in wanted:
                key = (job_id, target, normalized_mode)
                existing = existing_by_key.get(key)
                now = self._now_dt()
                if existing is not None:
                    renewed = _renew_lock(existing, now=now, lease_seconds=lease_seconds)
                    current = [renewed if lock == existing else lock for lock in current]
                    mutated = True
                    continue
                fence_generation += 1
                expires = _format_ts(now + timedelta(seconds=max(1, lease_seconds)))
                lock = WorkspaceLock(
                    target=target,
                    owner_job_id=job_id,
                    mode=normalized_mode,
                    action_type=action_type,
                    risk_class=risk_class,
                    state="locked_read" if normalized_mode == READ else "locked_write",
                    created_at=_format_ts(now),
                    expires_at=expires,
                    heartbeat_at=_format_ts(now),
                    generation=fence_generation,
                    lock_token=uuid4().hex,
                )
                current.append(lock)
                acquired.append(lock)
                mutated = True
            if mutated:
                self._save(current, fence_generation=fence_generation)
            return LockAcquireResult(
                acquired=tuple(acquired),
                state="locked_read" if normalized_mode == READ else "locked_write",
            )

    def heartbeat_job(
        self,
        job_id: str,
        *,
        lock_result: object | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> tuple[WorkspaceLock, ...] | None:
        with self._exclusive_access(mutating=True):
            current, fence_generation = self._read_document()
            fences = _fences_from_lock_result(lock_result)
            if fences and not _all_fences_match(current, job_id=job_id, fences=fences):
                return None
            now = self._now_dt()
            renewed: list[WorkspaceLock] = []
            next_current: list[WorkspaceLock] = []
            for lock in current:
                should_renew = (
                    _matches_any_fence(lock, fences)
                    if fences
                    else lock.owner_job_id == job_id
                    and lock.state in {"locked_read", "locked_write", "conflict_pending"}
                )
                if should_renew:
                    updated = _renew_lock(lock, now=now, lease_seconds=lease_seconds)
                    renewed.append(updated)
                    next_current.append(updated)
                else:
                    next_current.append(lock)
            if fences and len(renewed) != len(fences):
                return None
            if renewed:
                self._save(next_current, fence_generation=fence_generation)
            return tuple(renewed)

    def validate_ownership(self, job_id: str, *, lock_result: object | None = None) -> bool:
        with self._exclusive_access(mutating=True):
            current = [lock for lock in self._read_raw() if not (lock.mode == READ and lock.state == "waiting")]
            fences = _fences_from_lock_result(lock_result)
            if fences:
                return _all_fences_match(current, job_id=job_id, fences=fences)
            return any(lock.owner_job_id == job_id for lock in current)

    def validate_write_access(
        self,
        job_id: str,
        *,
        targets: tuple[str, ...],
        lock_result: object | None = None,
    ) -> bool:
        with self._exclusive_access(mutating=True):
            try:
                wanted = tuple(
                    dict.fromkeys(normalize_target(target) for target in targets if normalize_target(target))
                )
            except ValueError:
                return False
            if not wanted:
                return False
            current = [lock for lock in self._read_raw() if not (lock.mode == READ and lock.state == "waiting")]
            fences = _fences_from_lock_result(lock_result)
            if not fences or not _all_fences_match(current, job_id=job_id, fences=fences):
                return False
            authorized = tuple(
                lock
                for lock in current
                if lock.owner_job_id == job_id
                and lock.mode == WRITE
                and lock.state == "locked_write"
                and _matches_any_fence(lock, fences)
            )
            if not authorized:
                return False
            return all(any(_targets_overlap(lock.target, (target,)) for lock in authorized) for target in wanted)

    def suspend_read_fences(self, job_id: str, *, lock_result: object) -> tuple[WorkspaceLock, ...]:
        """Cede lecturas al hijo manteniendo el recibo que renueva el heartbeat."""
        fences = _fences_from_lock_result(lock_result)
        with self._exclusive_access(mutating=True):
            current, generation = self._read_document()
            if not fences or not _all_fences_match(current, job_id=job_id, fences=fences):
                raise WorkspaceLockStateError("No se pudieron verificar las cercas del trabajo padre.")
            reads = tuple(
                lock
                for lock in current
                if lock.mode == READ and lock.state == "locked_read" and _matches_any_fence(lock, fences)
            )
            if reads:
                self._save(
                    [replace(lock, state="waiting") if _matches_any_fence(lock, reads) else lock for lock in current],
                    fence_generation=generation,
                )
            return reads

    def restore_read_fences(self, job_id: str, reads: tuple[WorkspaceLock, ...]) -> bool:
        """Restaura exactamente las lecturas cedidas si siguen vigentes y sin escritor concurrente."""
        if not reads:
            return True
        with self._exclusive_access(mutating=True):
            current, generation = self._read_document()
            now = self._now_dt()
            waiting = [
                lock
                for lock in current
                if lock.mode == READ and lock.state == "waiting" and not lock.is_expired_at(now)
            ]
            targets = tuple(read.target for read in reads)
            if not _all_fences_match(waiting, job_id=job_id, fences=reads) or any(
                lock.owner_job_id != job_id
                and lock.mode == WRITE
                and lock.state in {"locked_write", "conflict_pending"}
                and _targets_overlap(lock.target, targets)
                for lock in current
            ):
                return False
            self._save(
                [replace(lock, state="locked_read") if _matches_any_fence(lock, reads) else lock for lock in current],
                fence_generation=generation,
            )
            return True

    def release_job(self, job_id: str, *, lock_result: object | None = None) -> tuple[WorkspaceLock, ...]:
        with self._exclusive_access(mutating=True):
            current, fence_generation = self._read_document()
            fences = _fences_from_lock_result(lock_result)
            if fences and not _all_fences_match(current, job_id=job_id, fences=fences):
                return ()
            if fences:
                released = tuple(lock for lock in current if _matches_any_fence(lock, fences))
            else:
                released = tuple(lock for lock in current if lock.owner_job_id == job_id)
            remaining = [
                lock
                for lock in current
                if not (_matches_any_fence(lock, fences) if fences else lock.owner_job_id == job_id)
            ]
            if released:
                self._save(remaining, fence_generation=fence_generation)
            return released

    def force_release(self, job_id: str, *, reason: str = "force") -> tuple[WorkspaceLock, ...]:
        """Operator-initiated release of another job's locks (audited).

        Returned locks carry state ``force_released`` for the timeline.
        """
        with self._exclusive_access(mutating=True):
            current, fence_generation = self._read_document()
            released = tuple(
                WorkspaceLock(
                    target=lock.target,
                    owner_job_id=lock.owner_job_id,
                    mode=lock.mode,
                    action_type=lock.action_type or reason,
                    risk_class=lock.risk_class,
                    state="force_released",
                    created_at=lock.created_at,
                    expires_at=lock.expires_at,
                    scope=lock.scope,
                    heartbeat_at=lock.heartbeat_at,
                    generation=lock.generation,
                    lock_token=lock.lock_token,
                )
                for lock in current
                if lock.owner_job_id == job_id
            )
            remaining = [lock for lock in current if lock.owner_job_id != job_id]
            if released:
                self._save(remaining, fence_generation=fence_generation)
            return released

    def prune_expired(self) -> tuple[WorkspaceLock, ...]:
        """Drop orphan/expired locks so they stop blocking new missions."""
        with self._exclusive_access(mutating=True):
            all_raw, fence_generation = self._read_document()
            now = self._now_dt()
            live = [lk for lk in all_raw if not lk.is_expired_at(now)]
            expired = tuple(lk for lk in all_raw if lk.is_expired_at(now))
            if expired:
                self._save(live, fence_generation=fence_generation)
            return expired

    def _read_document(self) -> tuple[list[WorkspaceLock], int]:
        if not self.lock_file.exists():
            return [], 0
        try:
            payload = json.loads(self.lock_file.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise WorkspaceLockStateError(
                "workspace_locks.json corrupto; no se puede adquirir ni modificar locks con seguridad."
            ) from exc
        raw_locks = payload.get("locks", []) if isinstance(payload, dict) else []
        if not isinstance(raw_locks, list):
            raise WorkspaceLockStateError("workspace_locks.json no contiene una lista de locks valida.")
        locks = [
            lock
            for item in raw_locks
            if isinstance(item, dict)
            and str(item.get("target", "")).strip()
            and str(item.get("owner_job_id", "")).strip()
            for lock in (_lock_from_dict(item),)
            if lock is not None
        ]
        generation = 0
        if isinstance(payload, dict):
            generation = _coerce_int(payload.get("fence_generation", payload.get("generation", 0)))
        generation = max(generation, max((lock.generation for lock in locks), default=0))
        return locks, generation

    def _read_raw(self) -> list[WorkspaceLock]:
        return self._read_document()[0]

    def list_locks(self) -> tuple[WorkspaceLock, ...]:
        # Expired locks remain visible/blocking until prune_expired() removes
        # them. Clock expiry alone must not create two active writers.
        with self._exclusive_access(mutating=False):
            return tuple(self._read_raw())

    def conflicting_write_locks(
        self, targets: tuple[str, ...], *, exclude_job_id: str = ""
    ) -> tuple[WorkspaceLock, ...]:
        """Write-locks sostenidos por OTRO owner sobre cualquiera de ``targets``.

        Para las rutas de escritura SIN contexto de job (operador ``/apply``,
        ``/repair``, AgentToolRegistry): impide pisar un fichero que un job mantiene
        bloqueado para escritura. Pasar ``exclude_job_id`` excluye los locks del
        propio job (el ActionExecutor ya validó su fence con ``validate_write_access``).
        Los locks expirados-pero-no-podados siguen bloqueando (misma semántica que
        ``acquire``/``validate_write_access``): la expiración por reloj no crea un
        segundo escritor.
        """
        with self._exclusive_access(mutating=True):
            try:
                wanted = tuple(
                    dict.fromkeys(normalize_target(target) for target in targets if normalize_target(target))
                )
            except ValueError:
                return ()
            if not wanted:
                return ()
            current = self._read_raw()
            return tuple(
                lock
                for lock in current
                if lock.mode == WRITE
                and lock.state == "locked_write"
                and lock.owner_job_id != exclude_job_id
                and any(_targets_overlap(lock.target, (target,)) for target in wanted)
            )

    def _live_locks_unlocked(self) -> tuple[WorkspaceLock, ...]:
        return tuple(self._read_raw())

    def _save(self, locks: list[WorkspaceLock], *, fence_generation: int) -> None:
        now = self._now_dt()
        atomic_write_json(
            self.lock_file,
            {
                "version": 1,
                "updated_at": _format_ts(now),
                "fence_generation": int(fence_generation),
                "locks": [lock.to_dict(include_token=True, now=now) for lock in locks],
            },
        )

    @contextmanager
    def mutation_guard(self) -> Iterator[None]:
        """Serialize fence validation and the filesystem effect with acquisition.

        Reentrant for this manager/thread, so final checks can call normal
        lock APIs without trying to take the same OS lock on a second handle.
        """
        with self._exclusive_access(mutating=True):
            yield

    @contextmanager
    def _exclusive_access(self, *, mutating: bool) -> Iterator[None]:
        # Two-layer mutual exclusion:
        #   1) ``self._thread_lock`` (in-process RLock) ALWAYS serializes the
        #      whole read-compute-write critical section for threads sharing
        #      this manager. This layer never fails.
        #   2) An OS-level lock on a sidecar ``.lock`` file
        #      serializes ACROSS processes that share the same data dir.
        #      Mutating/security-sensitive decisions fail closed when this
        #      layer is unavailable; diagnostic reads may degrade to the
        #      in-process lock only.
        with self._thread_lock:
            if getattr(self._guard_state, "mutating", False):
                yield
                return
            with self._cross_process_guard(mutating=mutating):
                # Only a fail-closed mutating guard may authorize nested work;
                # diagnostic reads can degrade without an OS lock.
                self._guard_state.mutating = mutating
                try:
                    yield
                finally:
                    self._guard_state.mutating = False

    @contextmanager
    def _cross_process_guard(self, *, mutating: bool) -> Iterator[None]:
        if msvcrt is None and fcntl is None:
            if mutating:
                raise WorkspaceLockStateError(
                    "Bloqueo de workspace entre procesos no disponible; se rechaza la mutacion por seguridad."
                )
            yield
            return

        handle = None
        locked = False
        try:
            if self._create_parent:
                self._guard_file.parent.mkdir(parents=True, exist_ok=True)
            handle = self._guard_file.open("a+b")
            handle.seek(0)
            if msvcrt is not None:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                locked = True
            elif fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                locked = True
        except OSError as exc:
            LOGGER.warning(
                "Bloqueo de workspace entre procesos no disponible (%s); se continua solo con bloqueo en proceso.",
                exc,
            )
            if handle is not None:
                try:
                    handle.close()
                except OSError:  # pragma: no cover - best effort cleanup
                    pass
                handle = None
            if mutating:
                raise WorkspaceLockStateError(
                    "Bloqueo de workspace entre procesos no disponible; se rechaza la mutacion por seguridad."
                ) from exc

        try:
            yield
        finally:
            # Always release the OS lock and close the fd so a crash mid-mutation
            # cannot permanently wedge new missions.
            if handle is not None:
                if locked:
                    try:
                        handle.seek(0)
                        if msvcrt is not None:
                            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                        elif fcntl is not None:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:  # pragma: no cover - best effort release
                        pass
                try:
                    handle.close()
                except OSError:  # pragma: no cover - best effort cleanup
                    pass


def normalize_target(target: str) -> str:
    raw = str(target or "").replace("\\", "/").strip()
    if raw in _WORKSPACE_MARKERS:
        return raw
    if not raw:
        return ""
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()):
        raise ValueError("Workspace lock targets must be relative to the workspace.")
    collapsed = posixpath.normpath(raw)
    if collapsed in _WORKSPACE_MARKERS:
        return collapsed
    collapsed = collapsed.strip("/")
    if collapsed == ".." or collapsed.startswith("../"):
        raise ValueError("Workspace lock targets cannot traverse outside the workspace.")
    return collapsed


def _modes_conflict(existing_mode: str, requested_mode: str) -> bool:
    return existing_mode == WRITE or requested_mode == WRITE


_WORKSPACE_MARKERS = {"", ".", "*", "**"}


def _lock_from_dict(payload: dict[str, object]) -> WorkspaceLock | None:
    try:
        return WorkspaceLock.from_dict(payload)
    except ValueError:
        return None


def _targets_overlap(existing: str, wanted: tuple[str, ...]) -> bool:
    existing_norm = normalize_target(existing)
    existing_ws = scope_for_target(existing) == SCOPE_WORKSPACE or existing_norm in _WORKSPACE_MARKERS
    for target in wanted:
        target_norm = normalize_target(target)
        # A workspace-scope lock (".", "", "*", "**") covers everything below.
        if existing_ws or target_norm in _WORKSPACE_MARKERS or scope_for_target(target) == SCOPE_WORKSPACE:
            return True
        if existing_norm == target_norm:
            return True
        if existing_norm and target_norm.startswith(existing_norm.rstrip("/") + "/"):
            return True
        if target_norm and existing_norm.startswith(target_norm.rstrip("/") + "/"):
            return True
    return False


def _renew_lock(lock: WorkspaceLock, *, now: datetime, lease_seconds: int) -> WorkspaceLock:
    now = _coerce_utc(now)
    return WorkspaceLock(
        target=lock.target,
        owner_job_id=lock.owner_job_id,
        mode=lock.mode,
        action_type=lock.action_type,
        risk_class=lock.risk_class,
        state=lock.state,
        created_at=lock.created_at,
        expires_at=_format_ts(now + timedelta(seconds=max(1, lease_seconds))),
        scope=lock.scope,
        heartbeat_at=_format_ts(now),
        generation=lock.generation,
        lock_token=lock.lock_token,
    )


def _fences_from_lock_result(lock_result: object | None) -> tuple[WorkspaceLock, ...]:
    if lock_result is None:
        return ()
    raw_items: list[object] = []
    if isinstance(lock_result, LockAcquireResult):
        raw_items.extend(lock_result.acquired)
    elif isinstance(lock_result, dict):
        acquired = lock_result.get("acquired", ())
        if isinstance(acquired, list | tuple):
            raw_items.extend(acquired)
    elif isinstance(lock_result, list | tuple):
        raw_items.extend(lock_result)
    fences: list[WorkspaceLock] = []
    for item in raw_items:
        if isinstance(item, WorkspaceLock):
            fences.append(item)
        elif isinstance(item, dict):
            fence = _lock_from_dict(item)
            if fence is None:
                continue
            if fence.target and fence.owner_job_id:
                fences.append(fence)
    return tuple(fences)


def _fence_key(lock: WorkspaceLock) -> tuple[str, str, str, int, str]:
    return (lock.owner_job_id, lock.target, lock.mode, int(lock.generation), lock.lock_token)


def _matches_fence(lock: WorkspaceLock, fence: WorkspaceLock) -> bool:
    return _fence_key(lock) == _fence_key(fence)


def _matches_any_fence(lock: WorkspaceLock, fences: tuple[WorkspaceLock, ...]) -> bool:
    return any(_matches_fence(lock, fence) for fence in fences)


def _all_fences_match(current: list[WorkspaceLock], *, job_id: str, fences: tuple[WorkspaceLock, ...]) -> bool:
    if not fences:
        return True
    if any(fence.owner_job_id != job_id for fence in fences):
        return False
    return all(any(_matches_fence(lock, fence) for lock in current) for fence in fences)
