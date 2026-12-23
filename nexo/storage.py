from __future__ import annotations

import errno
import json
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.redaction import redact_before_persist, redact_sensitive_text

Message = dict[str, str]
LOGGER = logging.getLogger(__name__)
MAX_JSONL_SIZE_MB = 5
STATE_SAVE_RETRIES = 3
DEFAULT_ATOMIC_WRITE_RETRIES = 3
DEFAULT_ATOMIC_WRITE_BACKOFF_SECONDS = 0.02
MAX_PERSISTED_MESSAGES = 80
MAX_PERSISTED_MESSAGE_CHARS = 12_000
MAX_PERSISTED_SUMMARY_CHARS = 20_000
MAX_PERSISTED_CONTEXT_CHARS = 40_000
VALID_MESSAGE_ROLES = {"system", "user", "assistant"}
_DIR_FSYNC_UNSUPPORTED_ERRNOS = {
    value
    for value in (
        getattr(errno, "EINVAL", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "EBADF", None),
        getattr(errno, "EPERM", None),
        getattr(errno, "EACCES", None),
    )
    if value is not None
}

# Locks compartidos por ruta de archivo (clave: ruta resuelta). Varios
# `JsonlStore` distintos pueden apuntar al MISMO archivo fisico (p.ej.
# `events.jsonl` se envuelve por separado en event_bus.py, metrics.py y
# autonomy.py). Un lock por instancia no serializa esas escrituras cruzadas,
# asi que se reparte un unico lock por ruta para que cualquier instancia que
# escriba el mismo archivo comparta la misma seccion critica.
_JSONL_PATH_LOCKS: dict[str, threading.RLock] = {}
_JSONL_PATH_LOCKS_GUARD = threading.Lock()


def _jsonl_lock_for(path: Path) -> threading.RLock:
    try:
        key = str(path.resolve())
    except OSError:
        key = str(path)
    with _JSONL_PATH_LOCKS_GUARD:
        lock = _JSONL_PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _JSONL_PATH_LOCKS[key] = lock
        return lock


def atomic_write_text(
    target: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    retries: int = DEFAULT_ATOMIC_WRITE_RETRIES,
    backoff_seconds: float = DEFAULT_ATOMIC_WRITE_BACKOFF_SECONDS,
) -> None:
    _atomic_write_text_payload(
        target,
        content,
        encoding=encoding,
        retries=retries,
        backoff_seconds=backoff_seconds,
    )


def read_text_retry(
    path: Path,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    retries: int = DEFAULT_ATOMIC_WRITE_RETRIES,
    backoff_seconds: float = DEFAULT_ATOMIC_WRITE_BACKOFF_SECONDS,
) -> str:
    """Lee un archivo que otro hilo puede estar reemplazando de forma atomica.

    En Windows ``os.replace`` deniega la apertura (``PermissionError``) durante un instante. El escritor ya
    reintenta (``_atomic_write_text_payload``); el lector debe hacer lo mismo en lugar de caer.
    """
    attempt = 0
    while True:
        try:
            return path.read_text(encoding=encoding, errors=errors)
        except PermissionError:
            if attempt >= max(0, retries):
                raise
            attempt += 1
            time.sleep(backoff_seconds * attempt)


def _atomic_write_text_payload(
    target: Path,
    content: str,
    *,
    encoding: str,
    retries: int,
    backoff_seconds: float,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = target.with_name(f".{target.name[:12]}.{uuid4().hex[:8]}.tmp")
    completed = False
    try:
        with tmp_file.open("w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(max(0, retries) + 1):
            try:
                os.replace(tmp_file, target)
                _fsync_parent_directory(target.parent)
                completed = True
                return
            except PermissionError:
                if attempt >= retries:
                    raise
                time.sleep(backoff_seconds * (attempt + 1))
    finally:
        if not completed:
            _cleanup_temp_file(tmp_file)


def _fsync_parent_directory(parent: Path) -> None:
    if os.name != "posix":
        return
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    try:
        dir_fd = os.open(parent, flags)
    except OSError as exc:
        if exc.errno in _DIR_FSYNC_UNSUPPORTED_ERRNOS:
            LOGGER.warning("fsync de directorio no soportado para %s: %s", parent, exc)
            return
        raise
    try:
        try:
            os.fsync(dir_fd)
        except OSError as exc:
            if exc.errno in _DIR_FSYNC_UNSUPPORTED_ERRNOS:
                LOGGER.warning("fsync de directorio no soportado para %s: %s", parent, exc)
                return
            raise
    finally:
        os.close(dir_fd)


def _cleanup_temp_file(tmp_file: Path) -> None:
    try:
        tmp_file.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        LOGGER.warning("No se pudo eliminar temporal de escritura atomica %s: %s", tmp_file.name, exc)


def _fchmod_best_effort(fd: int, mode: int) -> None:
    """os.fchmod es POSIX-only (ausente en Windows); acceso dinamico + tolerante."""
    fchmod = getattr(os, "fchmod", None)
    if fchmod is None:
        return
    try:
        fchmod(fd, mode)
    except OSError:
        pass


def harden_directory(path: Path) -> None:
    """Best-effort: restringe un directorio al owner (0o700) en POSIX.

    En Windows es no-op (las ACLs del perfil aplican). Nunca lanza: endurecer
    permisos es defensa en profundidad, no debe romper el flujo llamante.
    """
    if os.name != "posix":
        return
    try:
        os.chmod(path, 0o700)
    except OSError as exc:
        LOGGER.warning("No se pudo restringir el directorio %s: %s", path, exc)


def _write_owner_only_direct(target: Path, content: str, *, encoding: str, newline: str | None = None) -> None:
    """Escritura owner-only directa (sin temporal), para datos inmutables.

    Pensada para blobs content-addressable (verificados por hash al leer): evita
    el sufijo temporal largo que, sobre rutas Windows profundas con nombres de
    64 chars, desborda MAX_PATH. Una escritura parcial la detecta el consumidor
    por mismatch de hash (fail-closed), asi que no requiere rename atomico.
    """
    mode = 0o600
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    _fchmod_best_effort(fd, mode)
    try:
        handle = os.fdopen(fd, "w", encoding=encoding, newline=newline)
    except BaseException:
        os.close(fd)
        raise
    with handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(target, mode)
    except OSError:
        pass


def write_private_text(
    target: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    atomic: bool = True,
    newline: str | None = None,
    retries: int = DEFAULT_ATOMIC_WRITE_RETRIES,
    backoff_seconds: float = DEFAULT_ATOMIC_WRITE_BACKOFF_SECONDS,
) -> None:
    """Escritura atomica owner-only (0o600 desde la creacion en POSIX).

    Igual que ``atomic_write_text`` (tmp + os.replace) pero crea el temporal
    owner-only, cerrando la ventana en que material sensible seria legible por
    group/other bajo un umask permisivo. En Windows ``chmod``/``fchmod`` son
    no-op (las ACLs del perfil aplican); ``os.replace`` sigue siendo atomico.
    Evita ``os.umask`` (global y no thread-safe; Nexo es multihilo).

    Con ``atomic=False`` escribe directo al destino sin temporal: usar solo para
    datos inmutables content-addressable (blobs verificados por hash), donde el
    sufijo temporal desbordaria MAX_PATH en Windows con nombres largos.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    harden_directory(target.parent)
    if not atomic:
        _write_owner_only_direct(target, content, encoding=encoding, newline=newline)
        return
    tmp_file = target.with_name(f".{target.name[:12]}.{uuid4().hex[:8]}.tmp")
    mode = 0o600
    completed = False
    try:
        # El mode de os.open lo enmascara el umask; fchmod/chmod garantizan 0o600.
        fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        _fchmod_best_effort(fd, mode)
        try:
            handle = os.fdopen(fd, "w", encoding=encoding, newline=newline)
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(max(0, retries) + 1):
            try:
                os.replace(tmp_file, target)
                completed = True
                break
            except PermissionError:
                if attempt >= retries:
                    raise
                time.sleep(backoff_seconds * (attempt + 1))
        try:
            os.chmod(target, mode)
        except OSError:
            pass
    finally:
        if not completed:
            _cleanup_temp_file(tmp_file)


def atomic_write_json(
    target: Path,
    payload: Any,
    *,
    ensure_ascii: bool = False,
    indent: int | None = 2,
    retries: int = DEFAULT_ATOMIC_WRITE_RETRIES,
    backoff_seconds: float = DEFAULT_ATOMIC_WRITE_BACKOFF_SECONDS,
    redact: bool = False,
) -> None:
    payload_to_write = _redact_persistent_payload(payload) if redact else payload
    _atomic_write_text_payload(
        target,
        json.dumps(payload_to_write, ensure_ascii=ensure_ascii, indent=indent),
        encoding="utf-8",
        retries=retries,
        backoff_seconds=backoff_seconds,
    )


def _redact_persistent_payload(value: Any) -> Any:
    # Field-aware redaction (nexo.redaction): preserves ids/paths/hashes/digests
    # as valid lookup keys while still redacting free text and unknown strings.
    return redact_before_persist(value)


@dataclass
class PersistedState:
    mode: str
    summary: str = ""
    active_context: str = ""
    messages: list[Message] = field(default_factory=list)
    turn_count: int = 0
    last_reflection_turn: int = 0
    last_dream_turn: int = 0
    last_dream_at: str = ""
    deep_analysis_enabled: bool = False
    pending_patch: dict[str, object] | None = None
    pending_plan: dict[str, object] | None = None
    patch_retry_count: int = 0
    last_task_state: dict[str, object] | None = None
    last_agent_goal: dict[str, object] | None = None
    last_agent_state: dict[str, object] | None = None
    last_agent_plan: list[dict[str, object]] = field(default_factory=list)
    last_action_results: list[dict[str, object]] = field(default_factory=list)
    show_reasoning: bool = False
    reasoning_effort_override: str = ""
    mode_is_pinned: bool = False
    last_effective_mode: str = ""
    transcript_generation: str = ""


class ProjectStateStore:
    def __init__(self, state_file: Path) -> None:
        self.state_file = state_file
        self.state_file.parent.mkdir(parents=True, exist_ok=True)

    def _preserve_corrupt_file(self) -> None:
        """Conserva el estado corrupto en un sidecar `.corrupt` antes de partir
        de cero. A diferencia de otros caches de solo lectura, `save()`
        sobrescribe `state.json` en el siguiente turno, asi que sin esta copia
        la evidencia corrupta se perderia para siempre. El renombrado nunca
        re-lanza: preservar es best-effort y no debe bloquear el arranque.
        """
        try:
            sidecar = self.state_file.with_suffix(self.state_file.suffix + ".corrupt")
            os.replace(self.state_file, sidecar)
            LOGGER.warning(
                "Estado corrupto en %s; se inicia desde cero, copia guardada en %s",
                self.state_file,
                sidecar.name,
            )
        except OSError as exc:
            LOGGER.warning("No se pudo conservar el estado corrupto en %s: %s", self.state_file, exc)

    def load(self, default_mode: str) -> PersistedState:
        if not self.state_file.exists():
            return PersistedState(mode=default_mode)

        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            LOGGER.warning("Estado persistido corrupto ignorado en %s: %s", self.state_file, exc)
            self._preserve_corrupt_file()
            return PersistedState(mode=default_mode)
        if not isinstance(data, dict):
            LOGGER.warning("Estado persistido invalido ignorado en %s", self.state_file)
            self._preserve_corrupt_file()
            return PersistedState(mode=default_mode)
        try:
            return PersistedState(
                mode=str(data.get("mode", default_mode) or default_mode),
                summary=_safe_text(data.get("summary", ""), max_chars=MAX_PERSISTED_SUMMARY_CHARS),
                active_context=_safe_text(data.get("active_context", ""), max_chars=MAX_PERSISTED_CONTEXT_CHARS),
                messages=_safe_messages(data.get("messages")),
                turn_count=_safe_int(data.get("turn_count"), 0),
                last_reflection_turn=_safe_int(data.get("last_reflection_turn"), 0),
                last_dream_turn=_safe_int(data.get("last_dream_turn"), 0),
                last_dream_at=str(data.get("last_dream_at", "") or ""),
                deep_analysis_enabled=bool(data.get("deep_analysis_enabled", False)),
                pending_patch=data.get("pending_patch") if isinstance(data.get("pending_patch"), dict) else None,
                pending_plan=data.get("pending_plan") if isinstance(data.get("pending_plan"), dict) else None,
                patch_retry_count=_safe_int(data.get("patch_retry_count"), 0),
                last_task_state=data.get("last_task_state") if isinstance(data.get("last_task_state"), dict) else None,
                last_agent_goal=data.get("last_agent_goal") if isinstance(data.get("last_agent_goal"), dict) else None,
                last_agent_state=data.get("last_agent_state")
                if isinstance(data.get("last_agent_state"), dict)
                else None,
                last_agent_plan=_safe_dict_list(data.get("last_agent_plan")),
                last_action_results=_safe_dict_list(data.get("last_action_results")),
                show_reasoning=bool(data.get("show_reasoning", False)),
                reasoning_effort_override=str(data.get("reasoning_effort_override", "") or ""),
                mode_is_pinned=data.get("mode_is_pinned") is True,
                last_effective_mode=str(data.get("last_effective_mode", "") or ""),
                transcript_generation=str(data.get("transcript_generation", "") or ""),
            )
        except (TypeError, ValueError) as exc:
            LOGGER.warning("Estado persistido invalido ignorado en %s: %s", self.state_file, exc)
            self._preserve_corrupt_file()
            return PersistedState(mode=default_mode)

    def save(self, state: PersistedState) -> None:
        payload = {
            "mode": state.mode,
            "mode_is_pinned": state.mode_is_pinned,
            "last_effective_mode": state.last_effective_mode,
            "transcript_generation": state.transcript_generation,
            "summary": state.summary,
            "active_context": state.active_context,
            "messages": state.messages,
            "turn_count": state.turn_count,
            "last_reflection_turn": state.last_reflection_turn,
            "last_dream_turn": state.last_dream_turn,
            "last_dream_at": state.last_dream_at,
            "deep_analysis_enabled": state.deep_analysis_enabled,
            "pending_patch": state.pending_patch,
            "pending_plan": state.pending_plan,
            "patch_retry_count": state.patch_retry_count,
            "last_task_state": state.last_task_state,
            "last_agent_goal": state.last_agent_goal,
            "last_agent_state": state.last_agent_state,
            "last_agent_plan": state.last_agent_plan,
            "last_action_results": state.last_action_results,
            "show_reasoning": state.show_reasoning,
            "reasoning_effort_override": state.reasoning_effort_override,
        }
        atomic_write_json(self.state_file, payload, retries=STATE_SAVE_RETRIES, redact=True)


class JsonlStore:
    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        # Lock compartido por ruta: serializa append/read_all/_rotate incluso
        # entre instancias distintas que apuntan al mismo archivo fisico.
        self._lock = _jsonl_lock_for(self.file_path)

    def append(self, payload: dict[str, object]) -> None:
        with self._lock:
            self._rotate_if_needed()
            enriched = _redact_persistent_payload(
                {"timestamp": datetime.now().isoformat(timespec="seconds"), **payload}
            )
            with self.file_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(enriched, ensure_ascii=False) + "\n")

    def read_all(self) -> list[dict[str, object]]:
        return list(self.iter_rows())

    def iter_rows(self) -> Iterator[dict[str, object]]:
        with self._lock:
            if not self.file_path.exists():
                return
            with self.file_path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        LOGGER.warning("Linea corrupta ignorada en %s", self.file_path.name)
                        continue
                    if isinstance(payload, dict):
                        yield payload

    def tail(self, limit: int) -> list[dict[str, object]]:
        if limit <= 0:
            return []
        rows: deque[dict[str, object]] = deque(maxlen=limit)
        for row in self.iter_rows():
            rows.append(row)
        return list(rows)

    def read_slice(self, *, start: int = 0, limit: int = 100) -> tuple[list[dict[str, object]], int]:
        start = max(0, _safe_int(start, 0))
        limit = max(0, _safe_int(limit, 0))
        rows: list[dict[str, object]] = []
        total = 0
        for row in self.iter_rows():
            if total >= start and len(rows) < limit:
                rows.append(row)
            total += 1
        return rows, total

    def _rotate_if_needed(self) -> None:
        max_bytes = MAX_JSONL_SIZE_MB * 1024 * 1024
        if not self.file_path.exists() or self.file_path.stat().st_size <= max_bytes:
            return
        archive = self.file_path.with_suffix(f"{self.file_path.suffix}.{datetime.now():%Y%m%d_%H%M%S}.old")
        self.file_path.rename(archive)


def _safe_int(value: object, default: int) -> int:
    if value is None or value == "":
        return default
    if not isinstance(value, int | float | str | bytes | bytearray):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_text(value: object, *, max_chars: int) -> str:
    text = redact_sensitive_text(str(value or ""))
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _safe_messages(value: object) -> list[Message]:
    if not isinstance(value, list):
        return []
    messages: list[Message] = []
    for item in value[-MAX_PERSISTED_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).strip().lower()
        if role not in VALID_MESSAGE_ROLES:
            continue
        content = _safe_text(item.get("content", ""), max_chars=MAX_PERSISTED_MESSAGE_CHARS)
        messages.append({"role": role, "content": content})
    return messages


def _safe_dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]
