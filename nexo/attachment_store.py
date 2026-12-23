"""File identity, quotas and verified filesystem operations for attachment storage."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

from nexo.attachment_staging import AttachmentRef
from nexo.storage import harden_directory

COPY_CHUNK_BYTES = 1024 * 1024
DEFAULT_MAX_PROVIDER_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_THUMBNAIL_BYTES = 512 * 1024
DirectoryIdentity = tuple[int, int, int]


class AttachmentContentPort(Protocol):
    """Provider-facing capability: IDs + ownership, never arbitrary paths."""

    def metadata(self, attachment_id: str, *, conversation_id: str) -> AttachmentRef: ...

    def read_bytes(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_PROVIDER_BYTES,
    ) -> bytes: ...

    def iter_bytes(
        self,
        attachment_id: str,
        *,
        conversation_id: str,
        max_bytes: int = DEFAULT_MAX_PROVIDER_BYTES,
        chunk_size: int = COPY_CHUNK_BYTES,
    ) -> Iterator[bytes]: ...


class ConversationDirectoryPort(Protocol):
    """Minimal scope-store surface needed to resolve an existing conversation."""

    def conversation_dir(self, conversation_id: str) -> Path: ...


class AttachmentMaterializationPort(Protocol):
    """Backend-only opener capability; no re-openable path crosses the seam."""

    def invoke_authorized_opener(
        self,
        opener: Callable[[BinaryIO], None],
        *,
        attachment_id: str,
        conversation_id: str,
    ) -> None: ...


class AttachmentError(RuntimeError):
    """Base error for attachment storage/access failures."""


class AttachmentNotFoundError(AttachmentError):
    pass


class AttachmentOwnershipError(AttachmentError):
    pass


class AttachmentStageCancelled(AttachmentError):
    pass


class AttachmentContentTooLarge(AttachmentError):
    pass


class AttachmentIdentityDeleteUnavailable(AttachmentError):
    """The platform cannot delete a captured file by identity without a name race."""


@dataclass(frozen=True)
class _OwnedArtifact:
    path: Path
    identity: DirectoryIdentity


def _validate_positive_limit(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} debe ser un entero positivo")


def _validate_provider_limit(value: int) -> None:
    _validate_positive_limit(value, "max_bytes")


def _validate_thumbnail_limit(value: int) -> None:
    _validate_positive_limit(value, "max_bytes")
    if value > DEFAULT_MAX_THUMBNAIL_BYTES:
        raise ValueError(f"max_bytes excede el contrato de miniaturas ({DEFAULT_MAX_THUMBNAIL_BYTES})")


def _file_identity(value: os.stat_result) -> tuple[int, int, int]:
    return (int(value.st_dev), int(value.st_ino), int(value.st_mode))


def _content_identity(value: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        int(value.st_dev),
        int(value.st_ino),
        int(value.st_size),
        int(value.st_mtime_ns),
        int(value.st_ctime_ns),
    )


def _restrict_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _capture_regular_artifact(
    path: Path,
    *,
    label: str,
    missing_ok: bool,
) -> _OwnedArtifact | None:
    if _path_is_link_or_reparse(path):
        raise AttachmentError(f"{label} no puede ser link ni reparse point")
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise AttachmentNotFoundError(f"{label} ausente") from None
    except OSError as exc:
        raise AttachmentError(f"{label} invalido") from exc
    if (
        not stat.S_ISREG(metadata.st_mode)
        or _metadata_is_link_or_reparse(metadata)
        or int(getattr(metadata, "st_nlink", 1)) != 1
    ):
        raise AttachmentError(f"{label} debe ser un archivo regular privado")
    return _OwnedArtifact(path, _file_identity(metadata))


def _artifact_metadata_matches(metadata: os.stat_result, expected_identity: DirectoryIdentity) -> bool:
    return (
        stat.S_ISREG(metadata.st_mode)
        and not _metadata_is_link_or_reparse(metadata)
        and int(getattr(metadata, "st_nlink", 1)) == 1
        and _file_identity(metadata) == expected_identity
    )


def _unlink_exact_artifact_windows(  # pragma: no cover - exercised on Windows
    path: Path, *, expected_identity: DirectoryIdentity
) -> bool:
    """Mark the exact verified Windows file handle for deletion on close."""

    import ctypes
    import msvcrt
    from ctypes import wintypes

    # These attributes are intentionally resolved lazily: typing the module on
    # POSIX must not require Windows-only ctypes/MSVCRT APIs.
    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
    get_last_error = getattr(ctypes, "get_last_error")  # noqa: B009
    format_error = getattr(ctypes, "FormatError")  # noqa: B009
    open_osfhandle = getattr(msvcrt, "open_osfhandle")  # noqa: B009
    get_osfhandle = getattr(msvcrt, "get_osfhandle")  # noqa: B009

    delete_access = 0x00010000
    generic_read = 0x80000000
    share_read_write_delete = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    file_flag_open_reparse_point = 0x00200000
    file_disposition_info = 4

    class FileDispositionInfo(ctypes.Structure):
        _fields_ = [("delete_file", wintypes.BOOL)]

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
    set_file_information = kernel32.SetFileInformationByHandle
    set_file_information.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    set_file_information.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    handle = create_file(
        str(path),
        delete_access | generic_read,
        share_read_write_delete,
        None,
        open_existing,
        file_flag_open_reparse_point,
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        error = int(get_last_error())
        if error in {2, 3}:
            raise FileNotFoundError(error, format_error(error), str(path))
        raise OSError(error, format_error(error), str(path))

    fd: int | None = None
    try:
        fd = int(open_osfhandle(int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0)))
        metadata = os.fstat(fd)
        if not _artifact_metadata_matches(metadata, expected_identity):
            return False
        disposition = FileDispositionInfo(True)
        os_handle = wintypes.HANDLE(get_osfhandle(fd))
        if not set_file_information(
            os_handle,
            file_disposition_info,
            ctypes.byref(disposition),
            ctypes.sizeof(disposition),
        ):
            error = int(get_last_error())
            raise OSError(error, format_error(error), str(path))
        return True
    finally:
        if fd is not None:
            os.close(fd)
        else:
            close_handle(handle)


def _capture_directory_identity(path: Path, *, label: str) -> DirectoryIdentity:
    if _path_is_link_or_reparse(path):
        raise AttachmentError(f"{label} no puede ser link ni reparse point")
    try:
        before = os.lstat(path)
        path.resolve(strict=True)
        after = os.lstat(path)
    except OSError as exc:
        raise AttachmentError(f"{label} ausente o invalido") from exc
    if (
        not stat.S_ISDIR(before.st_mode)
        or _metadata_is_link_or_reparse(before)
        or _file_identity(before) != _file_identity(after)
        or _metadata_is_link_or_reparse(after)
    ):
        raise AttachmentError(f"{label} no es un directorio regular")
    return _file_identity(after)


def _open_verified_directory_fd(path: Path, *, expected_identity: DirectoryIdentity) -> int:
    """Open and bind a directory descriptor to the expected owner identity."""

    try:
        descriptor = (
            _open_windows_directory_without_delete_share(path)
            if os.name == "nt"
            else os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0),
            )
        )
    except OSError as exc:
        raise AttachmentError("No se pudo abrir el directorio privado capturado") from exc
    metadata = os.fstat(descriptor)
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or _metadata_is_link_or_reparse(metadata)
        or _file_identity(metadata) != expected_identity
    ):
        os.close(descriptor)
        raise AttachmentError("La identidad del directorio privado cambio")
    return descriptor


def _harden_verified_directory(path: Path, *, expected_identity: DirectoryIdentity) -> None:
    """Best-effort hardening through the descriptor bound to the captured owner."""

    descriptor = _open_verified_directory_fd(path, expected_identity=expected_identity)
    try:
        if os.name == "posix":
            try:
                os.fchmod(descriptor, 0o700)
            except OSError:
                pass
    finally:
        os.close(descriptor)


def _replace_between_verified_directories(
    source: Path,
    destination: Path,
    *,
    source_fd: int,
    source_identity: DirectoryIdentity,
    destination_fd: int,
    destination_identity: DirectoryIdentity,
) -> None:
    """Commit a private entry without re-resolving either directory owner."""

    if _file_identity(os.fstat(source_fd)) != source_identity:
        raise AttachmentError("La identidad del directorio de parciales cambio antes del commit")
    if _file_identity(os.fstat(destination_fd)) != destination_identity:
        raise AttachmentError("La identidad del directorio de blobs cambio antes del commit")
    if os.name == "posix":
        os.replace(
            source.name,
            destination.name,
            src_dir_fd=source_fd,
            dst_dir_fd=destination_fd,
        )
    else:  # pragma: no cover - Windows directory guards prevent owner rename
        # The Windows directory handles intentionally omit DELETE sharing, so
        # both full pathnames remain bound to these owners through the replace.
        os.replace(source, destination)


def _open_windows_directory_without_delete_share(path: Path) -> int:  # pragma: no cover - Windows-only API
    """Open a directory handle that prevents owner rename during mutation."""

    import ctypes
    import msvcrt
    from ctypes import wintypes

    # See _unlink_exact_artifact_windows: avoid importing unavailable Windows
    # attributes while this module is type-checked on POSIX.
    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
    get_last_error = getattr(ctypes, "get_last_error")  # noqa: B009
    format_error = getattr(ctypes, "FormatError")  # noqa: B009
    open_osfhandle = getattr(msvcrt, "open_osfhandle")  # noqa: B009

    generic_read = 0x80000000
    share_read_write = 0x00000001 | 0x00000002
    open_existing = 3
    backup_semantics = 0x02000000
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
        share_read_write,
        None,
        open_existing,
        backup_semantics | open_reparse_point,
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


def _assert_directory_identity(
    path: Path,
    *,
    expected_identity: DirectoryIdentity,
    label: str,
    expected_parent: Path | None = None,
    expected_parent_identity: DirectoryIdentity | None = None,
) -> None:
    if expected_parent is not None and expected_parent_identity is not None:
        parent_identity = _capture_directory_identity(expected_parent, label=f"parent de {label}")
        if parent_identity != expected_parent_identity:
            raise AttachmentError(f"La identidad del parent de {label} cambio")
    actual_identity = _capture_directory_identity(path, label=label)
    if actual_identity != expected_identity:
        raise AttachmentError(f"La identidad de {label} cambio")
    if expected_parent is not None:
        try:
            resolved = path.resolve(strict=True)
            resolved_parent = expected_parent.resolve(strict=True)
        except OSError as exc:
            raise AttachmentError(f"{label} ausente o invalido") from exc
        if resolved.parent != resolved_parent:
            raise AttachmentError(f"{label} quedo fuera de su parent capturado")
        if _capture_directory_identity(path, label=label) != expected_identity:
            raise AttachmentError(f"La identidad de {label} cambio durante la validacion")


def _assert_private_directory(
    path: Path,
    *,
    expected_parent: Path,
    expected_parent_identity: DirectoryIdentity,
) -> None:
    identity = _capture_directory_identity(path, label="directorio privado de adjuntos")
    _assert_directory_identity(
        path,
        expected_identity=identity,
        label="directorio privado de adjuntos",
        expected_parent=expected_parent,
        expected_parent_identity=expected_parent_identity,
    )


def _verify_existing_blob(path: Path, *, size_bytes: int, sha256: str) -> None:
    fd = _open_verified_blob(path, size_bytes=size_bytes, sha256=sha256)
    os.close(fd)


def _open_verified_blob(path: Path, *, size_bytes: int, sha256: str) -> int:
    """Open one immutable private blob after link, identity, size and hash checks."""

    if _path_is_link_or_reparse(path):
        raise AttachmentError("Blob content-addressed no puede ser link ni reparse point")
    try:
        before_open = os.lstat(path)
    except FileNotFoundError as exc:
        raise AttachmentNotFoundError("Blob de adjunto ausente") from exc
    except OSError as exc:
        raise AttachmentError("Blob content-addressed invalido") from exc
    if (
        not stat.S_ISREG(before_open.st_mode)
        or _metadata_is_link_or_reparse(before_open)
        or int(getattr(before_open, "st_nlink", 1)) != 1
    ):
        raise AttachmentError("Blob content-addressed debe ser un archivo regular privado")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise AttachmentNotFoundError("Blob de adjunto ausente") from exc
    except OSError as exc:
        raise AttachmentError("Blob content-addressed invalido") from exc
    try:
        opened = os.fstat(fd)
        if _file_identity(before_open) != _file_identity(opened):
            raise AttachmentError("Blob content-addressed cambio durante la autorizacion")
        if (
            not stat.S_ISREG(opened.st_mode)
            or _metadata_is_link_or_reparse(opened)
            or int(getattr(opened, "st_nlink", 1)) != 1
            or opened.st_size != size_bytes
        ):
            raise AttachmentError("Blob content-addressed inconsistente")
        _verify_blob_identity(fd, size_bytes=size_bytes, sha256=sha256)
        after_verify = os.fstat(fd)
        if (
            _content_identity(opened) != _content_identity(after_verify)
            or _metadata_is_link_or_reparse(after_verify)
            or int(getattr(after_verify, "st_nlink", 1)) != 1
        ):
            raise AttachmentError("Blob content-addressed cambio durante la verificacion")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _path_is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        metadata = os.lstat(path)
    except OSError:
        return False
    return _metadata_is_link_or_reparse(metadata)


def _metadata_is_link_or_reparse(metadata: os.stat_result) -> bool:
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    attributes = int(getattr(metadata, "st_file_attributes", 0))
    return stat.S_ISLNK(metadata.st_mode) or bool(attributes & reparse_flag)


def _verify_blob_identity(fd: int, *, size_bytes: int, sha256: str) -> None:
    digest = hashlib.sha256()
    count = 0
    try:
        with os.fdopen(os.dup(fd), "rb", closefd=True) as verifier:
            while True:
                chunk = verifier.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
                count += len(chunk)
    finally:
        os.lseek(fd, 0, os.SEEK_SET)
    if count != size_bytes or digest.hexdigest() != sha256:
        raise AttachmentError("Hash del blob de adjunto invalido")


def _fsync_directory(directory: Path) -> None:
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(directory, flags)
    except OSError:
        return
    try:
        try:
            os.fsync(descriptor)
        except OSError:
            return
    finally:
        os.close(descriptor)


def _fsync_directory_fd(descriptor: int) -> None:
    if os.name != "posix":
        return
    try:
        os.fsync(descriptor)
    except OSError:
        return


def _prepare_private_directory(
    path: Path,
    *,
    expected_parent: Path,
    create_parents: bool = False,
    expected_parent_identity: DirectoryIdentity | None = None,
) -> None:
    if _path_is_link_or_reparse(path):
        raise AttachmentError("El directorio privado de adjuntos no puede ser symlink")
    parent_identity = expected_parent_identity or _capture_directory_identity(
        expected_parent,
        label="parent privado de adjuntos",
    )
    try:
        _assert_directory_identity(
            expected_parent,
            expected_identity=parent_identity,
            label="parent privado de adjuntos",
        )
    except AttachmentError as exc:
        if not expected_parent.exists():
            raise AttachmentNotFoundError("La conversacion existente desaparecio durante la operacion") from exc
        raise
    created = False
    try:
        if not create_parents:
            parent_fd = _open_verified_directory_fd(expected_parent, expected_identity=parent_identity)
            try:
                if os.name == "posix":
                    try:
                        os.mkdir(path.name, mode=0o700, dir_fd=parent_fd)
                        created = True
                    except FileExistsError:
                        pass
                else:  # pragma: no cover - Windows lacks descriptor-relative mkdir
                    existed = path.exists()
                    path.mkdir(parents=False, exist_ok=True)
                    created = not existed
                if _file_identity(os.fstat(parent_fd)) != parent_identity:
                    raise AttachmentError("La identidad del parent privado cambio durante la creacion")
            finally:
                os.close(parent_fd)
        else:
            existed = path.exists()
            path.mkdir(parents=create_parents, exist_ok=True)
            created = not existed
    except FileNotFoundError as exc:
        if getattr(exc, "winerror", None) == 206 or (os.name == "nt" and expected_parent.exists()):
            raise AttachmentError("La ruta de adjuntos supera el limite de longitud del sistema operativo") from exc
        raise AttachmentNotFoundError("La conversacion existente desaparecio durante la operacion") from exc
    except OSError as exc:
        raise AttachmentError("No se pudo preparar el directorio privado bajo el owner capturado") from exc
    try:
        _assert_directory_identity(
            expected_parent,
            expected_identity=parent_identity,
            label="parent privado de adjuntos",
        )
    except AttachmentError as exc:
        if created:
            # Best-effort rollback of an empty directory.  It is never treated
            # as proof of cleanup and the constructor still fails closed.
            try:
                path.rmdir()
            except OSError:
                pass
        if not expected_parent.exists():
            raise AttachmentNotFoundError("La conversacion existente desaparecio durante la operacion") from exc
        raise
    _assert_private_directory(
        path,
        expected_parent=expected_parent,
        expected_parent_identity=parent_identity,
    )
    harden_directory(path)
