from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from nexo.jobs import AgentJob, JobStatus
from nexo.redaction import redact_before_persist
from nexo.storage import JsonlStore, atomic_write_json, read_text_retry

_CLAIM_GUARD_THREADS = threading.local()
_CLAIM_PROCESS_LOCKS_GUARD = threading.Lock()
_CLAIM_PROCESS_LOCKS: dict[str, threading.RLock] = {}


def _process_claim_lock(lock_key: str) -> threading.RLock:
    with _CLAIM_PROCESS_LOCKS_GUARD:
        lock = _CLAIM_PROCESS_LOCKS.get(lock_key)
        if lock is None:
            lock = threading.RLock()
            _CLAIM_PROCESS_LOCKS[lock_key] = lock
        return lock


class JobRevisionConflictError(ValueError):
    """Raised when a CAS JobStore write sees a divergent persisted revision."""


_SUBAGENT_PROJECTION_KEYS = frozenset(
    {"subagent_results", "subagent_proposed_patches", "subagent_contracts", "subagent_test_evidence"}
)


def _usage_rank(value: object) -> tuple[int, int, int, int]:
    if not isinstance(value, Mapping):
        return (-1, -1, -1, -1)
    return (
        int(value.get("cursor_seq", 0) or 0),
        int(value.get("ledger_version", 0) or 0),
        int(value.get("total_entries", len(value.get("entries", []) or ())) or 0),
        int(value.get("total_tokens", value.get("estimated_tokens", 0)) or 0),
    )


def _reconcile_artifacts(
    current_artifacts: Mapping[str, object],
    incoming_artifacts: Mapping[str, object],
    *,
    owned_keys: Iterable[str] | None = None,
    preserve_runtime_lock: bool = True,
) -> dict[str, object]:
    merged: dict[str, object] = dict(current_artifacts)
    keys_to_apply = set(owned_keys) if owned_keys is not None else set(incoming_artifacts.keys())
    subagent_delta = {
        k: incoming_artifacts[k] for k in keys_to_apply & _SUBAGENT_PROJECTION_KEYS if k in incoming_artifacts
    }
    if subagent_delta:
        from nexo.subagent_acceptance import merge_projection

        merged.update(merge_projection(merged, subagent_delta))
    for key in sorted(keys_to_apply - _SUBAGENT_PROJECTION_KEYS):
        if key == "runtime_lock" and preserve_runtime_lock:
            continue
        if key not in incoming_artifacts:
            continue
        incoming_val = incoming_artifacts[key]
        if key == "llm_usage" and isinstance(merged.get("llm_usage"), Mapping) and isinstance(incoming_val, Mapping):
            if _usage_rank(incoming_val) >= _usage_rank(merged["llm_usage"]):
                merged["llm_usage"] = dict(incoming_val)
            continue
        merged[key] = incoming_val
    if preserve_runtime_lock and "runtime_lock" in current_artifacts:
        merged["runtime_lock"] = current_artifacts["runtime_lock"]
    return merged


def _reconcile_trace(
    current_trace: tuple[dict[str, object], ...],
    incoming_trace: tuple[dict[str, object], ...],
) -> tuple[dict[str, object], ...]:
    merged = [dict(item) for item in current_trace]
    seen = {json.dumps(item, sort_keys=True, ensure_ascii=False, default=str) for item in merged}
    for item in incoming_trace:
        raw = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
        if raw not in seen:
            seen.add(raw)
            merged.append(dict(item))
    return tuple(merged)


def _reconcile_job(
    current: AgentJob,
    incoming: AgentJob,
    *,
    owned_keys: Iterable[str] | None = None,
    preserve_runtime_lock: bool = True,
) -> AgentJob:
    merged_artifacts = _reconcile_artifacts(
        current.artifacts,
        incoming.artifacts,
        owned_keys=owned_keys,
        preserve_runtime_lock=preserve_runtime_lock,
    )
    merged_trace = _reconcile_trace(current.execution_trace, incoming.execution_trace)
    merged_paths = tuple(dict.fromkeys((*current.affected_paths, *incoming.affected_paths)))
    if _revoked_by_cancellation(current, incoming):
        return replace(
            incoming,
            status=current.status,
            blocked_reason=current.blocked_reason,
            artifacts=merged_artifacts,
            affected_paths=merged_paths,
            execution_trace=merged_trace,
            revision=max(current.revision, incoming.revision) + 1,
        )
    return replace(
        incoming,
        artifacts=merged_artifacts,
        affected_paths=merged_paths,
        execution_trace=merged_trace,
        revision=max(current.revision, incoming.revision) + 1,
    )


LOGGER = logging.getLogger(__name__)
CLAIM_GUARD_STALE_SECONDS = 10.0
CLAIM_GUARD_TIMEOUT_SECONDS = 5.0
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def validate_job_id(job_id: object) -> str:
    if type(job_id) is not str or not JOB_ID_RE.fullmatch(job_id):
        raise ValueError("job_id invalido")
    return job_id


def _runtime_lock_expired(lock: dict[str, object]) -> bool:
    try:
        heartbeat_raw = lock.get("heartbeat", 0.0)
        ttl_raw = lock.get("ttl_seconds", 30)
        heartbeat = float(heartbeat_raw if isinstance(heartbeat_raw, (int, float, str)) else 0.0)
        ttl = float(ttl_raw if isinstance(ttl_raw, (int, float, str)) else 30)
    except (TypeError, ValueError):
        return True
    return time.time() - heartbeat > max(0.05, ttl)


def _lock_generation(lock: dict[str, object] | None) -> int:
    if not isinstance(lock, dict):
        return 0
    try:
        generation_raw = lock.get("generation", 0)
        return int(generation_raw if isinstance(generation_raw, (int, str)) else 0)
    except (TypeError, ValueError):
        return 0


def _runtime_lock_matches(lock: object, runtime_id: str, generation: int) -> bool:
    if not isinstance(lock, dict):
        return False
    return str(lock.get("owner", "")) == runtime_id and _lock_generation(lock) == int(generation)


def _revoked_by_cancellation(current: AgentJob, proposed: AgentJob) -> bool:
    """True si el job ya fue cancelado en el store y ``proposed`` pretende otro estado.

    Una cancelacion hecha por otra instancia es una decision durable: ningun resultado
    tardio del owner anterior puede sobrescribirla, aunque conserve una lease coincidente.
    """
    return current.status == JobStatus.CANCELLED.value and proposed.status != JobStatus.CANCELLED.value


def _redact_job_payload(value: object, *, field: str = "") -> object:
    # Thin wrapper over the shared field-aware helper (nexo.redaction). Kept
    # as a named seam because tests and JobStore.save import it directly.
    return redact_before_persist(value, field=field)


class JobStore:
    def __init__(self, jobs_dir: Path) -> None:
        self.jobs_dir = jobs_dir
        self.claim_guard_timeout = CLAIM_GUARD_TIMEOUT_SECONDS  # inyectable en tests
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.events_store = JsonlStore(self.jobs_dir / "events.jsonl")

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> JobStore:
        return cls(data_dir / "jobs")

    def create(self, job: AgentJob) -> AgentJob:
        with self._claim_guard():
            created = replace(job.with_event("created", reason="job creado"), revision=max(1, job.revision + 1))
            self.save(created)
            return self.get(created.job_id)

    def save(self, job: AgentJob) -> None:
        target = self._path_for(job.job_id)
        atomic_write_json(target, _redact_job_payload(job.to_dict()))

    def get(self, job_id: str) -> AgentJob:
        path = self._path_for(job_id)
        if not path.exists():
            raise FileNotFoundError(f"No existe el job: {job_id}")
        try:
            payload = json.loads(read_text_retry(path, encoding="utf-8", errors="replace"))
            if not isinstance(payload, dict):
                raise ValueError("payload no es dict")
            return AgentJob.from_dict(payload)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"Job corrupto: {job_id}") from exc

    def update(
        self,
        job: AgentJob,
        *,
        expected_revision: int | None = None,
        owned_keys: Iterable[str] | None = None,
    ) -> AgentJob:
        with self._claim_guard():
            path = self._path_for(job.job_id)
            if not path.exists():
                if expected_revision is not None and expected_revision != 0:
                    raise JobRevisionConflictError(
                        f"El job '{job.job_id}' no existe (revision esperada {expected_revision})."
                    )
                created = replace(job, revision=max(1, job.revision + 1))
                self.save(created)
                return created
            current = self.get(job.job_id)
            if expected_revision is not None and current.revision != expected_revision:
                raise JobRevisionConflictError(
                    f"Conflicto CAS en '{job.job_id}': revision esperada {expected_revision}, vigente {current.revision}."
                )
            if current.revision == job.revision and owned_keys is None and not _revoked_by_cancellation(current, job):
                artifacts = dict(job.artifacts)
                if "runtime_lock" in current.artifacts and "runtime_lock" not in artifacts:
                    artifacts["runtime_lock"] = current.artifacts["runtime_lock"]
                updated = replace(job, artifacts=artifacts, revision=current.revision + 1)
            else:
                updated = _reconcile_job(current, job, owned_keys=owned_keys, preserve_runtime_lock=True)
            self.save(updated)
            return updated

    def update_cas(
        self,
        job_id: str,
        transform: Callable[[AgentJob], AgentJob],
        *,
        expected_revision: int | None = None,
        max_retries: int = 4,
    ) -> AgentJob:
        attempts = 1 if expected_revision is not None else max(1, int(max_retries))
        for _ in range(attempts):
            with self._claim_guard():
                current = self.get(job_id)
                if expected_revision is not None and current.revision != expected_revision:
                    raise JobRevisionConflictError(
                        f"Conflicto CAS en '{job_id}': revision esperada {expected_revision}, vigente {current.revision}."
                    )
                candidate = transform(current)
                if _revoked_by_cancellation(current, candidate):
                    raise JobRevisionConflictError(f"El job '{job_id}' fue cancelado concurrentemente.")
                saved = replace(candidate, revision=current.revision + 1)
                self.save(saved)
                return saved
        raise JobRevisionConflictError(f"No se pudo completar update_cas sobre '{job_id}'.")

    def project_artifacts_delta(
        self,
        job_id: str,
        artifacts_delta: Mapping[str, object],
        *,
        owned_keys: Iterable[str] | None = None,
        expected_revision: int | None = None,
        cursor: Mapping[str, object] | None = None,
        event_type: str = "",
        reason: str = "",
        metadata: dict[str, object] | None = None,
        affected_paths: tuple[str, ...] = (),
    ) -> AgentJob:
        with self._claim_guard():
            current = self.get(job_id)
            if expected_revision is not None and current.revision != expected_revision:
                raise JobRevisionConflictError(
                    f"Conflicto CAS en '{job_id}': revision esperada {expected_revision}, vigente {current.revision}."
                )
            delta_dict = dict(artifacts_delta)
            keys = set(owned_keys) if owned_keys is not None else set(delta_dict.keys())
            if cursor:
                existing_cursors = (
                    dict(current.artifacts.get("_projection_cursors", {}))
                    if isinstance(current.artifacts.get("_projection_cursors"), Mapping)
                    else {}
                )
                existing_cursors.update(dict(cursor))
                delta_dict["_projection_cursors"] = existing_cursors
                keys.add("_projection_cursors")
            merged_artifacts = _reconcile_artifacts(
                current.artifacts,
                delta_dict,
                owned_keys=keys,
                preserve_runtime_lock=True,
            )
            merged_paths = (
                tuple(dict.fromkeys((*current.affected_paths, *affected_paths)))
                if affected_paths
                else current.affected_paths
            )
            updated = replace(
                current,
                artifacts=merged_artifacts,
                affected_paths=merged_paths,
                revision=current.revision + 1,
            )
            if event_type:
                updated = updated.with_event(event_type, reason=reason, metadata=metadata or {})
            self.save(updated)
            return updated

    @contextmanager
    def mutation_guard(self):
        """Serializa read-modify-write entre runtimes que comparten jobs."""

        with self._claim_guard():
            yield

    def save_delegation(self, job_id: str, delegation_id: str, receipt: dict[str, object]) -> None:
        """Write under mutation_guard, independent of wholesale job snapshot saves."""
        path = self._delegation_directory(job_id) / f"{validate_job_id(delegation_id)}.json"
        if path.resolve() != path:
            raise ValueError("Ruta de recibo de delegacion invalida.")
        atomic_write_json(path, _redact_job_payload(receipt))

    def get_delegation(self, job_id: str, delegation_id: str) -> dict[str, object]:
        path = self._delegation_directory(job_id) / f"{validate_job_id(delegation_id)}.json"
        if path.resolve() != path:
            raise ValueError("Ruta de recibo de delegacion invalida.")
        value = json.loads(read_text_retry(path, encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Recibo de delegacion invalido.")
        return value

    def list_delegations(self, job_id: str) -> list[str]:
        return sorted(path.stem for path in self._delegation_directory(job_id).glob("dlg_*.json"))

    def _delegation_directory(self, job_id: str) -> Path:
        path = self.jobs_dir.resolve() / ".delegations" / validate_job_id(job_id)
        if path.resolve() != path:
            raise ValueError("Ruta de delegaciones fuera del almacen de trabajos.")
        return path

    def append_event(
        self,
        job_id: str,
        event_type: str,
        *,
        reason: str = "",
        metadata: dict[str, object] | None = None,
    ) -> AgentJob:
        with self._claim_guard():
            current = self.get(job_id)
            job = replace(
                current.with_event(event_type, reason=reason, metadata=metadata or {}),
                revision=current.revision + 1,
            )
            self.save(job)
            self.events_store.append(
                {"job_id": job_id, "event_type": event_type, "reason": reason, "metadata": metadata or {}}
            )
            return job

    def claim_runtime_lock(
        self,
        job_id: str,
        runtime_id: str,
        *,
        ttl_seconds: float = 30,
    ) -> AgentJob | None:
        with self._claim_guard():
            job = self.get(job_id)
            artifacts = dict(job.artifacts)
            lock = artifacts.get("runtime_lock")
            if isinstance(lock, dict) and not _runtime_lock_expired(lock) and str(lock.get("owner", "")) != runtime_id:
                locked = job.with_event(
                    "runtime_lock_seen",
                    reason="job ya esta reclamado por otro runtime",
                    metadata={"owner": str(lock.get("owner", ""))},
                )
                self.save(locked)
                return None
            generation = _lock_generation(lock if isinstance(lock, dict) else None) + 1
            artifacts["runtime_lock"] = {
                "owner": runtime_id,
                "heartbeat": time.time(),
                "ttl_seconds": max(0.05, float(ttl_seconds or 30)),
                "generation": generation,
            }
            claimed = job.with_runtime_payload(artifacts=artifacts).with_event(
                "runtime_lock_acquired",
                reason=runtime_id,
                metadata={"generation": generation},
            )
            self.save(claimed)
            return claimed

    def renew_runtime_lock(
        self,
        job_id: str,
        runtime_id: str,
        generation: int,
        *,
        ttl_seconds: float | None = None,
    ) -> AgentJob | None:
        with self._claim_guard():
            job = self.get(job_id)
            artifacts = dict(job.artifacts)
            lock = artifacts.get("runtime_lock")
            if not _runtime_lock_matches(lock, runtime_id, generation):
                return None
            next_lock = dict(lock) if isinstance(lock, dict) else {}
            next_lock["owner"] = runtime_id
            next_lock["heartbeat"] = time.time()
            if ttl_seconds is not None:
                next_lock["ttl_seconds"] = max(0.05, float(ttl_seconds or 30))
            artifacts["runtime_lock"] = next_lock
            renewed = job.with_runtime_payload(artifacts=artifacts)
            self.save(renewed)
            return renewed

    def save_and_release_runtime_lock(self, job: AgentJob, runtime_id: str, generation: int) -> AgentJob | None:
        with self._claim_guard():
            current = self.get(job.job_id)
            if not _runtime_lock_matches(current.artifacts.get("runtime_lock"), runtime_id, generation):
                return None
            if _revoked_by_cancellation(current, job):
                return None
            artifacts = _reconcile_artifacts(current.artifacts, job.artifacts, preserve_runtime_lock=False)
            artifacts.pop("runtime_lock", None)
            trace = _reconcile_trace(current.execution_trace, job.execution_trace)
            paths = tuple(dict.fromkeys((*current.affected_paths, *job.affected_paths)))
            saved = replace(
                job,
                artifacts=artifacts,
                affected_paths=paths,
                execution_trace=trace,
                revision=current.revision + 1,
            ).with_event(
                "runtime_lock_released",
                reason=runtime_id,
                metadata={"generation": int(generation)},
            )
            self.save(saved)
            return saved

    def finalize_and_release_runtime_lock(
        self,
        job: AgentJob,
        runtime_id: str,
        generation: int,
        finalizer: Callable[[AgentJob], AgentJob],
    ) -> AgentJob | None:
        """Run terminal side effects only while the runtime lock is still fenced.

        The claim guard serializes claim/renew/save-and-release operations for
        this job store. Keeping the owner/generation check and terminal writes
        under the same guard prevents a stale owner from performing shared
        terminal side effects after another runtime has reclaimed the job.
        """
        with self._claim_guard():
            current = self.get(job.job_id)
            if not _runtime_lock_matches(current.artifacts.get("runtime_lock"), runtime_id, generation):
                return None
            if _revoked_by_cancellation(current, job):
                return None
            finalized = finalizer(job)
            current = self.get(job.job_id)
            if not _runtime_lock_matches(current.artifacts.get("runtime_lock"), runtime_id, generation):
                return None
            if _revoked_by_cancellation(current, finalized):
                return None
            artifacts = _reconcile_artifacts(current.artifacts, finalized.artifacts, preserve_runtime_lock=False)
            artifacts.pop("runtime_lock", None)
            trace = _reconcile_trace(current.execution_trace, finalized.execution_trace)
            paths = tuple(dict.fromkeys((*current.affected_paths, *finalized.affected_paths)))
            saved = replace(
                finalized,
                artifacts=artifacts,
                affected_paths=paths,
                execution_trace=trace,
                revision=current.revision + 1,
            ).with_event(
                "runtime_lock_released",
                reason=runtime_id,
                metadata={"generation": int(generation)},
            )
            self.save(saved)
            return saved

    def checkpoint_runtime_job(self, job: AgentJob, runtime_id: str, generation: int) -> bool:
        """Persiste un estado intermedio del owner sin liberar ni degradar su lease.

        Devuelve False (sin escribir) si el owner perdio la lease o el job ya fue
        cancelado: el llamador debe abortar en vez de seguir produciendo efectos.
        """
        with self._claim_guard():
            current = self.get(job.job_id)
            lock = current.artifacts.get("runtime_lock")
            if not _runtime_lock_matches(lock, runtime_id, generation):
                return False
            if _revoked_by_cancellation(current, job):
                return False
            artifacts = _reconcile_artifacts(current.artifacts, job.artifacts, preserve_runtime_lock=True)
            artifacts["runtime_lock"] = lock  # conserva el heartbeat mas reciente del store
            trace = _reconcile_trace(current.execution_trace, job.execution_trace)
            paths = tuple(dict.fromkeys((*current.affected_paths, *job.affected_paths)))
            self.save(
                replace(
                    job,
                    artifacts=artifacts,
                    affected_paths=paths,
                    execution_trace=trace,
                    revision=current.revision + 1,
                )
            )
            return True

    def release_runtime_lock(self, job_id: str, runtime_id: str, generation: int) -> AgentJob | None:
        with self._claim_guard():
            job = self.get(job_id)
            if not _runtime_lock_matches(job.artifacts.get("runtime_lock"), runtime_id, generation):
                return None
            artifacts = dict(job.artifacts)
            artifacts.pop("runtime_lock", None)
            released = replace(job, artifacts=artifacts, revision=job.revision + 1).with_event(
                "runtime_lock_released",
                reason=runtime_id,
                metadata={"generation": int(generation)},
            )
            self.save(released)
            return released

    def list(self) -> tuple[AgentJob, ...]:
        return tuple(self.iter_jobs())

    def iter_jobs(self) -> Iterator[AgentJob]:
        jobs: list[AgentJob] = []
        for path in sorted(self.jobs_dir.glob("*.json")):
            try:
                payload = json.loads(read_text_retry(path, encoding="utf-8", errors="replace"))
                if isinstance(payload, dict):
                    jobs.append(AgentJob.from_dict(payload))
            except FileNotFoundError:
                continue  # Retirado entre el listado y la lectura: ya no es un job.
            except (json.JSONDecodeError, ValueError) as exc:
                LOGGER.warning("Job corrupto ignorado: %s (%s)", path.name, exc)
        yield from sorted(jobs, key=lambda item: (item.created_at, item.job_id))

    def list_by_status(self, *statuses: str) -> tuple[AgentJob, ...]:
        wanted = {JobStatus.from_value(status).value for status in statuses}
        return tuple(job for job in self.list() if job.status in wanted)

    def recent_events(self, limit: int = 20) -> tuple[dict[str, object], ...]:
        return tuple(self.events_store.tail(limit))

    def _path_for(self, job_id: str) -> Path:
        return self.jobs_dir / f"{validate_job_id(job_id)}.json"

    @contextmanager
    def _claim_guard(self):
        lock_path = self.jobs_dir / ".runtime_claim.lock"
        lock_key = str(lock_path.resolve(strict=False))
        depths = getattr(_CLAIM_GUARD_THREADS, "depths", None)
        if depths is None:
            depths = {}
            _CLAIM_GUARD_THREADS.depths = depths
        current_depth = int(depths.get(lock_key, 0) or 0)
        if current_depth > 0:
            depths[lock_key] = current_depth + 1
            try:
                yield
            finally:
                remaining = int(depths.get(lock_key, 1)) - 1
                if remaining <= 0:
                    depths.pop(lock_key, None)
                else:
                    depths[lock_key] = remaining
            return

        proc_lock = _process_claim_lock(lock_key)
        timeout = max(0.05, float(self.claim_guard_timeout))
        if not proc_lock.acquire(timeout=timeout):
            raise TimeoutError("No se pudo adquirir runtime claim lock.")
        try:
            deadline = time.monotonic() + timeout
            acquired = False
            stop_heartbeat = threading.Event()
            heartbeat_thread: threading.Thread | None = None
            while not acquired:
                try:
                    fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    try:
                        os.write(fd, _claim_guard_payload().encode("ascii", errors="ignore"))
                    finally:
                        os.close(fd)
                    acquired = True
                except FileExistsError:
                    try:
                        age = time.time() - lock_path.stat().st_mtime
                        if age > CLAIM_GUARD_STALE_SECONDS:
                            _delete_stale_claim_guard(lock_path)
                            continue
                    except OSError:
                        pass
                    if time.monotonic() >= deadline:
                        raise TimeoutError("No se pudo adquirir runtime claim lock.") from None
                    time.sleep(0.02)
            heartbeat_thread = threading.Thread(
                target=_heartbeat_claim_guard,
                args=(lock_path, stop_heartbeat),
                daemon=True,
                name="nexo-runtime-claim-heartbeat",
            )
            heartbeat_thread.start()
            depths[lock_key] = 1
            try:
                yield
            finally:
                depths.pop(lock_key, None)
                stop_heartbeat.set()
                if heartbeat_thread is not None:
                    heartbeat_thread.join(timeout=1)
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    pass
        finally:
            proc_lock.release()


def _claim_guard_payload() -> str:
    return f"{os.getpid()} {time.time()} {time.monotonic_ns()}"


def _heartbeat_claim_guard(lock_path: Path, stop_event: threading.Event) -> None:
    interval = max(0.01, min(1.0, CLAIM_GUARD_STALE_SECONDS / 3.0))
    while not stop_event.wait(interval):
        try:
            now = time.time()
            os.utime(lock_path, (now, now))
        except OSError:
            return


def _delete_stale_claim_guard(lock_path: Path) -> None:
    try:
        before = lock_path.read_text(encoding="ascii", errors="ignore")
        before_stat = lock_path.stat()
    except OSError:
        return
    try:
        after = lock_path.read_text(encoding="ascii", errors="ignore")
        after_stat = lock_path.stat()
    except OSError:
        return
    if before != after or before_stat.st_mtime_ns != after_stat.st_mtime_ns:
        return
    lock_path.unlink(missing_ok=True)
