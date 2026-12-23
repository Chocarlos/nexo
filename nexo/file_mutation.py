from __future__ import annotations

import difflib
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field, replace
from functools import wraps
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.cancellation import raise_if_cancelled
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.execution_capabilities import DENIAL_MESSAGE, effect_denial
from nexo.filesystem_scope import (
    FilesystemScopeResolver,
    MutationPathChangedError,
    ResolvedFilesystemPath,
    open_guarded_parent,
)
from nexo.multi_edit import (
    MAX_EDIT_FILE_BYTES,
    EditConflict,
    apply_search_replace,
    normalize_expected_sha256,
    verify_edit_digest,
)
from nexo.permission_policy import (
    AUTOMATIC_CRITICAL_MUTATION,
    PermissionAction,
    PermissionDecision,
    PermissionModePolicy,
    is_critical_mutation_path,
    is_hook_governance_path,
)
from nexo.project_context import ProjectContextManager
from nexo.storage import atomic_write_text
from nexo.workspace_locks import WorkspaceLockManager, normalize_target

LOGGER = logging.getLogger(__name__)

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_APPROVAL_SNAPSHOT_TTL_SECONDS = 600.0
_MAX_APPROVAL_SNAPSHOTS = 256


@dataclass(frozen=True)
class FileMutationResult:
    action: str
    status: str
    message: str
    preview: str = ""
    requires_approval: bool = False
    strict: bool = False
    artifacts: dict[str, object] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class _MutationRejected(Exception):
    def __init__(self, result: FileMutationResult) -> None:
        super().__init__(result.message)
        self.result = result


@dataclass(frozen=True)
class MutationOwner:
    """Quien muta: un job con fence (runtime) o nadie (MCP, HTTP, operador)."""

    job_id: str = ""
    lock_result: object | None = None
    lock_required: bool = False


def _serialized_mutation(method: Callable[..., FileMutationResult]) -> Callable[..., FileMutationResult]:
    @wraps(method)
    def guarded(service: FileMutationService, *args: Any, **kwargs: Any) -> FileMutationResult:
        denied = effect_denial(method.__name__, side_effects=True)
        if denied:
            return _blocked(method.__name__, denied, DENIAL_MESSAGE)
        guard = service.workspace_locks.mutation_guard() if service.workspace_locks is not None else nullcontext()
        with guard:
            return method(service, *args, **kwargs)

    return guarded


class FileMutationService:
    def __init__(
        self,
        scope_resolver: FilesystemScopeResolver,
        workspace_locks: WorkspaceLockManager | None = None,
    ) -> None:
        self.scope_resolver = scope_resolver
        # Ownership/lease/fence de workspace: un grant de usuario NO lo sustituye.
        self.workspace_locks = workspace_locks
        self._approval_lock = threading.RLock()
        self._approval_snapshots: dict[str, tuple[tuple[tuple[object, ...], ...], float]] = {}

    @_serialized_mutation
    def write_file(
        self,
        path: Path | str,
        content: str,
        *,
        approved: bool = False,
        encoding: str = "utf-8",
        owner: MutationOwner | None = None,
    ) -> FileMutationResult:
        resolved = self.scope_resolver.resolve(path)
        existing = resolved.canonical_path
        fenced = self._workspace_guard("write_file", (existing,), owner)
        if fenced is not None:
            return fenced
        overwrite = existing.exists()
        previous = ""
        if overwrite and existing.is_file():
            previous = existing.read_text(encoding=encoding, errors="replace")
        preview = _text_diff(previous, content, existing)
        action = _path_mutation(
            PermissionAction.mutate("write_file", external=resolved.is_external, overwrite=overwrite), resolved
        )
        decision = self._policy().decide(action)
        pending = self._approval_gate(
            "write_file",
            decision,
            preview,
            (resolved,),
            approval_key=_approval_key("write_file", resolved.requested_path, content),
            approved=approved,
        )
        if pending is not None:
            return pending
        self.scope_resolver.revalidate(resolved)
        recheck = self._final_check(
            "write_file",
            action,
            decision,
            preview,
            (resolved,),
            _approval_key("write_file", resolved.requested_path, content),
            (existing,),
            owner,
        )
        if recheck is not None:
            return recheck
        blocked = self._write_atomically(
            "write_file", resolved, content, encoding, allow_approved_link=decision.requires_approval
        )
        if blocked is not None:
            return blocked
        return FileMutationResult(
            action="write_file",
            status="ok",
            message=f"Archivo {'sobrescrito' if overwrite else 'creado'}: {existing}",
            preview=preview,
            artifacts={"path": str(existing), "overwrote": overwrite, "bytes": len(content.encode(encoding))},
        )

    @_serialized_mutation
    def apply_file_diff(
        self,
        path: Path | str,
        unified_diff: str,
        *,
        approved: bool = False,
        encoding: str = "utf-8",
        owner: MutationOwner | None = None,
    ) -> FileMutationResult:
        resolved = self.scope_resolver.resolve(path)
        target = resolved.canonical_path
        fenced = self._workspace_guard("apply_file_diff", (target,), owner)
        if fenced is not None:
            return fenced
        if not target.is_file():
            raise FileNotFoundError(f"No existe el archivo para aplicar diff: {target}")
        original = target.read_text(encoding=encoding, errors="strict")
        updated = apply_unified_diff(original, unified_diff)
        action = _path_mutation(
            PermissionAction.mutate("apply_file_diff", external=resolved.is_external, overwrite=False), resolved
        )
        decision = self._policy().decide(action)
        pending = self._approval_gate(
            "apply_file_diff",
            decision,
            unified_diff,
            (resolved,),
            approval_key=_approval_key("apply_file_diff", resolved.requested_path, unified_diff),
            approved=approved,
        )
        if pending is not None:
            return pending
        self.scope_resolver.revalidate(resolved)
        recheck = self._final_check(
            "apply_file_diff",
            action,
            decision,
            unified_diff,
            (resolved,),
            _approval_key("apply_file_diff", resolved.requested_path, unified_diff),
            (target,),
            owner,
        )
        if recheck is not None:
            return recheck
        blocked = self._write_atomically(
            "apply_file_diff", resolved, updated, encoding, allow_approved_link=decision.requires_approval
        )
        if blocked is not None:
            return blocked
        return FileMutationResult(
            action="apply_file_diff",
            status="ok",
            message=f"Diff aplicado: {target}",
            preview=unified_diff,
            artifacts={"path": str(target), "bytes": len(updated.encode(encoding))},
        )

    @_serialized_mutation
    def multi_edit_file(
        self,
        path: Path | str,
        edits: list[object],
        expected_sha256: str,
        *,
        approved: bool = False,
        owner: MutationOwner | None = None,
    ) -> FileMutationResult:
        name = "multi_edit_file"
        raise_if_cancelled()
        resolved = self.scope_resolver.resolve(path)
        target = resolved.canonical_path
        fenced = self._workspace_guard(name, (target,), owner)
        if fenced is not None:
            return fenced
        action = _path_mutation(PermissionAction.mutate(name, external=resolved.is_external), resolved)
        decision = self._policy().decide(action)
        root = Path(target.anchor)
        try:
            expected = normalize_expected_sha256(expected_sha256)
            self.scope_resolver.assert_no_reparse_swap(resolved, allow_approved_link=decision.requires_approval)
            with open_guarded_parent(root, target.relative_to(root).as_posix()) as guard:
                original = guard.read_bytes(max_bytes=MAX_EDIT_FILE_BYTES)
                verify_edit_digest(original, expected)
                previous, updated = apply_search_replace(original, edits)
                preview = _text_diff(previous, updated, target)
                approval_key = _approval_key(name, resolved.requested_path, expected, updated)
                pending = self._approval_gate(
                    name, decision, preview, (resolved,), approval_key=approval_key, approved=approved
                )
                if pending is not None:
                    return pending

                def verify_before_replace() -> None:
                    self.scope_resolver.revalidate(resolved)
                    blocked = self._final_check(
                        name, action, decision, preview, (resolved,), approval_key, (target,), owner
                    )
                    if blocked is not None:
                        raise _MutationRejected(blocked)
                    metadata = guard.directory.lstat()
                    if (metadata.st_dev, metadata.st_ino, metadata.st_mode) != guard.directory_identity:
                        raise MutationPathChangedError("La identidad del directorio padre cambio.")
                    verify_edit_digest(guard.read_bytes(max_bytes=MAX_EDIT_FILE_BYTES), expected)
                    raise_if_cancelled()

                if updated != previous:
                    guard.atomic_write_text(
                        updated, newline="", before_replace=verify_before_replace, preserve_mode=True
                    )
                else:
                    verify_before_replace()
        except _MutationRejected as exc:
            return exc.result
        except EditConflict as exc:
            return _blocked(name, "file_edit_conflict", str(exc))
        except MutationPathChangedError:
            return _blocked(name, "mutation_path_changed", "La ruta cambio o contiene un punto de reanalisis.")
        except ValueError as exc:
            return _blocked(name, "invalid_file_edit", str(exc))
        return FileMutationResult(
            action=name,
            status="ok",
            message=f"Edicion multiple {'aplicada' if updated != previous else 'sin cambios'}: {target}",
            preview=preview,
            artifacts={
                "path": str(target),
                "edits": len(edits),
                "previous_sha256": expected,
                "sha256": hashlib.sha256(updated.encode("utf-8")).hexdigest(),
            },
        )

    @_serialized_mutation
    def move_path(
        self,
        source: Path | str,
        destination: Path | str,
        *,
        approved: bool = False,
        owner: MutationOwner | None = None,
    ) -> FileMutationResult:
        source_resolved = self.scope_resolver.resolve(source)
        destination_resolved = self.scope_resolver.resolve(destination)
        source_path = source_resolved.canonical_path
        destination_path = destination_resolved.canonical_path
        fenced = self._workspace_guard("move_path", (source_path, destination_path), owner)
        if fenced is not None:
            return fenced
        if not source_path.exists():
            raise FileNotFoundError(f"No existe la ruta de origen: {source_path}")
        overwrite = destination_path.exists()
        external = source_resolved.is_external or destination_resolved.is_external
        preview = f"Mover: {source_path}\nDestino: {destination_path}\nSobrescribe: {overwrite}"
        action = _path_mutation(
            PermissionAction.move("move_path", external=external, overwrite=overwrite),
            source_resolved,
            destination_resolved,
        )
        decision = self._policy().decide(action)
        pending = self._approval_gate(
            "move_path",
            decision,
            preview,
            (source_resolved, destination_resolved),
            approval_key=_approval_key(
                "move_path",
                source_resolved.requested_path,
                destination_resolved.requested_path,
            ),
            approved=approved,
        )
        if pending is not None:
            return pending
        self.scope_resolver.revalidate(source_resolved)
        self.scope_resolver.revalidate(destination_resolved)
        recheck = self._final_check(
            "move_path",
            action,
            decision,
            preview,
            (source_resolved, destination_resolved),
            _approval_key("move_path", source_resolved.requested_path, destination_resolved.requested_path),
            (source_path, destination_path),
            owner,
        )
        if recheck is not None:
            return recheck
        try:
            with self.scope_resolver.hold_write_parent(
                destination_resolved, allow_approved_link=decision.requires_approval
            ):
                self.scope_resolver.assert_no_reparse_swap(
                    source_resolved, allow_approved_link=decision.requires_approval
                )
                if is_link_or_reparse_point(destination_path):
                    raise MutationPathChangedError("La ruta de destino contiene un enlace o punto de reanalisis.")
                if overwrite:
                    _remove_path(destination_path)
                shutil.move(str(source_path), str(destination_path))
        except MutationPathChangedError:
            return _blocked("move_path", "mutation_path_changed", "La ruta cambio o contiene un punto de reanalisis.")
        return FileMutationResult(
            action="move_path",
            status="ok",
            message=f"Ruta movida: {source_path} -> {destination_path}",
            preview=preview,
            artifacts={"source": str(source_path), "destination": str(destination_path), "overwrote": overwrite},
        )

    @_serialized_mutation
    def rename_path(
        self,
        path: Path | str,
        new_name: str,
        *,
        approved: bool = False,
        owner: MutationOwner | None = None,
    ) -> FileMutationResult:
        if not new_name.strip() or Path(new_name).name != new_name or new_name in {".", ".."}:
            raise ValueError("new_name debe ser un nombre simple, no una ruta")
        resolved = self.scope_resolver.resolve(path)
        destination = resolved.lexical_path.with_name(new_name)
        result = self.move_path(path, destination, approved=approved, owner=owner)
        return FileMutationResult(
            action="rename_path",
            status=result.status,
            message=result.message.replace("Ruta movida", "Ruta renombrada"),
            preview=result.preview,
            requires_approval=result.requires_approval,
            strict=result.strict,
            artifacts=result.artifacts,
        )

    @_serialized_mutation
    def delete_path(
        self,
        path: Path | str,
        *,
        approved: bool = False,
        owner: MutationOwner | None = None,
    ) -> FileMutationResult:
        resolved = self.scope_resolver.resolve(path)
        target = resolved.canonical_path
        fenced = self._workspace_guard("delete_path", (target,), owner)
        if fenced is not None:
            return fenced
        if not target.exists():
            raise FileNotFoundError(f"No existe la ruta: {target}")
        kind = "directorio" if target.is_dir() else "archivo"
        preview = f"Eliminar {kind}: {target}\nEsta operacion es irreversible."
        action = _path_mutation(PermissionAction.delete("delete_path", external=resolved.is_external), resolved)
        decision = self._policy().decide(action)
        pending = self._approval_gate(
            "delete_path",
            decision,
            preview,
            (resolved,),
            approval_key=_approval_key("delete_path", resolved.requested_path),
            approved=approved,
        )
        if pending is not None:
            return pending
        self.scope_resolver.revalidate(resolved)
        recheck = self._final_check(
            "delete_path",
            action,
            decision,
            preview,
            (resolved,),
            _approval_key("delete_path", resolved.requested_path),
            (target,),
            owner,
        )
        if recheck is not None:
            return recheck
        if is_link_or_reparse_point(target):
            return _blocked("delete_path", "mutation_path_changed", "La ruta cambio o contiene un punto de reanalisis.")
        _remove_path(target)
        return FileMutationResult(
            action="delete_path",
            status="ok",
            message=f"Ruta eliminada: {target}",
            preview=preview,
            artifacts={"path": str(target), "kind": kind},
        )

    def _workspace_guard(
        self,
        action: str,
        targets: tuple[Path, ...],
        owner: MutationOwner | None,
    ) -> FileMutationResult | None:
        """Aplica ownership/lease/fence de workspace; falla cerrado ante cualquier duda.

        Reutiliza el mecanismo del runtime (`conflicting_write_locks` para escrituras
        sin job y `validate_write_access` con el fence del job). Un `approved=True` o
        un grant de usuario nunca llegan aqui: el ownership es independiente.
        """

        locks = self.workspace_locks
        if locks is None:
            return None
        owner = owner or MutationOwner()
        try:
            relative = self._lock_targets(targets)
            if not relative:
                return None
            conflicts = locks.conflicting_write_locks(relative, exclude_job_id=owner.job_id)
            if conflicts:
                owners = ", ".join(sorted({lock.owner_job_id for lock in conflicts if lock.owner_job_id}))
                return _blocked(
                    action,
                    "workspace_locked",
                    f"Escritura bloqueada: otro job mantiene un write-lock sobre {list(relative)} "
                    f"(owner(s): {owners or 'desconocido'}).",
                )
            if owner.job_id and (owner.lock_required or owner.lock_result is not None):
                if not locks.validate_write_access(owner.job_id, targets=relative, lock_result=owner.lock_result):
                    return _blocked(
                        action,
                        "workspace_lock_fence_required",
                        "Escritura bloqueada: el job no conserva un fence de workspace valido para esas rutas.",
                    )
        except Exception:  # noqa: BLE001 - fail closed antes de tocar disco
            LOGGER.warning("verificacion de locks de workspace fallo; se bloquea la mutacion.", exc_info=True)
            return _blocked(
                action,
                "lock_check_failed",
                "Escritura bloqueada: no se pudo verificar el estado de locks del workspace.",
            )
        return None

    def _lock_targets(self, targets: tuple[Path, ...]) -> tuple[str, ...]:
        root = self.scope_resolver.project_context.profile.root_path.resolve()
        relative: list[str] = []
        for target in targets:
            try:
                rel = Path(target).resolve(strict=False).relative_to(root)
            except ValueError:
                continue  # fuera del workspace: ningun job puede tener lock sobre ello
            relative.append(normalize_target(rel.as_posix()))
        return tuple(dict.fromkeys(relative))

    def _final_check(
        self,
        action: str,
        fresh_action: PermissionAction,
        decision: PermissionDecision,
        preview: str,
        resolved_paths: tuple[ResolvedFilesystemPath, ...],
        approval_key: str,
        targets: tuple[Path, ...],
        owner: MutationOwner | None,
    ) -> FileMutationResult | None:
        """Ultima verificacion justo antes de mutar, sin cachear permiso ni ownership."""

        fenced = self._workspace_guard(action, targets, owner)
        if fenced is not None:
            return fenced
        fresh = self._policy().decide(fresh_action)
        if fresh.requires_approval and (not decision.requires_approval or (fresh.strict and not decision.strict)):
            return self._approval_gate(
                action,
                fresh,
                preview,
                resolved_paths,
                approval_key=approval_key,
                approved=False,
            )
        record_automatic_critical_mutation(
            self.scope_resolver.project_context,
            action,
            tuple(item.requested_path for item in resolved_paths),
            fresh.reason,
        )
        try:
            for resolved in resolved_paths:
                self.scope_resolver.assert_no_reparse_swap(resolved, allow_approved_link=decision.requires_approval)
        except (OSError, RuntimeError):
            return _blocked(action, "mutation_path_changed", "La ruta cambio o contiene un punto de reanalisis.")
        return None

    def _write_atomically(
        self, action: str, resolved: ResolvedFilesystemPath, content: str, encoding: str, *, allow_approved_link: bool
    ) -> FileMutationResult | None:
        try:
            with self.scope_resolver.hold_write_parent(
                resolved, allow_approved_link=allow_approved_link
            ) as directory_fd:
                if is_link_or_reparse_point(resolved.canonical_path):
                    raise MutationPathChangedError("La ruta de escritura contiene un enlace o punto de reanalisis.")
                if directory_fd is None:
                    atomic_write_text(resolved.canonical_path, content, encoding=encoding, retries=3)
                else:
                    _atomic_write_relative(directory_fd, resolved.canonical_path.name, content, encoding)
        except MutationPathChangedError:
            return _blocked(action, "mutation_path_changed", "La ruta cambio o contiene un punto de reanalisis.")
        return None

    def _policy(self) -> PermissionModePolicy:
        scope = self.scope_resolver.conversation_scope
        return PermissionModePolicy(scope.permission_mode if scope is not None else "ask")

    def _approval_gate(
        self,
        action: str,
        decision: PermissionDecision,
        preview: str,
        resolved_paths: tuple[ResolvedFilesystemPath, ...],
        *,
        approval_key: str,
        approved: bool,
    ) -> FileMutationResult | None:
        if not decision.requires_approval:
            return None
        scope = self.scope_resolver.conversation_scope
        policy_marker = (
            (str(getattr(getattr(scope, "permission_mode", None), "value", "")), getattr(scope, "policy_generation", 0))
            if scope is not None
            else ("none", 0)
        )
        current_snapshot = (*(_resolution_snapshot(item) for item in resolved_paths), policy_marker)
        changed = False
        missing = False
        now = time.monotonic()
        with self._approval_lock:
            self._prune_approval_snapshots(now)
            pending = self._approval_snapshots.get(approval_key)
            if approved:
                if pending is None:
                    missing = True
                    self._approval_snapshots[approval_key] = (current_snapshot, now)
                elif pending[0] != current_snapshot:
                    changed = True
                    self._approval_snapshots[approval_key] = (current_snapshot, now)
                else:
                    self._approval_snapshots.pop(approval_key, None)
                    return None
            elif pending is None:
                self._approval_snapshots[approval_key] = (current_snapshot, now)
        resolved = resolved_paths[-1]
        if changed:
            message = "El destino real cambio desde la previsualizacion; revisa y aprueba nuevamente."
        elif missing:
            message = "La previsualizacion de aprobacion ya no esta disponible; revisa y aprueba nuevamente."
        else:
            message = "La politica de permisos exige aprobacion antes de ejecutar esta accion."
        return FileMutationResult(
            action=action,
            status="needs_approval",
            message=message,
            preview=preview,
            requires_approval=True,
            strict=decision.strict,
            artifacts={
                "path": str(resolved.canonical_path),
                "scope": resolved.location.value,
                "reason": decision.reason,
                "approval_snapshot": _snapshot_digest(current_snapshot),
                "approval_invalidated": changed or missing,
            },
        )

    def _prune_approval_snapshots(self, now: float) -> None:
        fresh = {
            key: value
            for key, value in self._approval_snapshots.items()
            if now - value[1] <= _APPROVAL_SNAPSHOT_TTL_SECONDS
        }
        if len(fresh) > _MAX_APPROVAL_SNAPSHOTS:
            fresh = dict(sorted(fresh.items(), key=lambda item: item[1][1])[-_MAX_APPROVAL_SNAPSHOTS:])
        self._approval_snapshots = fresh


def _blocked(action: str, reason: str, message: str) -> FileMutationResult:
    return FileMutationResult(
        action=action,
        status="blocked",
        message=message,
        artifacts={"reason": reason, "blocked_reason": reason},
    )


def apply_unified_diff(original: str, patch: str) -> str:
    source = original.splitlines(keepends=True)
    patch_lines = patch.splitlines(keepends=True)
    output: list[str] = []
    source_index = 0
    index = 0
    while index < len(patch_lines):
        header = _HUNK_RE.match(patch_lines[index].rstrip("\r\n"))
        if header is None:
            index += 1
            continue
        old_start = int(header.group(1)) - 1
        if old_start < source_index or old_start > len(source):
            raise ValueError("Hunk fuera de rango o superpuesto")
        output.extend(source[source_index:old_start])
        source_index = old_start
        index += 1
        while index < len(patch_lines) and not patch_lines[index].startswith("@@"):
            line = patch_lines[index]
            if line.startswith("\\ No newline at end of file"):
                index += 1
                continue
            if not line or line[0] not in {" ", "+", "-"}:
                break
            marker, payload = line[0], line[1:]
            if marker == " ":
                if source_index >= len(source) or source[source_index] != payload:
                    raise ValueError("El contexto del diff no coincide con el archivo actual")
                output.append(payload)
                source_index += 1
            elif marker == "-":
                if source_index >= len(source) or source[source_index] != payload:
                    raise ValueError("La linea eliminada por el diff no coincide con el archivo actual")
                source_index += 1
            else:
                output.append(payload)
            index += 1
    if not output and source_index == 0:
        raise ValueError("El diff no contiene hunks unificados validos")
    output.extend(source[source_index:])
    return "".join(output)


def _text_diff(previous: str, updated: str, path: Path) -> str:
    return "".join(
        difflib.unified_diff(
            previous.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=str(path),
            tofile=str(path),
        )
    )


def _atomic_write_relative(directory_fd: int, name: str, content: str, encoding: str) -> None:
    temporary = f".{uuid4().hex}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=directory_fd)
    try:
        with os.fdopen(descriptor, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        try:
            os.fsync(directory_fd)
        except OSError as exc:
            if exc.errno not in {errno.EBADF, errno.EINVAL, errno.ENOTSUP}:
                raise
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory_fd)


def _path_mutation(action: PermissionAction, *paths: ResolvedFilesystemPath) -> PermissionAction:
    critical = any(
        is_critical_mutation_path(path.as_posix())
        for resolved in paths
        for path in (resolved.lexical_path, resolved.canonical_path)
    )
    human_only = any(
        is_hook_governance_path(path.as_posix())
        for resolved in paths
        for path in (resolved.lexical_path, resolved.canonical_path)
    )
    return replace(action, sensitive=critical, human_only=human_only)


def record_automatic_critical_mutation(
    context: ProjectContextManager, action: str, paths: tuple[str, ...], reason: str
) -> None:
    if reason == AUTOMATIC_CRITICAL_MUTATION:
        entry = {"action": action, "paths": paths, "mode": "automatic", "reason": reason}
        ActivityLogger(context.profile.log_file).info(json.dumps(entry, ensure_ascii=False))


def _approval_key(action: str, *parts: str) -> str:
    payload = "\0".join((action, *(str(part) for part in parts)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolution_snapshot(resolved: ResolvedFilesystemPath) -> tuple[object, ...]:
    return (
        str(resolved.lexical_path),
        str(resolved.canonical_path),
        _path_identity(resolved.canonical_path),
        resolved.location.value,
        str(resolved.authorization_root) if resolved.authorization_root is not None else "",
        resolved.link_kind,
        str(resolved.link_path) if resolved.link_path is not None else "",
        resolved.link_identity,
    )


def _path_identity(path: Path) -> tuple[object, ...]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return (False, "missing")
    except OSError as exc:
        return (False, type(exc).__name__)
    kind = "directory" if path.is_dir() else ("file" if path.is_file() else "other")
    return (
        True,
        kind,
        int(stat.st_dev),
        int(stat.st_ino),
        int(stat.st_size),
        int(stat.st_mtime_ns),
    )


def _snapshot_digest(snapshot: tuple[tuple[object, ...], ...]) -> str:
    return hashlib.sha256(repr(snapshot).encode("utf-8")).hexdigest()


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
