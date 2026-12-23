from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from nexo.contracts import ReasoningEffort
from nexo.conversation_lease import ConversationLease, ConversationLeaseBusy
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.conversation_scope import (
    CONVERSATION_SCOPE_SCHEMA,
    CONVERSATION_SCOPE_VERSION,
    DEFAULT_CONVERSATION_TITLE,
    ConversationScope,
    ConversationScopeStore,
    PermissionMode,
    next_timestamp,
    validate_conversation_id,
)
from nexo.conversation_title import (
    ConversationTitleService,
    LocalTitleGenerator,
    normalize_conversation_title,
)
from nexo.file_lock import exclusive_file_lock
from nexo.storage import write_private_text

CATALOG_SCHEMA = "nexo.conversation_catalog"
CATALOG_VERSION = 1
LOGGER = logging.getLogger(__name__)

_CATALOG_LOCKS_GUARD = threading.Lock()
_CATALOG_LOCKS: dict[Path, threading.RLock] = {}
_OPEN_CATALOG_ROOTS: set[Path] = set()
_DELETION_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class ConversationCatalogError(RuntimeError):
    pass


class ConversationNotFoundError(ConversationCatalogError):
    pass


class ConversationConflictError(ConversationCatalogError):
    pass


class UnsafeConversationDeleteError(ConversationCatalogError):
    pass


class ConversationDeletionPendingError(ConversationCatalogError):
    def __init__(self, conversation_id: str, deletion_id: str) -> None:
        super().__init__(f"El borrado de {conversation_id} quedo pendiente: {deletion_id}")
        self.conversation_id = conversation_id
        self.deletion_id = deletion_id


class ConversationRuntimeStatus(str, Enum):
    IDLE = "idle"
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    FAILED = "failed"
    INTERRUPTED = "interrupted"

    @classmethod
    def parse(cls, value: ConversationRuntimeStatus | str) -> ConversationRuntimeStatus:
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value or "").strip().lower())
        except ValueError as exc:
            raise ValueError("runtime_status invalido") from exc


@dataclass(frozen=True)
class ConversationSummary:
    conversation_id: str
    title: str
    project_id: str | None
    primary_working_directory: Path | None
    permission_mode: PermissionMode
    reasoning_effort: ReasoningEffort
    model_target_id: str
    runtime_status: ConversationRuntimeStatus
    queued_position: int | None
    created_at: str
    updated_at: str
    archived_at: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "conversation_id": self.conversation_id,
            "title": self.title,
            "project_id": self.project_id,
            "primary_working_directory": (
                str(self.primary_working_directory) if self.primary_working_directory is not None else None
            ),
            "permission_mode": self.permission_mode.value,
            "reasoning_effort": self.reasoning_effort.value,
            "model_target_id": self.model_target_id,
            "runtime_status": self.runtime_status.value,
            "queued_position": self.queued_position,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "archived_at": self.archived_at,
        }


@dataclass(frozen=True)
class ConversationCatalogSnapshot:
    active_conversation_id: str | None
    conversations: tuple[ConversationSummary, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "active_conversation_id": self.active_conversation_id,
            "conversations": [summary.to_dict() for summary in self.conversations],
        }


@dataclass(frozen=True)
class ConversationDeleteContext:
    conversation_id: str
    deletion_id: str
    quarantine_path: Path


class ConversationCleanupHook(Protocol):
    """Hook local e idempotente para limpiar recursos externos del Frente 3."""

    hook_id: str

    def cleanup(self, context: ConversationDeleteContext) -> None: ...


@dataclass(frozen=True)
class _RuntimeEntry:
    status: ConversationRuntimeStatus = ConversationRuntimeStatus.IDLE
    queued_position: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {"status": self.status.value, "queued_position": self.queued_position}

    @classmethod
    def from_dict(cls, payload: object) -> _RuntimeEntry:
        if not isinstance(payload, dict):
            raise ValueError("Estado runtime de catalogo invalido")
        status_raw = payload.get("status")
        if type(status_raw) is not str:
            raise ValueError("Estado runtime de catalogo invalido")
        status = ConversationRuntimeStatus.parse(status_raw)
        queued_position = payload.get("queued_position")
        if queued_position is not None:
            if not isinstance(queued_position, int) or isinstance(queued_position, bool):
                raise ValueError("queued_position invalido")
            if queued_position < 1:
                raise ValueError("queued_position invalido")
        if status is not ConversationRuntimeStatus.QUEUED and queued_position is not None:
            raise ValueError("queued_position solo aplica a queued")
        return cls(status=status, queued_position=queued_position)


@dataclass
class _DeletionRecord:
    deletion_id: str
    conversation_id: str
    quarantine_name: str
    expected_updated_at: str
    hook_ids: tuple[str, ...]
    completed_hook_ids: tuple[str, ...] = ()
    phase: str = "intent"
    quarantine_identity: tuple[int, int, int] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "deletion_id": self.deletion_id,
            "conversation_id": self.conversation_id,
            "quarantine_name": self.quarantine_name,
            "expected_updated_at": self.expected_updated_at,
            "hook_ids": list(self.hook_ids),
            "completed_hook_ids": list(self.completed_hook_ids),
            "phase": self.phase,
            "quarantine_identity": (list(self.quarantine_identity) if self.quarantine_identity is not None else None),
        }

    @classmethod
    def from_dict(cls, payload: object) -> _DeletionRecord:
        if not isinstance(payload, dict):
            raise ValueError("Registro de borrado invalido")
        record = cls(
            deletion_id=_required_string(payload, "deletion_id"),
            conversation_id=_required_string(payload, "conversation_id"),
            quarantine_name=_required_string(payload, "quarantine_name"),
            expected_updated_at=_required_string(payload, "expected_updated_at"),
            hook_ids=_safe_string_tuple(payload.get("hook_ids")),
            completed_hook_ids=_safe_string_tuple(payload.get("completed_hook_ids")),
            phase=_required_string(payload, "phase"),
            quarantine_identity=_optional_path_identity(payload.get("quarantine_identity")),
        )
        try:
            validate_conversation_id(record.conversation_id)
        except ValueError as exc:
            raise ValueError("Registro de borrado invalido") from exc
        expected_name = f".{record.conversation_id}.{record.deletion_id}.deleting"
        valid_hook_ids = all(item.replace("_", "").replace("-", "").isalnum() for item in record.hook_ids)
        if (
            _DELETION_ID_RE.fullmatch(record.deletion_id) is None
            or record.quarantine_name != expected_name
            or record.phase not in {"intent", "quarantined", "purging"}
            or not valid_hook_ids
            or not set(record.completed_hook_ids).issubset(record.hook_ids)
            or (record.phase == "purging" and record.quarantine_identity is None)
            or (record.phase != "purging" and record.quarantine_identity is not None)
            or (record.phase == "purging" and set(record.completed_hook_ids) != set(record.hook_ids))
        ):
            raise ValueError("Registro de borrado invalido")
        return record


@dataclass
class _CatalogState:
    active_conversation_id: str | None = None
    runtime: dict[str, _RuntimeEntry] = field(default_factory=dict)
    deletions: dict[str, _DeletionRecord] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": CATALOG_SCHEMA,
            "schema_version": CATALOG_VERSION,
            "active_conversation_id": self.active_conversation_id,
            "runtime": {key: value.to_dict() for key, value in sorted(self.runtime.items())},
            "deletions": {key: value.to_dict() for key, value in sorted(self.deletions.items())},
        }


class ConversationCatalog:
    def __init__(
        self,
        scope_store: ConversationScopeStore,
        *,
        title_generator: LocalTitleGenerator | None = None,
        cleanup_hooks: Iterable[ConversationCleanupHook] = (),
    ) -> None:
        self.scope_store = scope_store
        self.data_root = scope_store.data_root
        self.conversations_root = scope_store.conversations_root
        self.state_file = self.data_root / "conversation_catalog.json"
        self._guard_path = self.state_file.with_suffix(".json.lock")
        self.integrity_marker = self.data_root / "conversation_catalog.integrity-required"
        self._integrity_lost = False
        with _CATALOG_LOCKS_GUARD:
            self._lock = _CATALOG_LOCKS.setdefault(self.data_root, threading.RLock())
        self._validate_private_root()
        self.title_service = ConversationTitleService(title_generator)
        hooks: dict[str, ConversationCleanupHook] = {}
        for hook in cleanup_hooks:
            hook_id = str(getattr(hook, "hook_id", "") or "").strip()
            if not hook_id or hook_id in hooks or not hook_id.replace("_", "").replace("-", "").isalnum():
                raise ValueError("hook_id de limpieza invalido o duplicado")
            hooks[hook_id] = hook
        self._cleanup_hooks = hooks
        with self._lock, exclusive_file_lock(self._guard_path):
            self._state = self._load_state()
            with _CATALOG_LOCKS_GUARD:
                first_open = self.data_root not in _OPEN_CATALOG_ROOTS
            if first_open:
                self._recover_volatile_runtime()
                with _CATALOG_LOCKS_GUARD:
                    _OPEN_CATALOG_ROOTS.add(self.data_root)

    @property
    def active_conversation_id(self) -> str | None:
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            return self._validated_active_id()

    def list(self, *, include_archived: bool = False) -> tuple[ConversationSummary, ...]:
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            return self._list_summaries(include_archived=include_archived)

    def snapshot(self, *, include_archived: bool = False) -> ConversationCatalogSnapshot:
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            return ConversationCatalogSnapshot(
                active_conversation_id=self._validated_active_id(),
                conversations=self._list_summaries(include_archived=include_archived),
            )

    def get(self, conversation_id: str) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            return self._summary(self._load_live_scope(conversation_id, allow_archived=True))

    def create(
        self,
        conversation_id: str | None = None,
        *,
        first_message: str | None = None,
        title: str | None = None,
        activate: bool = False,
    ) -> ConversationSummary:
        if first_message is not None and title is not None:
            raise ValueError("title y first_message son mutuamente excluyentes")
        normalized_id = validate_conversation_id(conversation_id) if conversation_id is not None else None
        if title is not None:
            generated_title = normalize_conversation_title(title)
            if not generated_title:
                raise ValueError("Titulo de conversacion invalido")
        elif first_message is not None:
            generated_title = self.title_service.generate(first_message)
        else:
            generated_title = None
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            if normalized_id is not None:
                folded = normalized_id.casefold()
                existing_ids = (*self._scope_ids(), *self._state.deletions)
                if any(existing.casefold() == folded for existing in existing_ids):
                    raise FileExistsError(f"La conversacion ya existe: {normalized_id}")
            scope: ConversationScope | None = None
            try:
                scope = self.scope_store.create(
                    normalized_id,
                    title=generated_title or DEFAULT_CONVERSATION_TITLE,
                )
                self._state.runtime[scope.conversation_id] = _RuntimeEntry()
                if activate:
                    self._state.active_conversation_id = scope.conversation_id
                self._save_state()
                return self._summary(scope)
            except Exception:
                if scope is not None:
                    try:
                        self.scope_store.rollback_create(scope)
                    except (OSError, ValueError) as rollback_error:
                        LOGGER.warning(
                            "No se pudo revertir la conversacion creada tras un fallo de catalogo: %s",
                            rollback_error,
                        )
                raise

    def activate(self, conversation_id: str) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            scope = self._load_live_scope(conversation_id, allow_archived=False)
            if self._state.active_conversation_id != scope.conversation_id:
                self._state.active_conversation_id = scope.conversation_id
                self._save_state()
            return self._summary(scope)

    def rename(self, conversation_id: str, title: str) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        normalized = normalize_conversation_title(title)
        if not normalized:
            raise ValueError("Titulo de conversacion invalido")
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            self._load_live_scope(conversation_id, allow_archived=True)
            scope = self.scope_store.update(
                conversation_id,
                lambda current: replace(current, title=normalized),
            )
            return self._summary(scope)

    def ensure_title_from_first_message(self, conversation_id: str, first_message: str) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            current = self._load_live_scope(conversation_id, allow_archived=False)
            if current.title != DEFAULT_CONVERSATION_TITLE:
                return self._summary(current)
            expected_created_at = current.created_at
            expected_identity = _path_identity(self.scope_store.conversation_dir(conversation_id))
        title = self.title_service.generate(first_message)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            current = self._load_live_scope(conversation_id, allow_archived=False)
            if _path_identity(self.scope_store.conversation_dir(conversation_id)) != expected_identity:
                return self._summary(current)
            updated = self.scope_store.update(
                conversation_id,
                lambda scope: (
                    replace(scope, title=title)
                    if scope.created_at == expected_created_at and scope.title == DEFAULT_CONVERSATION_TITLE
                    else scope
                ),
            )
            return self._summary(updated)

    def archive(self, conversation_id: str) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            current = self._load_live_scope(conversation_id, allow_archived=True)
            if current.archived_at is not None:
                changed = False
                if self._state.active_conversation_id == conversation_id:
                    self._state.active_conversation_id = None
                    changed = True
                if self._state.runtime.get(conversation_id) != _RuntimeEntry():
                    self._state.runtime[conversation_id] = _RuntimeEntry()
                    changed = True
                if changed:
                    self._save_state()
                return self._summary(current)
            self._reject_live_work(conversation_id, operation="archivar")
            timestamp = next_timestamp(current.updated_at)
            updated = self.scope_store.update(
                conversation_id,
                lambda scope: replace(scope, archived_at=timestamp, updated_at=timestamp),
            )
            if self._state.active_conversation_id == conversation_id:
                self._state.active_conversation_id = None
            self._state.runtime[conversation_id] = _RuntimeEntry()
            self._save_state()
            return self._summary(updated)

    def restore(self, conversation_id: str) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            current = self._load_live_scope(conversation_id, allow_archived=True)
            if current.archived_at is None:
                if conversation_id not in self._state.runtime:
                    self._state.runtime[conversation_id] = _RuntimeEntry()
                    self._save_state()
                return self._summary(current)
            timestamp = next_timestamp(current.updated_at)
            updated = self.scope_store.update(
                conversation_id,
                lambda scope: replace(scope, archived_at=None, updated_at=timestamp),
            )
            self._state.runtime.setdefault(conversation_id, _RuntimeEntry())
            self._save_state()
            return self._summary(updated)

    def set_runtime_status(
        self,
        conversation_id: str,
        status: ConversationRuntimeStatus | str,
        *,
        queued_position: int | None = None,
    ) -> ConversationSummary:
        conversation_id = validate_conversation_id(conversation_id)
        normalized = ConversationRuntimeStatus.parse(status)
        if normalized is ConversationRuntimeStatus.QUEUED:
            if queued_position is not None and (
                not isinstance(queued_position, int) or isinstance(queued_position, bool) or queued_position < 1
            ):
                raise ValueError("queued_position invalido")
        elif queued_position is not None:
            raise ValueError("queued_position solo aplica a queued")
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            current = self._load_live_scope(conversation_id, allow_archived=False)
            entry = _RuntimeEntry(normalized, queued_position)
            if self._state.runtime.get(conversation_id) == entry:
                return self._summary(current)
            timestamp = next_timestamp(current.updated_at)
            updated = self.scope_store.update(
                conversation_id,
                lambda scope: replace(scope, updated_at=timestamp),
            )
            self._state.runtime[conversation_id] = entry
            self._save_state()
            return self._summary(updated)

    def delete(
        self,
        conversation_id: str,
        *,
        confirmed: bool = False,
        expected_updated_at: str | None = None,
    ) -> None:
        conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            if confirmed is not True:
                raise UnsafeConversationDeleteError("El borrado permanente requiere confirmacion reforzada")
            self._require_trusted_destructive_state()
            with self.scope_store._lock:
                source, identity, current = self._validated_source(
                    conversation_id,
                    expected_updated_at=expected_updated_at,
                )
                if self._state.active_conversation_id == conversation_id:
                    raise UnsafeConversationDeleteError("No se puede borrar la conversacion activa")
                self._reject_live_work(conversation_id, operation="borrar")
                if conversation_id in self._state.deletions:
                    raise ConversationConflictError("La conversacion ya tiene un borrado pendiente")
                deletion_id = uuid4().hex
                record = _DeletionRecord(
                    deletion_id=deletion_id,
                    conversation_id=conversation_id,
                    quarantine_name=f".{conversation_id}.{deletion_id}.deleting",
                    expected_updated_at=current.updated_at,
                    hook_ids=tuple(self._cleanup_hooks),
                )
                self._state.deletions[conversation_id] = record
                self._save_state()
                try:
                    self._quarantine_intent(
                        record,
                        source=source,
                        expected_identity=identity,
                    )
                except Exception as exc:
                    source_is_live = source.exists() and not is_link_or_reparse_point(source)
                    if record.phase == "intent" and source_is_live:
                        self._state.deletions.pop(conversation_id, None)
                        try:
                            self._save_state()
                        except Exception as cleanup_error:
                            raise ConversationDeletionPendingError(
                                conversation_id,
                                record.deletion_id,
                            ) from cleanup_error
                        raise
                    raise ConversationDeletionPendingError(
                        conversation_id,
                        record.deletion_id,
                    ) from exc
            self._resume_deletion(record)

    def retry_pending_deletions(self, conversation_id: str | None = None) -> tuple[str, ...]:
        if conversation_id is not None:
            conversation_id = validate_conversation_id(conversation_id)
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            self._require_trusted_destructive_state(allow_quarantined=True)
            if conversation_id is not None:
                record = self._state.deletions.get(conversation_id)
                if record is None:
                    return ()
                records = (record,)
            else:
                records = tuple(self._state.deletions.values())
            completed: list[str] = []
            for record in records:
                self._resume_deletion(record)
                completed.append(record.conversation_id)
            return tuple(completed)

    def acknowledge_state_recovery(self, *, no_active_work: bool = False) -> None:
        """Desbloquea deletes tras reconciliar externamente workers y estado corrupto."""

        if no_active_work is not True:
            raise UnsafeConversationDeleteError("La recuperacion exige confirmar que no hay trabajo activo")
        with self._lock, exclusive_file_lock(self._guard_path):
            self._refresh_state()
            self._save_state()
            for sidecar in self.data_root.glob(f"{self.state_file.name}.*.corrupt"):
                reviewed = sidecar.with_suffix(".reviewed")
                os.replace(sidecar, reviewed)
            try:
                self.integrity_marker.unlink()
            except FileNotFoundError:
                pass
            self._integrity_lost = False

    def _summary(self, scope: ConversationScope) -> ConversationSummary:
        runtime = self._state.runtime.get(scope.conversation_id, _RuntimeEntry())
        return ConversationSummary(
            conversation_id=scope.conversation_id,
            title=scope.title,
            project_id=scope.project_id,
            primary_working_directory=scope.primary_working_directory,
            permission_mode=scope.permission_mode,
            reasoning_effort=scope.reasoning_effort,
            model_target_id=scope.model_target_id,
            runtime_status=runtime.status,
            queued_position=runtime.queued_position,
            created_at=scope.created_at,
            updated_at=scope.updated_at,
            archived_at=scope.archived_at,
        )

    def _validated_active_id(self) -> str | None:
        active = self._state.active_conversation_id
        if active is None:
            return None
        try:
            scope = self.scope_store.load(active)
        except (FileNotFoundError, ValueError):
            scope = None
        deletion = self._state.deletions.get(active)
        if (
            scope is None
            or scope.archived_at is not None
            or (deletion is not None and self._deletion_hides_live_scope(deletion))
        ):
            self._state.active_conversation_id = None
            self._save_state()
            return None
        return active

    def _list_summaries(self, *, include_archived: bool) -> tuple[ConversationSummary, ...]:
        summaries: list[ConversationSummary] = []
        for conversation_id in self._scope_ids():
            deletion = self._state.deletions.get(conversation_id)
            if deletion is not None and self._deletion_hides_live_scope(deletion):
                continue
            try:
                scope = self.scope_store.load(conversation_id)
            except (FileNotFoundError, ValueError) as exc:
                LOGGER.warning("Conversacion invalida omitida del catalogo: %s", conversation_id)
                LOGGER.debug("Detalle de conversacion invalida: %s", exc)
                continue
            if scope.archived_at is not None and not include_archived:
                continue
            summaries.append(self._summary(scope))
        summaries.sort(key=lambda item: item.conversation_id)
        summaries.sort(key=lambda item: item.updated_at, reverse=True)
        return tuple(summaries)

    def _load_live_scope(self, conversation_id: str, *, allow_archived: bool) -> ConversationScope:
        deletion = self._state.deletions.get(conversation_id)
        if deletion is not None and self._deletion_hides_live_scope(deletion):
            raise ConversationConflictError("La conversacion tiene un borrado pendiente")
        try:
            scope = self.scope_store.load(conversation_id)
        except FileNotFoundError as exc:
            raise ConversationNotFoundError("Conversacion no encontrada") from exc
        if scope.archived_at is not None and not allow_archived:
            raise ConversationConflictError("La conversacion esta archivada")
        return scope

    def _deletion_hides_live_scope(self, record: _DeletionRecord) -> bool:
        if record.phase != "intent":
            return True
        source = self.scope_store.conversation_dir(record.conversation_id)
        return not source.exists() or is_link_or_reparse_point(source)

    def _reject_live_work(self, conversation_id: str, *, operation: str) -> None:
        status = self._state.runtime.get(conversation_id, _RuntimeEntry()).status
        if status in {
            ConversationRuntimeStatus.RUNNING,
            ConversationRuntimeStatus.QUEUED,
            ConversationRuntimeStatus.AWAITING_APPROVAL,
        }:
            raise UnsafeConversationDeleteError(f"No se puede {operation} una conversacion con trabajo en curso")

    def _resume_deletion(
        self,
        record: _DeletionRecord,
    ) -> None:
        conversation_id = record.conversation_id
        source = self.scope_store.conversation_dir(conversation_id)
        quarantine = self.conversations_root / record.quarantine_name
        try:
            with self.scope_store._lock:
                self._assert_private_root_unchanged()
                source_exists = source.exists() or is_link_or_reparse_point(source)
                quarantine_exists = quarantine.exists() or is_link_or_reparse_point(quarantine)
                if source_exists and quarantine_exists:
                    raise UnsafeConversationDeleteError("Estado de borrado ambiguo")
                if record.phase == "intent":
                    try:
                        quarantine_identity = self._quarantine_intent(record, source=source)
                    except Exception:
                        if (
                            source.exists()
                            and not is_link_or_reparse_point(source)
                            and not quarantine.exists()
                            and not is_link_or_reparse_point(quarantine)
                        ):
                            self._state.deletions.pop(conversation_id, None)
                            self._save_state()
                        raise
                elif record.phase == "quarantined":
                    if source_exists:
                        raise UnsafeConversationDeleteError("El origen reaparecio durante el borrado")
                    if quarantine_exists:
                        quarantine_identity = self._validated_quarantine(record)
                    else:
                        raise UnsafeConversationDeleteError("La cuarentena desaparecio antes de completar hooks")
                elif record.phase == "purging":
                    if source_exists:
                        raise UnsafeConversationDeleteError("El origen reaparecio durante el purge")
                    if not quarantine_exists:
                        self._assert_source_absent(record)
                        self._finish_deletion_record(record)
                        return
                    self._validated_purge_target(record)
                    quarantine_identity = None
                else:
                    raise UnsafeConversationDeleteError("Fase de borrado invalida")
            if record.phase == "purging":
                with self.scope_store._lock:
                    self._assert_source_absent(record)
                    self._validated_purge_target(record)
                    shutil.rmtree(quarantine)
                    self._finish_deletion_record(record)
                return
            completed = list(record.completed_hook_ids)
            context = ConversationDeleteContext(conversation_id, record.deletion_id, quarantine.resolve())
            for hook_id in record.hook_ids:
                if hook_id in completed:
                    continue
                hook = self._cleanup_hooks.get(hook_id)
                if hook is None:
                    raise ConversationConflictError("Falta un hook requerido para reanudar el borrado")
                hook.cleanup(context)
                with self.scope_store._lock:
                    self._assert_source_absent(record)
                    self._validated_quarantine(record, expected_identity=quarantine_identity)
                    completed.append(hook_id)
                    record.completed_hook_ids = tuple(completed)
                    self._save_state()
            with self.scope_store._lock:
                self._assert_source_absent(record)
                quarantine_identity = self._validated_quarantine(
                    record,
                    expected_identity=quarantine_identity,
                )
                record.quarantine_identity = quarantine_identity
                record.phase = "purging"
                self._save_state()
                self._assert_source_absent(record)
                self._validated_purge_target(record)
                shutil.rmtree(quarantine)
                self._finish_deletion_record(record)
        except ConversationDeletionPendingError:
            raise
        except Exception as exc:
            LOGGER.warning("Borrado de conversacion pendiente: %s", conversation_id)
            raise ConversationDeletionPendingError(conversation_id, record.deletion_id) from exc

    def _quarantine_intent(
        self,
        record: _DeletionRecord,
        *,
        source: Path,
        expected_identity: tuple[int, int, int] | None = None,
    ) -> tuple[int, int, int]:
        if record.phase != "intent":
            raise UnsafeConversationDeleteError("El journal no esta en fase intent")
        quarantine = self.conversations_root / record.quarantine_name
        source_exists = source.exists() or is_link_or_reparse_point(source)
        quarantine_exists = quarantine.exists() or is_link_or_reparse_point(quarantine)
        if source_exists and quarantine_exists:
            raise UnsafeConversationDeleteError("Estado de borrado ambiguo")
        if source_exists:
            validated, identity, _scope = self._validated_source(
                record.conversation_id,
                expected_updated_at=record.expected_updated_at,
            )
            if expected_identity is not None and identity != expected_identity:
                raise UnsafeConversationDeleteError("La conversacion cambio durante el borrado")
            if _path_identity(validated) != identity:
                raise UnsafeConversationDeleteError("La conversacion cambio durante el borrado")
            self._assert_private_root_unchanged()
            if quarantine.exists() or is_link_or_reparse_point(quarantine):
                raise UnsafeConversationDeleteError("La cuarentena de borrado ya existe")
            os.replace(validated, quarantine)
        elif not quarantine_exists:
            raise UnsafeConversationDeleteError("El estado intent no conserva origen ni cuarentena")
        quarantine_identity = self._validated_quarantine(record)
        record.phase = "quarantined"
        self._save_state()
        return quarantine_identity

    def _assert_source_absent(self, record: _DeletionRecord) -> None:
        source = self.scope_store.conversation_dir(record.conversation_id)
        if source.exists() or is_link_or_reparse_point(source):
            raise UnsafeConversationDeleteError("El origen reaparecio durante el borrado")

    def _finish_deletion_record(self, record: _DeletionRecord) -> None:
        self._assert_source_absent(record)
        conversation_id = record.conversation_id
        self._state.deletions.pop(conversation_id, None)
        self._state.runtime.pop(conversation_id, None)
        if self._state.active_conversation_id == conversation_id:
            self._state.active_conversation_id = None
        self._save_state()

    def _validated_source(
        self,
        conversation_id: str,
        *,
        expected_updated_at: str | None,
    ) -> tuple[Path, tuple[int, int, int], ConversationScope]:
        validate_conversation_id(conversation_id)
        self._assert_private_root_unchanged()
        source = self.scope_store.conversation_dir(conversation_id)
        if not source.exists():
            raise ConversationNotFoundError("Conversacion no encontrada")
        if is_link_or_reparse_point(source):
            raise UnsafeConversationDeleteError("La ruta de conversacion no es segura")
        resolved = source.resolve(strict=True)
        if resolved.parent != self._root_canonical or resolved == self._root_canonical:
            raise UnsafeConversationDeleteError("La ruta de conversacion sale del root privado")
        loaded = self.scope_store.load(conversation_id)
        if loaded.conversation_id != conversation_id:
            raise UnsafeConversationDeleteError("La identidad de conversacion no coincide")
        if not expected_updated_at or loaded.updated_at != expected_updated_at:
            raise UnsafeConversationDeleteError("La confirmacion de borrado esta desactualizada")
        return source, _path_identity(source), loaded

    def _validated_quarantine(
        self,
        record: _DeletionRecord,
        *,
        expected_identity: tuple[int, int, int] | None = None,
    ) -> tuple[int, int, int]:
        expected_name = f".{record.conversation_id}.{record.deletion_id}.deleting"
        if record.quarantine_name != expected_name:
            raise UnsafeConversationDeleteError("Registro de cuarentena invalido")
        quarantine = self.conversations_root / record.quarantine_name
        if not quarantine.exists() or is_link_or_reparse_point(quarantine):
            raise UnsafeConversationDeleteError("La cuarentena de borrado no es segura")
        resolved = quarantine.resolve(strict=True)
        if resolved == self._root_canonical or resolved.parent != self._root_canonical:
            raise UnsafeConversationDeleteError("La cuarentena sale del root privado")
        identity = _path_identity(quarantine)
        if expected_identity is not None and identity != expected_identity:
            raise UnsafeConversationDeleteError("La cuarentena cambio durante el borrado")
        _assert_tree_has_no_reparse_points(quarantine)
        scope_file = quarantine / "scope.json"
        if not scope_file.is_file() or is_link_or_reparse_point(scope_file):
            raise UnsafeConversationDeleteError("La cuarentena no contiene un scope seguro")
        try:
            payload = json.loads(scope_file.read_text(encoding="utf-8", errors="strict"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise UnsafeConversationDeleteError("El scope en cuarentena es invalido") from exc
        if not isinstance(payload, dict):
            raise UnsafeConversationDeleteError("El scope en cuarentena es invalido")
        if (
            type(payload.get("schema")) is not str
            or payload.get("schema") != CONVERSATION_SCOPE_SCHEMA
            or type(payload.get("schema_version")) is not int
            or isinstance(payload.get("schema_version"), bool)
            or payload.get("schema_version") != CONVERSATION_SCOPE_VERSION
            or type(payload.get("conversation_id")) is not str
            or payload.get("conversation_id") != record.conversation_id
            or type(payload.get("updated_at")) is not str
            or payload.get("updated_at") != record.expected_updated_at
        ):
            raise UnsafeConversationDeleteError("El scope en cuarentena no coincide con el journal")
        return identity

    def _validated_purge_target(self, record: _DeletionRecord) -> tuple[int, int, int]:
        expected_name = f".{record.conversation_id}.{record.deletion_id}.deleting"
        expected_identity = record.quarantine_identity
        if record.phase != "purging" or record.quarantine_name != expected_name or expected_identity is None:
            raise UnsafeConversationDeleteError("Registro de purge invalido")
        quarantine = self.conversations_root / record.quarantine_name
        if not quarantine.exists() or is_link_or_reparse_point(quarantine):
            raise UnsafeConversationDeleteError("La cuarentena de purge no es segura")
        resolved = quarantine.resolve(strict=True)
        if resolved == self._root_canonical or resolved.parent != self._root_canonical:
            raise UnsafeConversationDeleteError("La cuarentena sale del root privado")
        identity = _path_identity(quarantine)
        if identity != expected_identity:
            raise UnsafeConversationDeleteError("La cuarentena cambio durante el purge")
        _assert_tree_has_no_reparse_points(quarantine)
        return identity

    def _validate_private_root(self) -> None:
        if is_link_or_reparse_point(self.conversations_root):
            raise UnsafeConversationDeleteError("El root privado de conversaciones no es seguro")
        self._root_canonical = self.conversations_root.resolve(strict=True)
        self._root_identity = _path_identity(self.conversations_root)

    def _assert_private_root_unchanged(self) -> None:
        if is_link_or_reparse_point(self.conversations_root):
            raise UnsafeConversationDeleteError("El root privado de conversaciones no es seguro")
        if self.conversations_root.resolve(strict=True) != self._root_canonical:
            raise UnsafeConversationDeleteError("El root privado de conversaciones cambio")
        if _path_identity(self.conversations_root) != self._root_identity:
            raise UnsafeConversationDeleteError("El root privado de conversaciones cambio")

    def _scope_ids(self) -> tuple[str, ...]:
        values: list[str] = []
        for child in self.conversations_root.iterdir():
            if child.name.startswith(".") or not child.is_dir() or is_link_or_reparse_point(child):
                continue
            if (child / "scope.json").is_file():
                values.append(child.name)
        return tuple(sorted(values))

    def _refresh_state(self) -> None:
        self._state = self._load_state()

    def _load_state(self) -> _CatalogState:
        if not self.state_file.exists():
            self._integrity_lost = self._durable_integrity_blocked()
            return _CatalogState()
        try:
            payload = json.loads(self.state_file.read_text(encoding="utf-8", errors="strict"))
            if not isinstance(payload, dict):
                raise ValueError("Catalogo invalido")
            expected_keys = {
                "schema",
                "schema_version",
                "active_conversation_id",
                "runtime",
                "deletions",
            }
            if set(payload) != expected_keys:
                raise ValueError("Campos de catalogo invalidos")
            if (
                type(payload.get("schema")) is not str
                or payload.get("schema") != CATALOG_SCHEMA
                or type(payload.get("schema_version")) is not int
                or isinstance(payload.get("schema_version"), bool)
                or payload.get("schema_version") != CATALOG_VERSION
            ):
                raise ValueError("Version de catalogo no soportada")
            runtime_payload = payload["runtime"]
            deletion_payload = payload["deletions"]
            if not isinstance(runtime_payload, dict) or not isinstance(deletion_payload, dict):
                raise ValueError("Catalogo invalido")
            active_raw = payload["active_conversation_id"]
            if active_raw is None:
                active = None
            elif type(active_raw) is str and active_raw and validate_conversation_id(active_raw) == active_raw:
                active = active_raw
            else:
                raise ValueError("active_conversation_id invalido")
            runtime: dict[str, _RuntimeEntry] = {}
            for key, value in runtime_payload.items():
                if type(key) is not str:
                    raise ValueError("Clave runtime invalida")
                conversation_id = validate_conversation_id(key)
                if conversation_id != key:
                    raise ValueError("Clave runtime invalida")
                runtime[conversation_id] = _RuntimeEntry.from_dict(value)
            deletions: dict[str, _DeletionRecord] = {}
            for key, value in deletion_payload.items():
                if type(key) is not str:
                    raise ValueError("Clave de borrado invalida")
                conversation_id = validate_conversation_id(key)
                record = _DeletionRecord.from_dict(value)
                if conversation_id != key or record.conversation_id != conversation_id:
                    raise ValueError("Clave de borrado invalida")
                deletions[conversation_id] = record
            loaded = _CatalogState(
                active_conversation_id=active,
                runtime=runtime,
                deletions=deletions,
            )
            self._integrity_lost = self._durable_integrity_blocked()
            return loaded
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            LOGGER.warning("Catalogo de conversaciones invalido; se reconstruye desde scopes")
            LOGGER.debug("Detalle de catalogo invalido: %s", exc)
            self._integrity_lost = True
            deletions = _salvage_deletions(locals().get("payload"))
            self._preserve_corrupt_state()
            recovered = _CatalogState(deletions=deletions)
            if deletions:
                rendered = json.dumps(recovered.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
                write_private_text(self.state_file, rendered, retries=3)
            return recovered

    def _durable_integrity_blocked(self) -> bool:
        return self.integrity_marker.exists() or (
            next(self.data_root.glob(f"{self.state_file.name}.*.corrupt"), None) is not None
        )

    def _save_state(self) -> None:
        rendered = json.dumps(self._state.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        write_private_text(self.state_file, rendered, retries=3)

    def _preserve_corrupt_state(self) -> None:
        try:
            sidecar = self.state_file.with_name(f"{self.state_file.name}.{uuid4().hex}.corrupt")
            os.replace(self.state_file, sidecar)
        except OSError:
            LOGGER.warning("No se pudo preservar el catalogo corrupto")
        try:
            write_private_text(self.integrity_marker, "reconciliacion requerida\n", retries=3)
        except OSError:
            LOGGER.warning("No se pudo persistir el bloqueo de integridad del catalogo")

    def _require_trusted_destructive_state(self, *, allow_quarantined: bool = False) -> None:
        corrupt_sidecar_exists = (
            next(
                self.data_root.glob(f"{self.state_file.name}.*.corrupt"),
                None,
            )
            is not None
        )
        blocked = self._integrity_lost or self.integrity_marker.exists() or corrupt_sidecar_exists
        safely_quarantined = allow_quarantined and self._all_deletions_are_safely_quarantined()
        if blocked and not safely_quarantined:
            raise UnsafeConversationDeleteError("El estado del catalogo requiere reconciliacion antes de borrar")

    def _all_deletions_are_safely_quarantined(self) -> bool:
        if not self._state.deletions:
            return False
        with self.scope_store._lock:
            for record in self._state.deletions.values():
                source = self.scope_store.conversation_dir(record.conversation_id)
                if source.exists() or is_link_or_reparse_point(source):
                    return False
                try:
                    quarantine = self.conversations_root / record.quarantine_name
                    if record.phase == "quarantined":
                        self._validated_quarantine(record)
                    elif record.phase == "purging":
                        if quarantine.exists() or is_link_or_reparse_point(quarantine):
                            self._validated_purge_target(record)
                    else:
                        return False
                except UnsafeConversationDeleteError:
                    return False
        return True

    def _recover_volatile_runtime(self) -> None:
        changed = False
        leases: list[ConversationLease] = []
        try:
            for conversation_id, entry in tuple(self._state.runtime.items()):
                if entry.status in {ConversationRuntimeStatus.RUNNING, ConversationRuntimeStatus.QUEUED}:
                    try:
                        leases.append(ConversationLease.acquire(self.data_root, conversation_id))
                    except ConversationLeaseBusy:
                        continue  # Otro host vivo conserva la autoridad sobre este runtime.
                    self._state.runtime[conversation_id] = _RuntimeEntry(status=ConversationRuntimeStatus.INTERRUPTED)
                    changed = True
            if changed:
                self._save_state()
        finally:
            for lease in leases:
                lease.close()


def _path_identity(path: Path) -> tuple[int, int, int]:
    metadata = path.stat(follow_symlinks=False)
    return metadata.st_dev, metadata.st_ino, stat.S_IFMT(metadata.st_mode)


def _assert_tree_has_no_reparse_points(root: Path) -> None:
    pending = [root]
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    while pending:
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise UnsafeConversationDeleteError("No se pudo validar la cuarentena completa") from exc
        for entry in entries:
            try:
                metadata = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise UnsafeConversationDeleteError("No se pudo validar una entrada de cuarentena") from exc
            attributes = int(getattr(metadata, "st_file_attributes", 0) or 0)
            if (
                stat.S_ISLNK(metadata.st_mode)
                or attributes & reparse_attribute
                or bool(getattr(metadata, "st_reparse_tag", 0))
            ):
                raise UnsafeConversationDeleteError("La cuarentena contiene un enlace o reparse point")
            if stat.S_ISDIR(metadata.st_mode):
                pending.append(Path(entry.path))


def _safe_string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("Lista persistida invalida")
    if any(type(item) is not str or not item or item != item.strip() for item in value):
        raise ValueError("Lista persistida invalida")
    if len(set(value)) != len(value):
        raise ValueError("Lista persistida contiene duplicados")
    return tuple(value)


def _optional_path_identity(value: object) -> tuple[int, int, int] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 3 or any(type(item) is not int or item < 0 for item in value):
        raise ValueError("Identidad de cuarentena invalida")
    return value[0], value[1], value[2]


def _required_string(payload: dict[object, object], key: str) -> str:
    value = payload.get(key)
    if type(value) is not str or not value or value != value.strip():
        raise ValueError("Campo persistido invalido")
    return value


def _salvage_deletions(payload: object) -> dict[str, _DeletionRecord]:
    if not isinstance(payload, dict) or not isinstance(payload.get("deletions"), dict):
        return {}
    recovered: dict[str, _DeletionRecord] = {}
    for key, value in payload["deletions"].items():
        try:
            if type(key) is not str:
                raise ValueError("Clave de borrado invalida")
            conversation_id = validate_conversation_id(key)
            record = _DeletionRecord.from_dict(value)
        except (TypeError, ValueError):
            continue
        if conversation_id == key and record.conversation_id == conversation_id:
            recovered[conversation_id] = record
    return recovered
