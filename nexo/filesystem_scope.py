from __future__ import annotations

import errno
import io
import logging
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from uuid import uuid4

from nexo.conversation_paths import is_link_or_reparse_point, is_stat_link_or_reparse_point
from nexo.conversation_scope import ConversationScope, ConversationScopeStore, PermissionMode
from nexo.project_context import ProjectContextManager

LOGGER = logging.getLogger(__name__)


class FilesystemLocation(str, Enum):
    PROJECT = "project"
    PRIMARY = "primary"
    ADDITIONAL = "additional"
    SCRATCH = "scratch"
    EXTERNAL = "external"


class MutationPathChangedError(RuntimeError):
    """The effect could no longer be bound to its authorized path."""


@dataclass(frozen=True)
class ResolvedFilesystemPath:
    requested_path: str
    lexical_path: Path
    canonical_path: Path
    location: FilesystemLocation
    authorization_root: Path | None
    link_kind: str = "none"
    traversed_link: bool = False
    link_path: Path | None = None
    link_identity: tuple[int, int] | None = None

    @property
    def is_external(self) -> bool:
        return self.location is FilesystemLocation.EXTERNAL

    def to_dict(self) -> dict[str, object]:
        return {
            "requested_path": self.requested_path,
            "canonical_path": str(self.canonical_path),
            "location": self.location.value,
            "authorization_root": str(self.authorization_root) if self.authorization_root else None,
            "link_kind": self.link_kind,
            "traversed_link": self.traversed_link,
            "link_path": str(self.link_path) if self.link_path is not None else None,
        }


class FilesystemScopeResolver:
    """Canonical path classifier shared by file tools and permission policy."""

    def __init__(
        self,
        project_context: ProjectContextManager,
        conversation_scope: ConversationScope | None = None,
        scope_store: ConversationScopeStore | None = None,
        *,
        parent: FilesystemScopeResolver | None = None,
        projection: Callable[[ConversationScope], ConversationScope] | None = None,
    ) -> None:
        self.project_context = project_context
        self._conversation_scope = conversation_scope
        self._scope_store = scope_store
        # Resolver derivado (p. ej. clon aislado por job): el permiso vigente sale
        # SIEMPRE del padre y la proyeccion solo reubica directorios. Asi una
        # revocacion hecha desde otra superficie alcanza tambien al clon.
        self._parent = parent
        self._projection = projection
        self._scope_key: tuple[object, ...] | None = None
        # Aviso al usuario del degradado a ask: una vez por transicion, no por resolve().
        self._degraded_notifier: Callable[[str, str, str], None] | None = None
        self._degraded_notified = False
        self._degraded = False

    @property
    def is_degraded(self) -> bool:
        if self._parent is not None:
            return self._parent.is_degraded
        return self._degraded

    def attach_degradation_notifier(self, notifier: Callable[[str, str, str], None] | None) -> None:
        """Registra quien avisa al usuario cuando el scope persistido se degrada a ask."""

        if self._degraded_notifier is None:
            self._degraded_notifier = notifier

    def attach_scope_store(self, scope_store: ConversationScopeStore | None) -> None:
        """Hace que cada lectura del scope se revalide contra el estado persistido."""

        if self._scope_store is None:
            self._scope_store = scope_store
            self._scope_key = None

    @property
    def conversation_data_root(self) -> Path | None:
        if self._parent is not None:
            return self._parent.conversation_data_root
        return self._scope_store.data_root if self._scope_store is not None else None

    @property
    def conversation_scope(self) -> ConversationScope | None:
        """Scope vigente: con store asociado se revalida contra el disco en cada acceso.

        Otra superficie (HTTP, CLI, otro MCP) puede haber revocado `automatic` o
        retirado un directorio; una copia en memoria no es autoridad. Si el estado
        persistido no se puede leer (o ha desaparecido) se falla cerrado (modo ask,
        sin directorios adicionales) en vez de conservar la autoridad antigua.

        Para no hacer I/O pesado en bucles calientes, la relectura completa solo
        ocurre si cambia la identidad de `scope.json` (lstat: inode, mtime_ns,
        tamano); el guardado atomico siempre la cambia.
        """

        if self._parent is not None:
            base = self._parent.conversation_scope
            if base is None or self._projection is None:
                return base
            return self._projection(base)
        snapshot = self._conversation_scope
        store = self._scope_store
        if snapshot is None or store is None:
            return snapshot
        try:
            stat = os.lstat(store.scope_file(snapshot.conversation_id))
            key = (snapshot.conversation_id, stat.st_ino, stat.st_dev, stat.st_mtime_ns, stat.st_size)
            if key == self._scope_key:
                return snapshot
            fresh = store.load(snapshot.conversation_id)
        except Exception as exc:
            LOGGER.warning("scope persistido ilegible o ausente; se degrada a ask", exc_info=True)
            self._scope_key = None
            self._degraded = True
            degraded = replace(snapshot, additional_working_directories=())
            if degraded.permission_mode is not PermissionMode.ASK:
                degraded = degraded.with_permission_mode(PermissionMode.ASK)
            if degraded != snapshot:
                self._notify_degraded(snapshot, "missing" if isinstance(exc, FileNotFoundError) else "unreadable")
            return degraded
        self._degraded = False
        self._degraded_notified = False
        self._conversation_scope = fresh
        self._scope_key = key
        return fresh

    @conversation_scope.setter
    def conversation_scope(self, value: ConversationScope | None) -> None:
        self._conversation_scope = value
        self._scope_key = None
        self._degraded = False

    def _notify_degraded(self, snapshot: ConversationScope, cause: str) -> None:
        if self._degraded_notified or self._degraded_notifier is None:
            return
        self._degraded_notified = True
        try:
            self._degraded_notifier(snapshot.conversation_id, cause, snapshot.permission_mode.value)
        except Exception:
            LOGGER.exception("no se pudo avisar del degradado de permisos a ask")

    @property
    def default_working_directory(self) -> Path:
        scope = self.conversation_scope
        if scope is not None and scope.primary_working_directory is not None:
            return scope.primary_working_directory
        return self.project_context.profile.root_path

    def resolve(self, raw_path: Path | str, *, cwd: Path | None = None) -> ResolvedFilesystemPath:
        requested = str(raw_path).strip().strip('"')
        if not requested:
            requested = "."
        candidate = Path(requested).expanduser()
        if not candidate.is_absolute():
            candidate = (cwd or self.default_working_directory) / candidate
        lexical = Path(os.path.abspath(candidate))
        canonical = lexical.resolve(strict=False)
        scope = self.conversation_scope
        location, authorization_root = self._classify(canonical, scope)
        link_kind, traversed_link, link_path = _classify_link_traversal(
            lexical,
            authorization_root=authorization_root,
            known_roots=self._known_roots(scope),
        )
        if link_kind in {"shortcut", "mount"} and (
            authorization_root is None
            or link_path is None
            or link_path.resolve(strict=False) != authorization_root.resolve(strict=False)
        ):
            # Los shortcuts no tienen semantica de enlace en pathlib y los mounts
            # conservan una ruta lexical dentro del padre. Sin una raiz elegida que
            # coincida exactamente, se tratan conservadoramente como externos.
            location, authorization_root = FilesystemLocation.EXTERNAL, None
        return ResolvedFilesystemPath(
            requested_path=requested,
            lexical_path=lexical,
            canonical_path=canonical,
            location=location,
            authorization_root=authorization_root,
            link_kind=link_kind,
            traversed_link=traversed_link,
            link_path=link_path,
            link_identity=_link_identity(link_path),
        )

    def revalidate(self, resolved: ResolvedFilesystemPath) -> ResolvedFilesystemPath:
        refreshed = self.resolve(resolved.lexical_path)
        if (
            refreshed.canonical_path != resolved.canonical_path
            or refreshed.link_kind != resolved.link_kind
            or refreshed.link_path != resolved.link_path
            or refreshed.link_identity != resolved.link_identity
            or refreshed.location != resolved.location
            or refreshed.authorization_root != resolved.authorization_root
        ):
            raise RuntimeError(
                "El destino real de la ruta cambio entre la revision y la ejecucion; vuelve a aprobar la accion."
            )
        return refreshed

    def assert_no_reparse_swap(self, resolved: ResolvedFilesystemPath, *, allow_approved_link: bool = False) -> None:
        """Verify the lexical route at the mutation boundary without following links."""
        target = resolved.lexical_path
        root = resolved.authorization_root
        if root is None or not _is_same_or_within(target, root):
            root = Path(target.anchor)
        candidate = root
        for part in ("", *target.relative_to(root).parts):
            candidate = candidate / part
            try:
                metadata = candidate.lstat()
            except FileNotFoundError:
                continue
            if is_stat_link_or_reparse_point(metadata):
                if (
                    allow_approved_link
                    and candidate == resolved.link_path
                    and resolved.link_kind in {"symlink", "junction"}
                    and resolved.link_identity is not None
                    and _link_identity(candidate) == resolved.link_identity
                ):
                    continue
                raise MutationPathChangedError("La ruta de escritura contiene un enlace o punto de reanalisis.")
        if resolved.canonical_path != resolved.lexical_path and is_link_or_reparse_point(resolved.canonical_path):
            raise MutationPathChangedError("La ruta de escritura contiene un enlace o punto de reanalisis.")
        if target.resolve(strict=False) != resolved.canonical_path:
            raise MutationPathChangedError("El destino real de la ruta cambio antes de la escritura.")

    @contextmanager
    def hold_write_parent(
        self, resolved: ResolvedFilesystemPath, *, allow_approved_link: bool = False
    ) -> Iterator[int | None]:
        """Pin the directory chain for atomic writes, creating missing parents under the guard."""
        target = resolved.canonical_path.parent
        anchor = Path(target.anchor)
        try:
            self.assert_no_reparse_swap(resolved, allow_approved_link=allow_approved_link)
        except OSError as exc:
            raise MutationPathChangedError("No se pudo comprobar la ruta de escritura.") from exc
        with ExitStack() as stack:
            try:
                descriptor = self._open_write_parent(anchor, target, stack)
                self.assert_no_reparse_swap(resolved, allow_approved_link=allow_approved_link)
            except (OSError, RuntimeError) as exc:
                raise MutationPathChangedError("No se pudo fijar el directorio de escritura.") from exc
            # Windows directory handles prevent replacement of ancestors. POSIX writes
            # are relative to the opened descriptor, so a replacement cannot redirect them.
            yield descriptor if os.name == "posix" else None

    @contextmanager
    def hold_guarded_parent(self, relative_path: str, *, create_parents: bool = False) -> Iterator[GuardedParent]:
        """Pin `project_root` and every parent segment up to `leaf_name` with verified handles/fds."""
        root = self.project_context.profile.root_path.resolve()
        with open_guarded_parent(root, relative_path, create_parents=create_parents) as guard:
            yield guard

    @staticmethod
    def _open_write_parent(anchor: Path, target: Path, stack: ExitStack) -> int:
        if os.name == "nt":
            from nexo.conversation_attachments import _open_verified_directory_fd

            def pin(directory: Path) -> int:
                metadata = directory.lstat()
                handle = _open_verified_directory_fd(
                    directory, expected_identity=(metadata.st_dev, metadata.st_ino, metadata.st_mode)
                )
                stack.callback(os.close, handle)
                return handle

            current = anchor
            descriptor = pin(anchor)
            for part in target.relative_to(anchor).parts:
                current = current / part
                current.mkdir(exist_ok=True)
                descriptor = pin(current)
            return descriptor
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptor = os.open(anchor, flags)
        stack.callback(os.close, descriptor)
        for part in target.relative_to(anchor).parts:
            try:
                next_descriptor = os.open(part, flags, dir_fd=descriptor)
            except FileNotFoundError:
                try:
                    os.mkdir(part, dir_fd=descriptor)
                except FileExistsError:
                    pass
                next_descriptor = os.open(part, flags, dir_fd=descriptor)
            stack.callback(os.close, next_descriptor)
            descriptor = next_descriptor
        return descriptor

    def _known_roots(self, scope: ConversationScope | None) -> tuple[Path, ...]:
        if scope is not None:
            roots: list[Path] = []
            if scope.primary_working_directory is not None:
                roots.append(scope.primary_working_directory.resolve())
            roots.extend(path.resolve() for path in scope.additional_working_directories)
            roots.append(scope.scratch_directory.resolve())
            return tuple(roots)
        return (self.project_context.profile.root_path.resolve(),)

    def _classify(self, canonical: Path, scope: ConversationScope | None) -> tuple[FilesystemLocation, Path | None]:
        candidates: list[tuple[FilesystemLocation, Path]] = []
        if scope is not None:
            if scope.primary_working_directory is not None:
                primary_location = FilesystemLocation.PROJECT if scope.has_project else FilesystemLocation.PRIMARY
                candidates.append((primary_location, scope.primary_working_directory.resolve()))
            candidates.extend(
                (FilesystemLocation.ADDITIONAL, path.resolve()) for path in scope.additional_working_directories
            )
            candidates.append((FilesystemLocation.SCRATCH, scope.scratch_directory.resolve()))
        else:
            candidates.append((FilesystemLocation.PROJECT, self.project_context.profile.root_path.resolve()))
        matches = [(location, root) for location, root in candidates if _is_same_or_within(canonical, root)]
        if not matches:
            return FilesystemLocation.EXTERNAL, None
        return max(matches, key=lambda item: len(item[1].parts))


def _classify_link_traversal(
    path: Path,
    *,
    authorization_root: Path | None = None,
    known_roots: tuple[Path, ...] = (),
) -> tuple[str, bool, Path | None]:
    if path.suffix.casefold() == ".lnk":
        return "shortcut", True, path
    root = authorization_root.resolve(strict=False) if authorization_root is not None else None
    if root is not None and _is_same_or_within(path, root):
        current = root
        remaining_parts = path.relative_to(root).parts
        candidates = (
            current,
            *(current.joinpath(*remaining_parts[:index]) for index in range(1, len(remaining_parts) + 1)),
        )
    else:
        current = Path(path.anchor) if path.anchor else Path()
        parts = path.parts[1:] if path.anchor else path.parts
        candidates = tuple(current.joinpath(*parts[:index]) for index in range(1, len(parts) + 1))
    for current in candidates:
        try:
            if current.is_symlink():
                return "symlink", True, current
            is_junction = getattr(current, "is_junction", None)
            if (callable(is_junction) and is_junction()) or is_link_or_reparse_point(current):
                return "junction", True, current
            if os.path.ismount(current) and not any(_is_same_or_within(known, current) for known in known_roots):
                return "mount", True, current
        except OSError:
            continue
    return "none", False, None


def _link_identity(path: Path | None) -> tuple[int, int] | None:
    if path is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return int(stat.st_dev), int(stat.st_ino)


def _is_same_or_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _dir_identity(metadata: os.stat_result) -> tuple[int, int, int]:
    return (int(metadata.st_dev), int(metadata.st_ino), int(metadata.st_mode))


def normalize_project_relative_parts(relative_path: str) -> tuple[str, ...]:
    """Validate and split a normalized project-relative path into safe single-segment parts."""
    cleaned = str(relative_path or "").replace("\\", "/").strip()
    if not cleaned or "\x00" in cleaned or cleaned.startswith("/"):
        raise ValueError(f"ruta relativa invalida: {relative_path}")
    raw_parts = cleaned.split("/")
    if not raw_parts or any(part in {"", ".", ".."} for part in raw_parts):
        raise ValueError(f"ruta relativa insegura: {relative_path}")
    if len(raw_parts[0]) >= 2 and raw_parts[0][1] == ":":
        raise ValueError(f"ruta con unidad no permitida: {relative_path}")
    return tuple(raw_parts)


def assert_lexical_chain_clean(root: Path, relative_path: str) -> tuple[str, ...]:
    """Check existing lexical segments inside `root` without crossing links/reparse points."""
    parts = normalize_project_relative_parts(relative_path)
    base = root.resolve(strict=False)
    current = base
    for part in parts:
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        if is_stat_link_or_reparse_point(metadata):
            raise MutationPathChangedError("La ruta de escritura contiene un enlace o punto de reanalisis.")
    return parts


def _fsync_dir_fd_best_effort(directory_fd: int) -> None:
    if os.name != "posix":
        return
    try:
        os.fsync(directory_fd)
    except OSError as exc:
        if exc.errno not in {errno.EBADF, errno.EINVAL, getattr(errno, "ENOTSUP", errno.EINVAL)}:
            raise


def _open_windows_file_without_follow(path: Path) -> int:  # pragma: no cover - Windows-only API
    import ctypes
    import msvcrt
    from ctypes import wintypes

    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
    get_last_error = getattr(ctypes, "get_last_error")  # noqa: B009
    format_error = getattr(ctypes, "FormatError")  # noqa: B009
    open_osfhandle = getattr(msvcrt, "open_osfhandle")  # noqa: B009

    generic_read = 0x80000000
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    open_reparse_point = 0x00200000
    kernel32 = win_dll("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(path),
        generic_read,
        share_all,
        None,
        open_existing,
        open_reparse_point,
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        error = int(get_last_error())
        raise OSError(error, format_error(error), str(path))
    try:
        return int(open_osfhandle(int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0)))
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


@dataclass(frozen=True)
class GuardedParent:
    """Verified parent directory handle/fd guard for atomic patch operations."""

    auth_root: Path
    directory: Path
    leaf_name: str
    auth_root_fd: int
    auth_root_identity: tuple[int, int, int]
    directory_fd: int
    directory_identity: tuple[int, int, int]

    def verify(self) -> None:
        try:
            root_meta = os.fstat(self.auth_root_fd)
            dir_meta = os.fstat(self.directory_fd)
        except OSError as exc:
            raise MutationPathChangedError("No se pudo verificar el handle del directorio protegido.") from exc
        if (
            is_stat_link_or_reparse_point(root_meta)
            or not os.path.isdir(self.auth_root)
            or _dir_identity(root_meta) != self.auth_root_identity
            or is_stat_link_or_reparse_point(dir_meta)
            or _dir_identity(dir_meta) != self.directory_identity
        ):
            raise MutationPathChangedError("La identidad del directorio protegido cambio.")
        if os.name == "nt":
            try:
                lexical_meta = self.directory.lstat()
            except OSError as exc:
                raise MutationPathChangedError("El directorio protegido ya no es accesible.") from exc
            if is_stat_link_or_reparse_point(lexical_meta) or _dir_identity(lexical_meta) != self.directory_identity:
                raise MutationPathChangedError("El directorio padre fue reemplazado o convertido en enlace.")

    def stat_leaf(self, *, allow_missing: bool) -> os.stat_result | None:
        self.verify()
        try:
            if os.name == "posix":
                metadata = os.lstat(self.leaf_name, dir_fd=self.directory_fd)
            else:
                metadata = (self.directory / self.leaf_name).lstat()
        except FileNotFoundError:
            if allow_missing:
                return None
            raise
        if is_stat_link_or_reparse_point(metadata):
            raise MutationPathChangedError("La ruta objetivo contiene un enlace o punto de reanalisis.")
        if stat.S_ISDIR(metadata.st_mode):
            raise IsADirectoryError(self.leaf_name)
        if not stat.S_ISREG(metadata.st_mode):
            raise MutationPathChangedError("La ruta objetivo no es un archivo regular.")
        return metadata

    def leaf_exists(self) -> bool:
        return self.stat_leaf(allow_missing=True) is not None

    def read_bytes(self, *, max_bytes: int | None = None) -> bytes:
        metadata = self.stat_leaf(allow_missing=False)
        assert metadata is not None
        if max_bytes is not None and metadata.st_size > max_bytes:
            raise OSError("archivo demasiado grande para edicion quirurgica")
        self.verify()
        if os.name == "posix":
            flags = (
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
            )
            try:
                fd = os.open(self.leaf_name, flags, dir_fd=self.directory_fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise MutationPathChangedError("El archivo objetivo es un enlace simbolico.") from exc
                raise
        else:
            fd = _open_windows_file_without_follow(self.directory / self.leaf_name)
        try:
            fmeta = os.fstat(fd)
            if is_stat_link_or_reparse_point(fmeta) or not stat.S_ISREG(fmeta.st_mode):
                raise MutationPathChangedError("El archivo objetivo es un enlace o tipo no permitido.")
            if max_bytes is not None and fmeta.st_size > max_bytes:
                raise OSError("archivo demasiado grande para edicion quirurgica")
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, "rb") as handle:
            if max_bytes is None:
                return handle.read()
            content = handle.read(max_bytes + 1)
            if len(content) > max_bytes:
                raise OSError("archivo demasiado grande para edicion quirurgica")
            return content

    def read_text(self, *, encoding: str = "utf-8", errors: str = "strict", max_bytes: int | None = None) -> str:
        raw = self.read_bytes(max_bytes=max_bytes)
        with io.TextIOWrapper(io.BytesIO(raw), encoding=encoding, errors=errors, newline=None) as reader:
            return reader.read()

    def _unlink_temp(self, temp_name: str) -> None:
        self.verify()
        with suppress(FileNotFoundError):
            if os.name == "posix":
                os.unlink(temp_name, dir_fd=self.directory_fd)
            else:
                os.unlink(self.directory / temp_name)

    def _commit_replace(self, temp_name: str, *, exist_ok: bool) -> None:
        self.verify()
        leaf_meta = self.stat_leaf(allow_missing=True)
        if not exist_ok and leaf_meta is not None:
            raise FileExistsError(self.leaf_name)
        if os.name == "posix":
            os.replace(temp_name, self.leaf_name, src_dir_fd=self.directory_fd, dst_dir_fd=self.directory_fd)
            _fsync_dir_fd_best_effort(self.directory_fd)
        else:
            os.replace(self.directory / temp_name, self.directory / self.leaf_name)

    def atomic_write_text(
        self,
        content: str,
        *,
        encoding: str = "utf-8",
        exist_ok: bool = True,
        newline: str | None = None,
        before_replace: Callable[[], None] | None = None,
        preserve_mode: bool = False,
    ) -> bool:
        existing = self.stat_leaf(allow_missing=True)
        existed = existing is not None
        if not exist_ok and existed:
            raise FileExistsError(self.leaf_name)
        temp_name = f".{uuid4().hex}.tmp"
        self.verify()
        if os.name == "posix":
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(temp_name, flags, 0o600, dir_fd=self.directory_fd)
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            fd = os.open(self.directory / temp_name, flags, 0o600)
        cleanup_needed = True
        primary_error = False
        try:
            temp_meta = os.fstat(fd)
            if is_stat_link_or_reparse_point(temp_meta) or not stat.S_ISREG(temp_meta.st_mode):
                os.close(fd)
                raise MutationPathChangedError("El archivo temporal de escritura es un enlace o tipo invalido.")
            with os.fdopen(fd, "w", encoding=encoding, newline=newline) as handle:
                if preserve_mode and existing is not None and os.name == "posix":
                    os.fchmod(handle.fileno(), existing.st_mode & 0o777)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            if before_replace is not None:
                before_replace()
            self._commit_replace(temp_name, exist_ok=exist_ok)
            cleanup_needed = False
            return existed
        except BaseException:
            primary_error = True
            raise
        finally:
            if cleanup_needed:
                try:
                    self._unlink_temp(temp_name)
                except MutationPathChangedError:
                    if not primary_error:
                        raise

    def unlink_leaf(self) -> None:
        self.stat_leaf(allow_missing=False)
        self.verify()
        if os.name == "posix":
            os.unlink(self.leaf_name, dir_fd=self.directory_fd)
            _fsync_dir_fd_best_effort(self.directory_fd)
        else:
            os.unlink(self.directory / self.leaf_name)

    def rename_to(self, destination: GuardedParent, *, content: str = "", overwrite: bool = False) -> None:
        self.verify()
        destination.verify()
        self.stat_leaf(allow_missing=False)
        dst_meta = destination.stat_leaf(allow_missing=True)
        if dst_meta is not None and not overwrite:
            raise FileExistsError(destination.leaf_name)
        self.verify()
        destination.verify()
        if os.name == "posix":
            os.replace(
                self.leaf_name,
                destination.leaf_name,
                src_dir_fd=self.directory_fd,
                dst_dir_fd=destination.directory_fd,
            )
            _fsync_dir_fd_best_effort(self.directory_fd)
            _fsync_dir_fd_best_effort(destination.directory_fd)
        else:
            os.replace(
                self.directory / self.leaf_name,
                destination.directory / destination.leaf_name,
            )
        if content.strip():
            destination.atomic_write_text(content, encoding="utf-8", exist_ok=True)


def _open_verified_dir_at_root(root: Path, stack: ExitStack) -> tuple[int, tuple[int, int, int]]:
    try:
        root_meta = root.lstat()
    except OSError as exc:
        raise MutationPathChangedError("La raiz del proyecto no es accesible.") from exc
    if is_stat_link_or_reparse_point(root_meta) or not stat.S_ISDIR(root_meta.st_mode):
        raise MutationPathChangedError("La raiz del proyecto no puede ser un enlace o punto de reanalisis.")
    identity = _dir_identity(root_meta)
    if os.name == "nt":
        from nexo.conversation_attachments import _open_verified_directory_fd

        try:
            descriptor = _open_verified_directory_fd(root, expected_identity=identity)
        except Exception as exc:
            raise MutationPathChangedError("No se pudo fijar la raiz del proyecto.") from exc
        stack.callback(os.close, descriptor)
        return descriptor, identity
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(root, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise MutationPathChangedError("La raiz del proyecto contiene un enlace simbolico.") from exc
        raise MutationPathChangedError("No se pudo abrir la raiz del proyecto.") from exc
    stack.callback(os.close, descriptor)
    fmeta = os.fstat(descriptor)
    if is_stat_link_or_reparse_point(fmeta) or not stat.S_ISDIR(fmeta.st_mode) or _dir_identity(fmeta) != identity:
        raise MutationPathChangedError("La identidad de la raiz del proyecto cambio.")
    return descriptor, identity


@contextmanager
def open_guarded_parent(root: Path, relative_path: str, *, create_parents: bool = False) -> Iterator[GuardedParent]:
    """Open and lock verified directory handles from `root` to the parent of `relative_path`."""
    parts = normalize_project_relative_parts(relative_path)
    resolved_root = root.resolve(strict=False)
    parent_parts, leaf_name = parts[:-1], parts[-1]
    with ExitStack() as stack:
        auth_root_fd, auth_root_identity = _open_verified_dir_at_root(resolved_root, stack)
        current_path = resolved_root
        current_fd = auth_root_fd
        current_identity = auth_root_identity
        for part in parent_parts:
            cur_fmeta = os.fstat(current_fd)
            if is_stat_link_or_reparse_point(cur_fmeta) or _dir_identity(cur_fmeta) != current_identity:
                raise MutationPathChangedError("La identidad del directorio padre cambio durante el recorrido.")
            current_path = current_path / part
            if os.name == "nt":
                from nexo.conversation_attachments import _open_verified_directory_fd

                try:
                    child_meta = current_path.lstat()
                except FileNotFoundError:
                    if not create_parents:
                        raise
                    try:
                        current_path.mkdir()
                    except FileExistsError:
                        pass
                    child_meta = current_path.lstat()
                if is_stat_link_or_reparse_point(child_meta):
                    raise MutationPathChangedError("La ruta de escritura contiene un enlace o punto de reanalisis.")
                if not stat.S_ISDIR(child_meta.st_mode):
                    raise NotADirectoryError(str(current_path))
                child_identity = _dir_identity(child_meta)
                try:
                    next_fd = _open_verified_directory_fd(current_path, expected_identity=child_identity)
                except Exception as exc:
                    raise MutationPathChangedError("No se pudo fijar el directorio padre protegido.") from exc
                stack.callback(os.close, next_fd)
            else:
                flags = (
                    os.O_RDONLY
                    | getattr(os, "O_DIRECTORY", 0)
                    | getattr(os, "O_NOFOLLOW", 0)
                    | getattr(os, "O_CLOEXEC", 0)
                )
                try:
                    next_fd = os.open(part, flags, dir_fd=current_fd)
                except FileNotFoundError:
                    if not create_parents:
                        raise
                    try:
                        os.mkdir(part, dir_fd=current_fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(part, flags, dir_fd=current_fd)
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise MutationPathChangedError(
                            "La ruta de escritura contiene un enlace o punto de reanalisis."
                        ) from exc
                    raise
                stack.callback(os.close, next_fd)
                child_fmeta = os.fstat(next_fd)
                if is_stat_link_or_reparse_point(child_fmeta) or not stat.S_ISDIR(child_fmeta.st_mode):
                    raise MutationPathChangedError("La ruta de escritura contiene un enlace o punto de reanalisis.")
                child_identity = _dir_identity(child_fmeta)
            current_fd = next_fd
            current_identity = child_identity
        guard = GuardedParent(
            auth_root=resolved_root,
            directory=current_path,
            leaf_name=leaf_name,
            auth_root_fd=auth_root_fd,
            auth_root_identity=auth_root_identity,
            directory_fd=current_fd,
            directory_identity=current_identity,
        )
        guard.verify()
        yield guard
