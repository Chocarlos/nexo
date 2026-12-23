"""Private, conversation-scoped storage for user attachments.

The public surface is deliberately ID based.  Original picker/drop paths are
used only while staging and are never persisted or returned to consumers.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import stat
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Protocol

from nexo.attachment_cancellation import CancellationProbe, may_publish
from nexo.attachment_cancellation import cancelled as _cancelled
from nexo.attachment_source_policy import AttachmentSource as AttachmentSource
from nexo.attachment_source_policy import AttachmentStageItem as AttachmentStageItem
from nexo.attachment_source_policy import check_attachment_fd, resolve_attachment_source
from nexo.attachment_staging import (
    _SHA256_RE,
    _normalize_display_name,
    _normalize_mime_type,
    _portable_display_name,
    _validate_attachment_id,
    _validate_conversation_id,
    _validate_operation_id,
)
from nexo.attachment_staging import (
    AttachmentRef as AttachmentRef,
)
from nexo.attachment_staging import (
    AttachmentStageBatchResult as AttachmentStageBatchResult,
)
from nexo.attachment_staging import (
    AttachmentStageProgress as AttachmentStageProgress,
)
from nexo.attachment_store import (
    COPY_CHUNK_BYTES as COPY_CHUNK_BYTES,
)
from nexo.attachment_store import (
    DEFAULT_MAX_PROVIDER_BYTES as DEFAULT_MAX_PROVIDER_BYTES,
)
from nexo.attachment_store import (
    DEFAULT_MAX_THUMBNAIL_BYTES as DEFAULT_MAX_THUMBNAIL_BYTES,
)
from nexo.attachment_store import AttachmentContentPort as AttachmentContentPort
from nexo.attachment_store import (
    AttachmentContentTooLarge as AttachmentContentTooLarge,
)
from nexo.attachment_store import (
    AttachmentError as AttachmentError,
)
from nexo.attachment_store import (
    AttachmentIdentityDeleteUnavailable as AttachmentIdentityDeleteUnavailable,
)
from nexo.attachment_store import AttachmentMaterializationPort as AttachmentMaterializationPort
from nexo.attachment_store import (
    AttachmentNotFoundError as AttachmentNotFoundError,
)
from nexo.attachment_store import (
    AttachmentOwnershipError as AttachmentOwnershipError,
)
from nexo.attachment_store import (
    AttachmentStageCancelled as AttachmentStageCancelled,
)
from nexo.attachment_store import ConversationDirectoryPort as ConversationDirectoryPort
from nexo.attachment_store import (
    DirectoryIdentity as DirectoryIdentity,
)
from nexo.attachment_store import (
    _artifact_metadata_matches,
    _assert_directory_identity,
    _capture_directory_identity,
    _capture_regular_artifact,
    _content_identity,
    _file_identity,
    _fsync_directory,
    _fsync_directory_fd,
    _harden_verified_directory,
    _metadata_is_link_or_reparse,
    _open_verified_blob,
    _open_verified_directory_fd,
    _OwnedArtifact,
    _path_is_link_or_reparse,
    _prepare_private_directory,
    _replace_between_verified_directories,
    _restrict_file,
    _unlink_exact_artifact_windows,
    _validate_positive_limit,
    _validate_provider_limit,
    _validate_thumbnail_limit,
    _verify_existing_blob,
)
from nexo.context_items import ExtractionStatus
from nexo.jobs import utc_now
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.storage import harden_directory
from nexo.workspace_locks import WorkspaceLockManager

if TYPE_CHECKING:
    from nexo.attachment_artifacts import AttachmentArtifactRecord

LOGGER = logging.getLogger(__name__)

ATTACHMENT_STORE_SCHEMA = "nexo.conversation_attachments"
ATTACHMENT_STORE_VERSION = 1
MAX_STAGED_ATTACHMENT_BYTES = 512 * 1024 * 1024
MAX_STAGED_BATCH_BYTES = 1024 * 1024 * 1024
MAX_STAGED_BATCH_ITEMS = 32

_STORE_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[Path, threading.RLock] = {}
_STORE_READ_LEASES: dict[Path, dict[str, int]] = {}
_POSIX_DESCRIPTOR_DELETE_AVAILABLE = (
    os.name == "posix"
    and os.stat in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
)


ProgressCallback = Callable[[AttachmentStageProgress], None]
AuditCallback = Callable[[str, dict[str, object]], None]


class AttachmentStoreFactory(Protocol):
    """Bridge-owned resolver for a previously authorized conversation scope."""

    def __call__(self, conversation_id: str) -> ConversationAttachmentStore: ...


class ConversationAttachmentStore:
    """Thread-safe private blob/ref store scoped to exactly one conversation."""

    def __init__(
        self,
        conversation_root: Path,
        conversation_id: str,
        *,
        audit_callback: AuditCallback | None = None,
        _require_existing_conversation: bool = False,
    ) -> None:
        self.conversation_id = _validate_conversation_id(conversation_id)
        requested_root = Path(conversation_root).expanduser()
        existing_root_identity: DirectoryIdentity | None = None
        if _require_existing_conversation:
            if requested_root.name != self.conversation_id:
                raise AttachmentOwnershipError("El root existente no corresponde a la conversacion solicitada")
            if _path_is_link_or_reparse(requested_root):
                raise AttachmentError("El root de conversacion existente no puede ser link ni reparse point")
            try:
                existing_root_identity = _capture_directory_identity(
                    requested_root,
                    label="root de conversacion existente",
                )
            except AttachmentError as exc:
                if not requested_root.exists():
                    raise AttachmentNotFoundError("La conversacion existente ya no esta disponible") from exc
                raise
            try:
                self._conversation_root = requested_root.resolve(strict=True)
            except OSError as exc:
                raise AttachmentNotFoundError("La conversacion existente ya no esta disponible") from exc
            if not self._conversation_root.is_dir():
                raise AttachmentNotFoundError("El root de conversacion existente no es un directorio")
        else:
            self._conversation_root = requested_root.resolve()
        self._root = self._conversation_root / "attachments"
        self._blobs = self._root / "blobs"
        self._partials = self._root / "partials"
        self._thumbnails = self._root / "thumbnails"
        self._artifacts = self._root / "artifacts"
        self._artifact_key_file = self._root / "artifact-key.json"
        self._refs_file = self._root / "refs.json"
        self._audit_callback = audit_callback
        if not _require_existing_conversation:
            self._conversation_root.mkdir(parents=True, exist_ok=True)
            harden_directory(self._conversation_root)
        else:
            assert existing_root_identity is not None
            _assert_directory_identity(
                self._conversation_root,
                expected_identity=existing_root_identity,
                label="root de conversacion existente",
            )
            _harden_verified_directory(
                self._conversation_root,
                expected_identity=existing_root_identity,
            )
            # chmod(0700) changes st_mode on POSIX. Rebind after hardening so
            # our own permission change is not mistaken for an owner swap.
            existing_root_identity = _capture_directory_identity(
                self._conversation_root,
                label="root de conversacion existente endurecido",
            )
        self._catalog_root = self._conversation_root.parent
        self._catalog_root_identity = _capture_directory_identity(
            self._catalog_root,
            label="catalogo de conversaciones",
        )
        self._conversation_root_identity = _capture_directory_identity(
            self._conversation_root,
            label="root de conversacion",
        )
        if existing_root_identity is not None and self._conversation_root_identity != existing_root_identity:
            raise AttachmentError("La identidad del root de conversacion existente cambio durante el constructor")
        _prepare_private_directory(
            self._root,
            expected_parent=self._conversation_root,
            create_parents=False,
            expected_parent_identity=self._conversation_root_identity,
        )
        for directory in (self._blobs, self._partials, self._thumbnails, self._artifacts):
            _prepare_private_directory(directory, expected_parent=self._root, create_parents=False)
        if _path_is_link_or_reparse(self._refs_file):
            raise AttachmentError("El indice privado de adjuntos no puede ser symlink")
        self._private_directory_identities = self._capture_private_directory_identities()
        with _STORE_LOCKS_GUARD:
            self._lock = _STORE_LOCKS.setdefault(self._root, threading.RLock())
            self._read_leases = _STORE_READ_LEASES.setdefault(self._root, {})
        self._artifact_record_guard = WorkspaceLockManager(self._refs_file, create_parent=False)

    @classmethod
    def for_existing_conversation(
        cls,
        conversation_root: Path,
        conversation_id: str,
        *,
        audit_callback: AuditCallback | None = None,
    ) -> ConversationAttachmentStore:
        """Bind to an existing conversation without ever recreating its root."""

        return cls(
            conversation_root,
            conversation_id,
            audit_callback=audit_callback,
            _require_existing_conversation=True,
        )

    @classmethod
    def for_existing_scope(
        cls,
        scope_store: ConversationDirectoryPort,
        conversation_id: str,
        *,
        audit_callback: AuditCallback | None = None,
    ) -> ConversationAttachmentStore:
        """Resolve and bind an existing conversation through its trusted scope store."""

        normalized_id = _validate_conversation_id(conversation_id)
        return cls.for_existing_conversation(
            scope_store.conversation_dir(normalized_id),
            normalized_id,
            audit_callback=audit_callback,
        )

    def _capture_private_directory_identities(self) -> dict[Path, DirectoryIdentity]:
        return {
            directory: _capture_directory_identity(directory, label="directorio privado de adjuntos")
            for directory in (self._root, self._blobs, self._partials, self._thumbnails, self._artifacts)
        }

    def _assert_catalog_identity(self) -> None:
        _assert_directory_identity(
            self._catalog_root,
            expected_identity=self._catalog_root_identity,
            label="catalogo de conversaciones",
        )

    def _find_relocated_conversation_root(self) -> Path | None:
        """Find a sibling quarantine by captured identity, only for owned-artifact cleanup."""

        try:
            self._assert_catalog_identity()
            candidates = tuple(self._catalog_root.iterdir())
        except (AttachmentError, OSError):
            return None
        matches: list[Path] = []
        for candidate in candidates:
            if _path_is_link_or_reparse(candidate):
                continue
            try:
                metadata = os.lstat(candidate)
            except OSError:
                continue
            if stat.S_ISDIR(metadata.st_mode) and _file_identity(metadata) == self._conversation_root_identity:
                matches.append(candidate)
        return matches[0] if len(matches) == 1 else None

    def _owned_artifact_candidates(self, path: Path) -> tuple[Path, ...]:
        candidates = [path]
        try:
            relative = path.relative_to(self._conversation_root)
        except ValueError:
            return tuple(candidates)
        relocated_root = self._find_relocated_conversation_root()
        if relocated_root is not None and relocated_root != self._conversation_root:
            candidates.append(relocated_root / relative)
        return tuple(candidates)

    def _remove_owned_artifact(self, artifact: _OwnedArtifact, *, allow_relocated: bool = True) -> bool:
        """Remove only the exact inode/file-id created by this store operation."""

        candidates = self._owned_artifact_candidates(artifact.path) if allow_relocated else (artifact.path,)
        for candidate in candidates:
            try:
                if _unlink_exact_artifact(candidate, expected_identity=artifact.identity):
                    return True
            except FileNotFoundError:
                continue
            except OSError as exc:
                if not candidate.exists() and not candidate.is_symlink():
                    continue
                raise AttachmentError("No se pudo eliminar el artefacto privado por identidad") from exc
            except AttachmentError:
                raise
            else:
                continue
        return False

    def _atomic_write_existing_parent(self, target: Path, payload: bytes, *, parent: Path) -> None:
        """Atomically replace a private file without creating any parent directory."""

        if target.parent != parent or parent not in self._private_directory_identities:
            raise AttachmentError("Destino privado fuera del layout autorizado")
        self._assert_private_layout(parent)
        if _path_is_link_or_reparse(target):
            raise AttachmentError("Destino privado no puede ser link ni reparse point")
        temporary = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.{os.urandom(6).hex()}.tmp")
        artifact: _OwnedArtifact | None = None
        completed = False
        parent_fd: int | None = None
        parent_guard_fd: int | None = None
        try:
            if os.name == "posix":
                parent_fd = _open_verified_directory_fd(
                    parent,
                    expected_identity=self._private_directory_identities[parent],
                )
                fd = os.open(
                    temporary.name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o600,
                    dir_fd=parent_fd,
                )
            else:  # pragma: no cover - Windows uses path-bound directory guards
                parent_guard_fd = _open_verified_directory_fd(
                    parent,
                    expected_identity=self._private_directory_identities[parent],
                )
                fd = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o600,
                )
            try:
                artifact = _OwnedArtifact(temporary, _file_identity(os.fstat(fd)))
                handle = os.fdopen(fd, "wb", closefd=True)
            except BaseException:
                os.close(fd)
                raise
            with handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            _restrict_file(temporary)
            # This is the final authorization check immediately before the
            # atomic commit. os.replace then linearizes before or after a move.
            self._assert_private_layout(parent)
            if _path_is_link_or_reparse(target):
                raise AttachmentError("Destino privado no puede ser link ni reparse point")
            if parent_fd is not None:
                if _file_identity(os.fstat(parent_fd)) != self._private_directory_identities[parent]:
                    raise AttachmentError("La identidad del parent privado cambio antes del commit")
                os.replace(
                    temporary.name,
                    target.name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                )
            else:
                assert parent_guard_fd is not None
                if _file_identity(os.fstat(parent_guard_fd)) != self._private_directory_identities[parent]:
                    raise AttachmentError("La identidad del parent privado cambio antes del commit")
                os.replace(temporary, target)
            # The temporary inode is now published at the final name. Keep its
            # captured identity so a later fsync failure removes that exact file.
            artifact = _OwnedArtifact(target, artifact.identity)
            self._assert_private_layout(parent)
            _fsync_directory(parent)
            completed = True
        except FileNotFoundError as exc:
            raise AttachmentError("El root privado desaparecio antes del commit atomico") from exc
        finally:
            if not completed and artifact is not None:
                self._remove_owned_artifact(artifact)
            if parent_fd is not None:
                os.close(parent_fd)
            if parent_guard_fd is not None:
                os.close(parent_guard_fd)

    def stage(
        self,
        source_path: Path | str,
        *,
        source: AttachmentSource | str,
        display_name: str | None = None,
        mime_type: str | None = None,
        progress_callback: ProgressCallback | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> AttachmentRef:
        """Freeze an authorized regular file into private content-addressed storage.

        Copying is streaming and unbounded by policy; only later extraction and
        provider reads have budgets.  A failed/cancelled copy never creates a ref.
        """

        result = self.stage_many(
            (
                AttachmentStageItem(
                    source_path=source_path,
                    source=source,
                    display_name=display_name,
                    mime_type=mime_type,
                ),
            ),
            operation_id=f"stage-{os.getpid()}-{threading.get_ident()}-{os.urandom(6).hex()}",
            progress_callback=progress_callback,
            cancellation=cancellation,
        )
        return result.refs[0]

    def stage_many(
        self,
        items: Sequence[AttachmentStageItem],
        *,
        operation_id: str,
        progress_callback: ProgressCallback | None = None,
        cancellation: CancellationProbe | None = None,
        source_roots: tuple[Path, ...] | None = None,
    ) -> AttachmentStageBatchResult:
        """Stage a batch as one manifest transaction.

        The returned refs preserve input order.  ``item_index`` in progress
        events is zero-based.  If any item fails or the shared cancellation
        probe fires, no new ref or blob from this batch remains.  Blobs that
        existed before the operation are never removed by rollback.
        """

        normalized_operation_id = _validate_operation_id(operation_id)
        if isinstance(items, (str, bytes)) or not isinstance(items, Sequence):
            raise TypeError("items debe ser una secuencia de AttachmentStageItem")
        normalized_items = tuple(items)
        if not normalized_items:
            raise ValueError("stage_many requiere al menos un item")
        if len(normalized_items) > MAX_STAGED_BATCH_ITEMS:
            raise AttachmentContentTooLarge("El batch de adjuntos excede el maximo de archivos")
        if any(not isinstance(item, AttachmentStageItem) for item in normalized_items):
            raise TypeError("items debe contener solo AttachmentStageItem")
        if _cancelled(cancellation):
            raise AttachmentStageCancelled("Copia de adjuntos cancelada")
        with self._lock:
            self._assert_private_layout(self._blobs, self._partials)
            base_refs = self._read_refs()
            refs = dict(base_refs)
            created_blobs: dict[Path, DirectoryIdentity] = {}
            staged: list[tuple[AttachmentRef, bool, int]] = []
            batch_bytes_copied = 0
            manifest_attempted = False
            try:
                for item_index, item in enumerate(normalized_items):
                    if _cancelled(cancellation):
                        raise AttachmentStageCancelled("Copia de adjuntos cancelada")
                    staged.append(
                        self._stage_item_locked(
                            item,
                            refs=refs,
                            preexisting_ref_ids=set(base_refs),
                            created_blobs=created_blobs,
                            operation_id=normalized_operation_id,
                            item_index=item_index,
                            item_count=len(normalized_items),
                            batch_bytes_before=batch_bytes_copied,
                            progress_callback=progress_callback,
                            cancellation=cancellation,
                            source_roots=source_roots,
                        )
                    )
                    batch_bytes_copied += staged[-1][2]
                if not may_publish(cancellation):
                    raise AttachmentStageCancelled("Copia de adjuntos cancelada")
                if refs != base_refs:
                    manifest_attempted = True
                    self._write_refs(refs)
            except BaseException as original_error:
                rollback_errors: list[BaseException] = []
                if manifest_attempted:
                    try:
                        self._write_refs(base_refs)
                    except BaseException as restore_exc:
                        rollback_errors.append(restore_exc)
                for blob, identity in created_blobs.items():
                    try:
                        removed = self._remove_owned_artifact(_OwnedArtifact(blob, identity))
                    except BaseException as cleanup_exc:
                        rollback_errors.append(cleanup_exc)
                    else:
                        if not removed:
                            rollback_errors.append(
                                AttachmentError(f"No se pudo revertir el blob de staging: {blob.name}")
                            )
                if rollback_errors:
                    raise AttachmentError(
                        f"Rollback incompleto del batch de adjuntos ({len(rollback_errors)} fallo(s))"
                    ) from original_error
                raise

            for ref, deduplicated, _copied in staged:
                self._audit("attachment_deduplicated" if deduplicated else "attachment_staged", ref)
            ordered_refs = tuple(ref for ref, _deduplicated, _copied in staged)
            unique_refs = tuple({ref.attachment_id: ref for ref in ordered_refs}.values())
            return AttachmentStageBatchResult(
                operation_id=normalized_operation_id,
                refs=ordered_refs,
                created_refs=tuple(ref for ref in unique_refs if ref.attachment_id not in base_refs),
                preexisting_refs=tuple(ref for ref in unique_refs if ref.attachment_id in base_refs),
            )

    def _stage_item_locked(
        self,
        item: AttachmentStageItem,
        *,
        refs: dict[str, AttachmentRef],
        preexisting_ref_ids: set[str],
        created_blobs: dict[Path, DirectoryIdentity],
        operation_id: str,
        item_index: int,
        item_count: int,
        batch_bytes_before: int,
        progress_callback: ProgressCallback | None,
        cancellation: CancellationProbe | None,
        source_roots: tuple[Path, ...] | None,
    ) -> tuple[AttachmentRef, bool, int]:
        try:
            normalized_source = (
                item.source if isinstance(item.source, AttachmentSource) else AttachmentSource(str(item.source))
            )
        except ValueError as exc:
            raise ValueError("source invalido") from exc
        requested = Path(item.source_path).expanduser()
        try:
            canonical = resolve_attachment_source(requested, source_roots)
            before_open = canonical.stat()
        except FileNotFoundError as exc:
            raise FileNotFoundError("Archivo adjunto no encontrado") from exc
        except OSError as exc:
            raise AttachmentError(f"No se pudo inspeccionar el adjunto ({type(exc).__name__})") from exc
        if not stat.S_ISREG(before_open.st_mode):
            raise ValueError("Solo se pueden adjuntar archivos regulares")
        if before_open.st_size > MAX_STAGED_ATTACHMENT_BYTES:
            raise AttachmentContentTooLarge("El adjunto excede el tamano maximo de staging")
        # display_name persistido solo se valida en sentido basico (refs.json previos
        # siguen cargando); la portabilidad se exige al nombre nuevo.
        safe_name = (
            _normalize_display_name(item.display_name) if item.display_name else _portable_display_name(canonical.name)
        )
        safe_mime = _normalize_mime_type(item.mime_type or mimetypes.guess_type(safe_name)[0])

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(canonical, flags)
        except FileNotFoundError as exc:
            raise FileNotFoundError("Archivo adjunto no encontrado al iniciar la copia") from exc
        except OSError as exc:
            raise AttachmentError(f"No se pudo abrir el adjunto ({type(exc).__name__})") from exc
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError("El origen dejo de ser un archivo regular")
            if _file_identity(before_open) != _file_identity(opened):
                raise AttachmentError("El archivo cambio durante la autorizacion")
            if source_roots is not None:
                check_attachment_fd(fd, requested, canonical)
            total_bytes = int(opened.st_size)
            return self._copy_open_file(
                fd,
                initial_stat=opened,
                total_bytes=total_bytes,
                display_name=safe_name,
                mime_type=safe_mime,
                source=normalized_source,
                refs=refs,
                preexisting_ref_ids=preexisting_ref_ids,
                created_blobs=created_blobs,
                operation_id=operation_id,
                item_index=item_index,
                item_count=item_count,
                batch_bytes_before=batch_bytes_before,
                progress_callback=progress_callback,
                cancellation=cancellation,
            )
        finally:
            os.close(fd)

    def _copy_open_file(
        self,
        source_fd: int,
        *,
        initial_stat: os.stat_result,
        total_bytes: int,
        display_name: str,
        mime_type: str,
        source: AttachmentSource,
        refs: dict[str, AttachmentRef],
        preexisting_ref_ids: set[str],
        created_blobs: dict[Path, DirectoryIdentity],
        operation_id: str,
        item_index: int,
        item_count: int,
        batch_bytes_before: int,
        progress_callback: ProgressCallback | None,
        cancellation: CancellationProbe | None,
    ) -> tuple[AttachmentRef, bool, int]:
        self._assert_private_layout(self._blobs, self._partials)
        temp_path = self._partials / f"stage-{os.getpid()}-{threading.get_ident()}-{os.urandom(8).hex()}.part"
        partials_fd = _open_verified_directory_fd(
            self._partials,
            expected_identity=self._private_directory_identities[self._partials],
        )
        try:
            blobs_fd = _open_verified_directory_fd(
                self._blobs,
                expected_identity=self._private_directory_identities[self._blobs],
            )
        except BaseException:
            os.close(partials_fd)
            raise
        digest = hashlib.sha256()
        copied = 0
        completed = False
        temp_artifact: _OwnedArtifact | None = None
        try:
            create_target: Path | str = temp_path.name if os.name == "posix" else temp_path
            create_kwargs = {"dir_fd": partials_fd} if os.name == "posix" else {}
            out_fd = os.open(
                create_target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                0o600,
                **create_kwargs,
            )
            temp_artifact = _OwnedArtifact(temp_path, _file_identity(os.fstat(out_fd)))
            try:
                destination = os.fdopen(out_fd, "wb", closefd=True)
            except BaseException:
                os.close(out_fd)
                raise
            with destination:
                with os.fdopen(os.dup(source_fd), "rb", closefd=True) as source_handle:
                    while True:
                        if _cancelled(cancellation):
                            raise AttachmentStageCancelled("Copia del adjunto cancelada")
                        chunk = source_handle.read(COPY_CHUNK_BYTES)
                        if not chunk:
                            break
                        destination.write(chunk)
                        digest.update(chunk)
                        copied += len(chunk)
                        if copied > MAX_STAGED_ATTACHMENT_BYTES or batch_bytes_before + copied > MAX_STAGED_BATCH_BYTES:
                            raise AttachmentContentTooLarge("El batch de adjuntos excede el tamano maximo de staging")
                        if progress_callback is not None:
                            progress_callback(
                                AttachmentStageProgress(
                                    operation_id=operation_id,
                                    conversation_id=self.conversation_id,
                                    display_name=display_name,
                                    bytes_copied=copied,
                                    total_bytes=total_bytes,
                                    batch_bytes_copied=batch_bytes_before + copied,
                                    item_index=item_index,
                                    item_count=item_count,
                                )
                            )
                    if copied == 0 and progress_callback is not None:
                        progress_callback(
                            AttachmentStageProgress(
                                operation_id=operation_id,
                                conversation_id=self.conversation_id,
                                display_name=display_name,
                                bytes_copied=0,
                                total_bytes=0,
                                batch_bytes_copied=batch_bytes_before,
                                item_index=item_index,
                                item_count=item_count,
                            )
                        )
                    if _cancelled(cancellation):
                        raise AttachmentStageCancelled("Copia del adjunto cancelada")
                    destination.flush()
                    os.fsync(destination.fileno())
            after_copy = os.fstat(source_fd)
            if _content_identity(after_copy) != _content_identity(initial_stat):
                raise AttachmentError("El archivo cambio durante la copia")
            sha256 = digest.hexdigest()
            attachment_id = f"att_{sha256}"
            assert temp_artifact is not None
            existing = refs.get(attachment_id)
            if existing is not None and existing.sha256 != sha256:
                raise AttachmentError("Colision de identidad de adjunto")
            if existing is not None:
                existing_blob = self._blob_path(existing.sha256)
                if _path_is_link_or_reparse(existing_blob):
                    raise AttachmentError("Blob deduplicado invalido")
                if not existing_blob.exists():
                    self._assert_private_layout(self._blobs, self._partials)
                    if attachment_id not in preexisting_ref_ids:
                        created_blobs[existing_blob] = temp_artifact.identity
                    _replace_between_verified_directories(
                        temp_path,
                        existing_blob,
                        source_fd=partials_fd,
                        source_identity=self._private_directory_identities[self._partials],
                        destination_fd=blobs_fd,
                        destination_identity=self._private_directory_identities[self._blobs],
                    )
                    _fsync_directory_fd(blobs_fd)
                else:
                    _verify_existing_blob(existing_blob, size_bytes=copied, sha256=sha256)
                completed = True
                return existing, True, copied
            blob = self._blob_path(sha256)
            if _path_is_link_or_reparse(blob):
                raise AttachmentError("Blob de adjunto no puede ser symlink")
            if blob.exists():
                _verify_existing_blob(blob, size_bytes=copied, sha256=sha256)
            else:
                self._assert_private_layout(self._blobs, self._partials)
                created_blobs[blob] = temp_artifact.identity
                _replace_between_verified_directories(
                    temp_path,
                    blob,
                    source_fd=partials_fd,
                    source_identity=self._private_directory_identities[self._partials],
                    destination_fd=blobs_fd,
                    destination_identity=self._private_directory_identities[self._blobs],
                )
                _fsync_directory_fd(blobs_fd)
            ref = AttachmentRef(
                attachment_id=attachment_id,
                conversation_id=self.conversation_id,
                display_name=display_name,
                mime_type=mime_type,
                size_bytes=copied,
                sha256=sha256,
                source=source.value,
                extraction_status=ExtractionStatus.PENDING.value,
                created_at=utc_now(),
            )
            refs[attachment_id] = ref
            completed = True
            return ref, False, copied
        finally:
            try:
                if temp_artifact is not None and (not completed or temp_path.exists()):
                    if not self._remove_owned_artifact(temp_artifact):
                        raise AttachmentError("No se pudo revertir el parcial de staging por identidad")
            finally:
                os.close(blobs_fd)
                os.close(partials_fd)

    def list(self, *, conversation_id: str | None = None) -> tuple[AttachmentRef, ...]:
        self._require_owner(conversation_id or self.conversation_id)
        with self._lock:
            return tuple(sorted(self._read_refs().values(), key=lambda item: (item.created_at, item.attachment_id)))

    def metadata(self, attachment_id: str, *, conversation_id: str) -> AttachmentRef:
        self._require_owner(conversation_id)
        normalized_id = _validate_attachment_id(attachment_id)
        with self._lock:
            ref = self._read_refs().get(normalized_id)
        if ref is None:
            raise AttachmentNotFoundError(f"Adjunto no encontrado: {normalized_id}")
        return ref

    def update_extraction_status(
        self,
        attachment_id: str,
        status: ExtractionStatus | str,
        *,
        conversation_id: str,
    ) -> AttachmentRef:
        normalized_status = (
            status.value if isinstance(status, ExtractionStatus) else ExtractionStatus(str(status)).value
        )
        with self._lock:
            ref = self.metadata(attachment_id, conversation_id=conversation_id)
            updated = replace(ref, extraction_status=normalized_status)
            refs = self._read_refs()
            refs[updated.attachment_id] = updated
            self._write_refs(refs)
            return updated

    @contextmanager
    def open_stream(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int | None = None,
    ) -> Iterator[BinaryIO]:
        self._require_owner(conversation_id)
        normalized_id = _validate_attachment_id(attachment_id)
        fd: int | None = None
        leased = False
        try:
            with self._lock:
                ref = self._read_refs().get(normalized_id)
                if ref is None:
                    raise AttachmentNotFoundError(f"Adjunto no encontrado: {normalized_id}")
                self._assert_private_layout(self._blobs)
                if max_bytes is not None:
                    _validate_positive_limit(max_bytes, "max_bytes")
                    if ref.size_bytes > max_bytes:
                        raise AttachmentContentTooLarge(
                            f"Adjunto de {ref.size_bytes} bytes excede el limite de lectura de {max_bytes}"
                        )
                target = self._blob_path(ref.sha256)
                try:
                    fd = _open_verified_blob(target, size_bytes=ref.size_bytes, sha256=ref.sha256)
                except AttachmentNotFoundError:
                    raise
                except AttachmentError:
                    raise
                except OSError as exc:
                    raise AttachmentError("Blob de adjunto invalido o alterado") from exc
                self._read_leases[normalized_id] = self._read_leases.get(normalized_id, 0) + 1
                leased = True
                self._audit(
                    "sensitive_attachment_read"
                    if ProjectRiskPolicy.is_sensitive_path(ref.display_name)
                    else "attachment_read",
                    ref,
                )
            with os.fdopen(fd, "rb", closefd=False) as handle:
                yield handle
        finally:
            if fd is not None:
                os.close(fd)
            if leased:
                with self._lock:
                    remaining = self._read_leases.get(normalized_id, 0) - 1
                    if remaining > 0:
                        self._read_leases[normalized_id] = remaining
                    else:
                        self._read_leases.pop(normalized_id, None)

    def read_bytes(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_PROVIDER_BYTES,
    ) -> bytes:
        _validate_provider_limit(max_bytes)
        with self.open_stream(attachment_id, conversation_id=conversation_id, max_bytes=max_bytes) as handle:
            payload = handle.read(max_bytes + 1)
        if len(payload) > max_bytes:
            raise AttachmentContentTooLarge("La lectura excedio el limite acordado")
        return payload

    def write_extraction_artifact(self, attachment_id: str, payload: bytes, *, conversation_id: str) -> None:
        """Persist a bounded extraction preview encrypted for this conversation."""
        from nexo.attachment_crypto import AttachmentKeyStore, seal_private_payload

        self._require_owner(conversation_id)
        normalized_id = _validate_attachment_id(attachment_id)
        raw = bytes(payload)
        if len(raw) > 2 * 1024 * 1024:
            raise AttachmentContentTooLarge("El artefacto de extraccion excede el limite")
        with self._lock:
            ref = self.metadata(normalized_id, conversation_id=conversation_id)
            self._assert_private_layout(self._artifacts)
            key = AttachmentKeyStore.load_or_create(self._artifact_key_file, conversation_id=self.conversation_id)
            encrypted = seal_private_payload(raw, key=key.key, owner=self.conversation_id)
            self._atomic_write_existing_parent(self._artifact_path(normalized_id), encrypted, parent=self._artifacts)
            self._audit("attachment_extraction_artifact_saved", ref, bytes=len(raw))

    def read_extraction_artifact(self, attachment_id: str, *, conversation_id: str) -> bytes:
        """Read and authenticate an extraction preview without exposing a pathname."""
        from nexo.attachment_crypto import AttachmentKeyStore, unseal_private_payload

        self._require_owner(conversation_id)
        normalized_id = _validate_attachment_id(attachment_id)
        with self._lock:
            ref = self.metadata(normalized_id, conversation_id=conversation_id)
            self._assert_private_layout(self._artifacts)
            target = self._artifact_path(normalized_id)
            legacy = self._artifacts / f"{normalized_id}.json.enc"
            if not target.exists() and legacy.exists():
                target = legacy
            try:
                before = os.lstat(target)
                if (
                    not stat.S_ISREG(before.st_mode)
                    or stat.S_ISLNK(before.st_mode)
                    or before.st_size > 2 * 1024 * 1024 + 64
                ):
                    raise AttachmentError("El artefacto de extraccion no es regular o excede el limite")
                flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(target, flags)
                try:
                    opened = os.fstat(descriptor)
                    if _file_identity(opened) != _file_identity(before):
                        raise AttachmentError("El artefacto de extraccion cambio durante la apertura")
                    encrypted = os.read(descriptor, 2 * 1024 * 1024 + 65)
                finally:
                    os.close(descriptor)
            except FileNotFoundError as exc:
                raise AttachmentNotFoundError("Artefacto de extraccion no encontrado") from exc
            key = AttachmentKeyStore.load_or_create(self._artifact_key_file, conversation_id=self.conversation_id)
            payload = unseal_private_payload(
                encrypted, key=key.key, owner=self.conversation_id, max_plaintext_bytes=2 * 1024 * 1024
            )
            self._audit("attachment_extraction_artifact_read", ref, bytes=len(payload))
            return payload

    def save_artifact_record(self, record: AttachmentArtifactRecord, *, expected_revision: int | None = None) -> None:
        """Persist a derived-preview record (strict contract) encrypted for this conversation."""
        from nexo.attachment_artifacts import AttachmentArtifactConflictError

        if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
            raise ValueError("expected_revision debe ser un entero no negativo")
        with self._lock:
            self._assert_private_layout(self._artifacts)
            # Reuse the existing fail-closed OS mutation guard. This is a private
            # record transaction; it does not grant workspace write authority.
            with self._artifact_record_guard.mutation_guard():
                ref = self.metadata(record.attachment_id, conversation_id=self.conversation_id)
                record.validate(ref=ref)
                if expected_revision is not None:
                    if record.revision != expected_revision + 1:
                        raise AttachmentArtifactConflictError("La revision nueva debe seguir a la esperada")
                    try:
                        current = self.load_artifact_record(record.attachment_id, conversation_id=self.conversation_id)
                    except ValueError:
                        if expected_revision != 0:
                            raise
                        current = None  # Regeneration may replace an invalid derived cache.
                    if (current.revision if current else 0) != expected_revision:
                        raise AttachmentArtifactConflictError("El artefacto cambio antes de guardar")
                payload = json.dumps(record.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.write_extraction_artifact(record.attachment_id, payload, conversation_id=self.conversation_id)

    def load_artifact_record(self, attachment_id: str, *, conversation_id: str) -> AttachmentArtifactRecord | None:
        """Return the stored record bound to this blob, None if absent; ValueError if corrupt/foreign."""
        from nexo.attachment_artifacts import AttachmentArtifactRecord

        ref = self.metadata(attachment_id, conversation_id=conversation_id)
        try:
            raw = self.read_extraction_artifact(attachment_id, conversation_id=conversation_id)
        except AttachmentNotFoundError:
            return None
        try:
            record = AttachmentArtifactRecord.from_dict(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Artefacto de adjunto ilegible") from exc
        record.validate(ref=ref)
        return record

    def iter_bytes(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_PROVIDER_BYTES,
        chunk_size: int = COPY_CHUNK_BYTES,
    ) -> Iterator[bytes]:
        _validate_provider_limit(max_bytes)
        _validate_positive_limit(chunk_size, "chunk_size")
        with self.open_stream(attachment_id, conversation_id=conversation_id, max_bytes=max_bytes) as handle:
            remaining = max_bytes
            while remaining:
                chunk = handle.read(min(chunk_size, remaining))
                if not chunk:
                    return
                remaining -= len(chunk)
                yield chunk

    def invoke_authorized_opener(
        self,
        opener: Callable[[BinaryIO], None],
        *,
        attachment_id: str,
        conversation_id: str,
    ) -> None:
        """Invoke a trusted backend consumer with an already verified stream.

        Passing a pathname here allowed a consumer to retain and re-open that
        name after the verification lease ended.  The callback now receives the
        live verified descriptor and cannot accidentally authorize a later
        pathname replacement.
        """

        if not callable(opener):
            raise TypeError("opener debe ser invocable")
        with self.open_stream(
            attachment_id,
            conversation_id=conversation_id,
        ) as stream:
            opener(stream)

    def delete(self, attachment_id: str, *, conversation_id: str) -> bool:
        self._require_owner(conversation_id)
        normalized_id = _validate_attachment_id(attachment_id)
        with self._lock:
            self._assert_private_layout(self._blobs, self._thumbnails, self._artifacts)
            if self._read_leases.get(normalized_id, 0) > 0:
                raise AttachmentError("El adjunto esta en uso por un lector activo")
            refs = self._read_refs()
            refs_before_delete = dict(refs)
            ref = refs.pop(normalized_id, None)
            if ref is None:
                return False
            blob_artifact = None
            if not any(item.sha256 == ref.sha256 for item in refs.values()):
                blob_artifact = _capture_regular_artifact(
                    self._blob_path(ref.sha256),
                    label="blob privado de adjunto",
                    missing_ok=True,
                )
            thumbnail_artifact = _capture_regular_artifact(
                self._thumbnail_path(normalized_id),
                label="miniatura privada de adjunto",
                missing_ok=True,
            )
            extraction_artifacts = tuple(
                artifact
                for artifact in (
                    _capture_regular_artifact(
                        self._artifact_path(normalized_id), label="artefacto de extraccion", missing_ok=True
                    ),
                    _capture_regular_artifact(
                        self._artifacts / f"{normalized_id}.json.enc",
                        label="artefacto de extraccion heredado",
                        missing_ok=True,
                    ),
                )
                if artifact is not None
            )
            self._assert_private_layout(self._blobs, self._thumbnails, self._artifacts)
            artifacts = tuple(
                artifact
                for artifact in (thumbnail_artifact, blob_artifact, *extraction_artifacts)
                if artifact is not None
            )
            if artifacts:
                _require_identity_bound_delete()
            # Publish the logical deletion first so a root handoff cannot make
            # us unlink a new owner's files. Any physical failure restores the
            # original manifest before the error is exposed.
            self._write_refs(refs)
            try:
                for artifact in artifacts:
                    if not self._remove_owned_artifact(artifact, allow_relocated=False):
                        raise AttachmentError("No se pudo eliminar fisicamente el artefacto capturado")
            except BaseException:
                try:
                    self._write_refs(refs_before_delete)
                except BaseException as restore_error:
                    raise AttachmentError("Borrado incompleto: no se pudo restaurar el manifest") from restore_error
                raise
            self._assert_private_layout(self._blobs, self._thumbnails, self._artifacts)
            self._audit("attachment_deleted", ref)
            return True

    def archive(self, *, conversation_id: str) -> tuple[AttachmentRef, ...]:
        """Archive is intentionally non-destructive; lifecycle owner keeps refs/blobs."""
        refs = self.list(conversation_id=conversation_id)
        if refs:
            self._audit("attachments_archived", refs[0], count=len(refs))
        return refs

    def cleanup_partials(self) -> int:
        with self._lock:
            self._assert_private_layout(self._partials)
            artifacts = self._capture_directory_artifacts(self._partials)
            self._assert_private_layout(self._partials)
            if artifacts:
                _require_identity_bound_delete()
            outcomes = tuple(self._remove_owned_artifact(artifact, allow_relocated=False) for artifact in artifacts)
            if not all(outcomes):
                raise AttachmentError("No se pudieron limpiar todos los parciales capturados")
            removed = sum(outcomes)
            self._assert_private_layout(self._partials)
            return removed

    def cleanup_conversation(self, *, conversation_id: str) -> None:
        self._require_owner(conversation_id)
        with self._lock:
            self._assert_private_layout(self._blobs, self._partials, self._thumbnails, self._artifacts)
            if any(count > 0 for count in self._read_leases.values()):
                raise AttachmentError("No se puede limpiar una conversacion con lecturas activas")
            artifacts = self._capture_directory_artifacts(self._root, ignore=self._private_leaf_directories())
            for directory in self._private_leaf_directories():
                artifacts += self._capture_directory_artifacts(directory)
            self._assert_private_layout(self._blobs, self._partials, self._thumbnails, self._artifacts)
            if artifacts:
                _require_identity_bound_delete()
            for artifact in artifacts:
                if not self._remove_owned_artifact(artifact, allow_relocated=False):
                    raise AttachmentError("No se pudieron limpiar todos los artefactos capturados")
            self._assert_private_layout(self._blobs, self._partials, self._thumbnails, self._artifacts)

    def _private_leaf_directories(self) -> tuple[Path, Path, Path, Path]:
        return (self._blobs, self._partials, self._thumbnails, self._artifacts)

    def _capture_directory_artifacts(
        self,
        directory: Path,
        *,
        ignore: tuple[Path, ...] = (),
    ) -> tuple[_OwnedArtifact, ...]:
        artifacts = []
        try:
            candidates = tuple(directory.iterdir())
        except OSError as exc:
            raise AttachmentError("No se pudo enumerar el directorio privado") from exc
        for candidate in candidates:
            if candidate in ignore:
                continue
            artifact = _capture_regular_artifact(
                candidate,
                label="artefacto privado de adjunto",
                missing_ok=True,
            )
            if artifact is not None:
                artifacts.append(artifact)
        return tuple(artifacts)

    def write_thumbnail(
        self,
        attachment_id: str,
        payload: bytes,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_THUMBNAIL_BYTES,
    ) -> None:
        _validate_thumbnail_limit(max_bytes)
        with self._lock:
            self.metadata(attachment_id, conversation_id=conversation_id)
            self._assert_private_layout(self._thumbnails)
            if len(payload) > max_bytes:
                raise AttachmentContentTooLarge("Miniatura excede el limite de peso")
            target = self._thumbnail_path(attachment_id)
            if _path_is_link_or_reparse(target):
                raise AttachmentError("Miniatura privada invalida")
            self._atomic_write_existing_parent(target, payload, parent=self._thumbnails)

    def read_thumbnail(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_THUMBNAIL_BYTES,
    ) -> bytes:
        _validate_thumbnail_limit(max_bytes)
        with self._lock:
            self.metadata(attachment_id, conversation_id=conversation_id)
            self._assert_private_layout(self._thumbnails)
            target = self._thumbnail_path(attachment_id)
            if _path_is_link_or_reparse(target):
                raise AttachmentError("Miniatura privada invalida")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            try:
                before_open = os.lstat(target)
                if (
                    not stat.S_ISREG(before_open.st_mode)
                    or _metadata_is_link_or_reparse(before_open)
                    or int(getattr(before_open, "st_nlink", 1)) != 1
                ):
                    raise AttachmentError("Miniatura privada invalida")
                fd = os.open(target, flags)
            except FileNotFoundError as exc:
                raise AttachmentNotFoundError("Miniatura no encontrada") from exc
            except OSError as exc:
                raise AttachmentError("Miniatura privada invalida") from exc
            try:
                opened = os.fstat(fd)
                if (
                    _file_identity(before_open) != _file_identity(opened)
                    or not stat.S_ISREG(opened.st_mode)
                    or _metadata_is_link_or_reparse(opened)
                    or int(getattr(opened, "st_nlink", 1)) != 1
                ):
                    raise AttachmentError("Miniatura privada invalida")
                if opened.st_size > max_bytes:
                    raise AttachmentContentTooLarge("Miniatura almacenada excede el limite")
                with os.fdopen(fd, "rb", closefd=False) as handle:
                    payload = handle.read(max_bytes + 1)
                if len(payload) > max_bytes:
                    raise AttachmentContentTooLarge("Miniatura almacenada excede el limite")
                after_read = os.fstat(fd)
                if (
                    _content_identity(opened) != _content_identity(after_read)
                    or _metadata_is_link_or_reparse(after_read)
                    or int(getattr(after_read, "st_nlink", 1)) != 1
                ):
                    raise AttachmentError("Miniatura privada cambio durante la lectura")
                return payload
            finally:
                os.close(fd)

    def _read_refs(self) -> dict[str, AttachmentRef]:
        self._assert_private_layout()
        if _path_is_link_or_reparse(self._refs_file):
            raise AttachmentError("El indice privado de adjuntos no puede ser symlink")
        if not self._refs_file.exists():
            return {}
        try:
            payload = json.loads(self._refs_file.read_text(encoding="utf-8", errors="strict"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise AttachmentError("Indice de adjuntos invalido") from exc
        if not isinstance(payload, dict):
            raise AttachmentError("Indice de adjuntos invalido")
        if payload.get("schema") != ATTACHMENT_STORE_SCHEMA:
            raise AttachmentError("Schema de adjuntos invalido")
        schema_version = payload.get("schema_version")
        if type(schema_version) is not int or schema_version != ATTACHMENT_STORE_VERSION:
            raise AttachmentError("Version de adjuntos no soportada")
        if payload.get("conversation_id") != self.conversation_id:
            raise AttachmentOwnershipError("Indice pertenece a otra conversacion")
        raw_refs = payload.get("refs", [])
        if not isinstance(raw_refs, list):
            raise AttachmentError("Refs de adjuntos invalidas")
        refs: dict[str, AttachmentRef] = {}
        for item in raw_refs:
            try:
                ref = AttachmentRef.from_dict(item)
            except ValueError as exc:
                raise AttachmentError("Ref de adjunto corrupta") from exc
            if ref.conversation_id != self.conversation_id:
                raise AttachmentOwnershipError("Ref pertenece a otra conversacion")
            refs[ref.attachment_id] = ref
        return refs

    def _write_refs(self, refs: dict[str, AttachmentRef]) -> None:
        self._assert_private_layout()
        if _path_is_link_or_reparse(self._refs_file):
            raise AttachmentError("El indice privado de adjuntos no puede ser symlink")
        payload = {
            "schema": ATTACHMENT_STORE_SCHEMA,
            "schema_version": ATTACHMENT_STORE_VERSION,
            "conversation_id": self.conversation_id,
            "refs": [refs[key].to_dict() for key in sorted(refs)],
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self._atomic_write_existing_parent(self._refs_file, rendered.encode("utf-8"), parent=self._root)

    def _require_owner(self, conversation_id: str) -> None:
        normalized = _validate_conversation_id(conversation_id)
        if normalized != self.conversation_id:
            raise AttachmentOwnershipError("El adjunto pertenece a otra conversacion")

    def _blob_path(self, sha256: str) -> Path:
        if not _SHA256_RE.fullmatch(str(sha256)):
            raise ValueError("sha256 invalido")
        return self._blobs / str(sha256)

    def _thumbnail_path(self, attachment_id: str) -> Path:
        return self._thumbnails / f"{_validate_attachment_id(attachment_id)}.png"

    def _artifact_path(self, attachment_id: str) -> Path:
        stem = hashlib.sha256(_validate_attachment_id(attachment_id).encode("utf-8")).hexdigest()[:32]
        return self._artifacts / f"{stem}.json.enc"

    def _assert_private_layout(self, *directories: Path) -> None:
        self._assert_catalog_identity()
        _assert_directory_identity(
            self._conversation_root,
            expected_identity=self._conversation_root_identity,
            label="root de conversacion",
            expected_parent=self._catalog_root,
            expected_parent_identity=self._catalog_root_identity,
        )
        _assert_directory_identity(
            self._root,
            expected_identity=self._private_directory_identities[self._root],
            label="root privado de adjuntos",
            expected_parent=self._conversation_root,
            expected_parent_identity=self._conversation_root_identity,
        )
        for directory in directories:
            if directory == self._root:
                continue
            expected_identity = self._private_directory_identities.get(directory)
            if expected_identity is None:
                raise AttachmentError("Directorio fuera del layout privado capturado")
            _assert_directory_identity(
                directory,
                expected_identity=expected_identity,
                label="directorio privado de adjuntos",
                expected_parent=self._root,
                expected_parent_identity=self._private_directory_identities[self._root],
            )

    def _audit(self, event: str, ref: AttachmentRef, **extra: object) -> None:
        if self._audit_callback is None:
            return
        payload: dict[str, object] = {
            "attachment_id": ref.attachment_id,
            "conversation_id": ref.conversation_id,
            "mime_type": ref.mime_type,
            "size_bytes": ref.size_bytes,
            "display_name": redact_sensitive_text(ref.display_name),
            **extra,
        }
        try:
            self._audit_callback(event, payload)
        except Exception as exc:
            # Audit is best-effort: it must never make an authorized local read
            # unavailable or leave a staged blob without its caller-visible ref.
            # Se registra sin payload (ids/nombres) ni traza: solo evento y tipo.
            LOGGER.warning("Auditoria de adjunto no registrada (%s): %s", event, exc.__class__.__name__)
            return


def _unlink_exact_artifact(path: Path, *, expected_identity: DirectoryIdentity) -> bool:
    """Delete a captured private file through a verified owner directory."""

    if os.name == "nt":  # pragma: no cover - Windows handle deletion path
        return _unlink_exact_artifact_windows(path, expected_identity=expected_identity)
    if not _identity_bound_delete_available():
        raise AttachmentIdentityDeleteUnavailable("La plataforma no ofrece borrado relativo a un directorio verificado")
    try:
        parent_identity = _capture_directory_identity(
            path.parent,
            label="parent del artefacto privado",
        )
        directory_fd = _open_verified_directory_fd(
            path.parent,
            expected_identity=parent_identity,
        )
    except AttachmentError:
        return False
    try:
        try:
            metadata = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            raise
        if not _artifact_metadata_matches(metadata, expected_identity):
            return False
        if _file_identity(os.fstat(directory_fd)) != parent_identity:
            return False
        os.unlink(path.name, dir_fd=directory_fd)
        return True
    finally:
        os.close(directory_fd)


def _identity_bound_delete_available() -> bool:
    if os.name == "nt":  # pragma: no cover - Windows always has handle deletion
        return True
    return _POSIX_DESCRIPTOR_DELETE_AVAILABLE


def _require_identity_bound_delete() -> None:
    if not _identity_bound_delete_available():
        raise AttachmentIdentityDeleteUnavailable(
            "Mutaciones de adjuntos deshabilitadas: falta borrado seguro relativo a directorio"
        )
