"""Durable, idempotent local SQLite ledger for LLM token accounting (I2)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.redaction import redact_sensitive_text
from nexo.storage import harden_directory

_T = TypeVar("_T")

VALID_USAGE_ORIGINS = frozenset({"measured", "estimated", "unknown"})
MIN_SAFE_WAL_SQLITE_VERSION = (3, 51, 3)
SAFE_WAL_BACKPORTS = {(3, 44): (3, 44, 6), (3, 50): (3, 50, 7)}
DEFAULT_VIEW_ENTRIES_LIMIT = 20
DEFAULT_BUSY_RETRY_ATTEMPTS = 8
DEFAULT_BUSY_TIMEOUT_MS = 5000

_SYNCED_DIR_PREFIXES = (
    "onedrive",
    "dropbox",
    "google drive",
    "googledrive",
    "icloud",
    "sharepoint",
    "box sync",
    "nextcloud",
    "owncloud",
)
_POSIX_NETWORK_FS = frozenset({"cifs", "smbfs", "nfs", "nfs4", "sshfs", "afpfs", "fuse.rclone"})


class BudgetLedgerError(RuntimeError):
    """Base error for durable budget ledger failures."""


class LedgerUnavailableError(BudgetLedgerError):
    """Raised when no valid local private directory can host the SQLite ledger."""


class BudgetOpConflictError(ValueError):
    """Raised when an existing op_id is reused with different payload content."""


class BudgetLedgerDiskFullError(BudgetLedgerError):
    """Raised when SQLite reports ENOSPC / database or disk full."""


class BudgetLedgerBusyError(BudgetLedgerError):
    """Raised when SQLite remains locked past bounded contention retries."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonical_digest(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def sqlite_supports_safe_wal(version: tuple[int, int, int]) -> bool:
    """Check the release and maintenance branches with the WAL-reset fix."""
    minimum = SAFE_WAL_BACKPORTS.get((version[0], version[1]), MIN_SAFE_WAL_SQLITE_VERSION)
    return version >= minimum


def _detect_network_or_synced_reason(target: Path, *, allow_wsl_9p_host: bool = False) -> str:
    raw_str = str(target)
    if raw_str.startswith(("\\\\", "//")):
        return "unc_network_path"
    for part in target.parts:
        low = part.strip().casefold()
        if any(
            low == prefix or low.startswith(f"{prefix} - ") or low.startswith(f"{prefix} ")
            for prefix in _SYNCED_DIR_PREFIXES
        ):
            return f"synced_folder:{part}"
    if sys.platform == "win32":
        try:
            drive = os.path.splitdrive(str(target.resolve(strict=False)))[0]
            if drive and not drive.startswith("\\\\"):
                drive_root = f"{drive}\\"
                kind = int(ctypes.windll.kernel32.GetDriveTypeW(drive_root))  # type: ignore[attr-defined]
                if kind == 4:
                    return f"windows_network_drive:{drive}"
        except (AttributeError, OSError, ValueError):
            pass
    else:
        mounts_file = Path("/proc/mounts")
        if mounts_file.is_file():
            resolved = target.resolve(strict=False)
            best_mount = ""
            best_fs = ""
            try:
                for line in mounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    fields = line.split()
                    if len(fields) < 3:
                        continue
                    mount = fields[1].replace("\\040", " ")
                    fs_type = fields[2].casefold()
                    if (
                        str(resolved) == mount or str(resolved).startswith(mount.rstrip("/") + "/") or mount == "/"
                    ) and len(mount) > len(best_mount):
                        best_mount = mount
                        best_fs = fs_type
            except OSError:
                best_fs = ""
            network_fs = set(_POSIX_NETWORK_FS)
            if not allow_wsl_9p_host:
                network_fs.update({"9p", "drvfs"})
            if best_fs in network_fs:
                return f"posix_network_fs:{best_fs}"
    forced = os.environ.get("NEXO_BUDGET_LEDGER_NETWORK_PREFIXES", "").strip()
    if forced:
        for item in forced.split(os.pathsep):
            cleaned = item.strip()
            if cleaned and str(target).casefold().startswith(cleaned.casefold()):
                return f"configured_network_prefix:{cleaned}"
    return ""


def _current_windows_user_sid() -> str:
    if sys.platform != "win32":
        return ""
    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    h_tok = wt.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(h_tok)):
        return ""
    try:
        needed = wt.DWORD(0)
        advapi32.GetTokenInformation(h_tok, 1, None, 0, ctypes.byref(needed))
        if needed.value <= 0:
            return ""
        buf = (ctypes.c_ubyte * needed.value)()
        if not advapi32.GetTokenInformation(h_tok, 1, buf, needed.value, ctypes.byref(needed)):
            return ""
        sid_ptr = ctypes.c_void_p.from_buffer_copy(bytes(buf[: ctypes.sizeof(ctypes.c_void_p)]))
        sid_str = wt.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_str)):
            return ""
        try:
            return str(sid_str.value or "")
        finally:
            kernel32.LocalFree(sid_str)
    finally:
        kernel32.CloseHandle(h_tok)


def _apply_windows_owner_dacl(path: Path) -> bool:
    """Restrict file/directory DACL to current user SID + SYSTEM on Windows."""
    if sys.platform != "win32" or not path.exists():
        return False
    user_sid = _current_windows_user_sid()
    if not user_sid:
        return False
    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR,
        wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    advapi32.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wt.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wt.BOOL),
    ]
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wt.LPWSTR,
        wt.DWORD,
        wt.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    sddl = f"D:P(A;OICI;FA;;;{user_sid})(A;OICI;FA;;;SY)"
    sd = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sd), None):
        return False
    try:
        dacl = ctypes.c_void_p()
        present = wt.BOOL()
        defaulted = wt.BOOL()
        if not advapi32.GetSecurityDescriptorDacl(
            sd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        ):
            return False
        # SE_FILE_OBJECT=1, DACL_SECURITY_INFORMATION=4, PROTECTED_DACL_SECURITY_INFORMATION=0x80000000
        rc = advapi32.SetNamedSecurityInfoW(str(path), 1, 0x00000004 | 0x80000000, None, None, dacl, None)
        return rc == 0
    finally:
        kernel32.LocalFree(sd)


def _verify_windows_private_dacl(path: Path, *, allow_vanished: bool = False) -> None:
    if allow_vanished and not path.exists() and not is_link_or_reparse_point(path):
        return
    sddl = inspect_windows_owner_dacl(path)
    user_sid = _current_windows_user_sid()
    if not sddl or not sddl.startswith("D:") or not user_sid:
        if allow_vanished and not path.exists() and not is_link_or_reparse_point(path):
            return
        raise LedgerUnavailableError(f"No se pudo verificar la DACL privada de Windows en {path.name}.")
    prefix, sep, aces_blob = sddl.partition("(")
    if not sep or "P" not in prefix:
        raise LedgerUnavailableError(f"La DACL en {path.name} no tiene herencia protegida (D:P).")
    allowed_trustees = {user_sid, "SY"}
    has_user_ace = False
    depth = 0
    current_ace: list[str] = []
    for ch in "(" + aces_blob:
        if ch == "(":
            depth += 1
            if depth == 1:
                current_ace = []
                continue
        elif ch == ")":
            depth -= 1
            if depth == 0:
                parts = "".join(current_ace).split(";")
                if len(parts) < 6:
                    raise LedgerUnavailableError(f"ACE inesperada en {path.name}.")
                ace_type, ace_flags, trustee = parts[0], parts[1], parts[5]
                if ace_type != "A" or "ID" in ace_flags or trustee not in allowed_trustees:
                    raise LedgerUnavailableError(
                        f"DACL no privada o heredada en {path.name}: principal no permitido ({trustee})."
                    )
                if trustee == user_sid:
                    has_user_ace = True
                continue
        if depth >= 1:
            current_ace.append(ch)
    if not has_user_ace:
        raise LedgerUnavailableError(f"DACL de {path.name} no concede control al propietario actual.")


def inspect_windows_owner_dacl(path: Path) -> str:
    if sys.platform != "win32" or not path.exists():
        return ""
    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wt.LPWSTR,
        wt.DWORD,
        wt.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        wt.DWORD,
        ctypes.POINTER(wt.LPWSTR),
        ctypes.c_void_p,
    ]
    sd = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    rc = advapi32.GetNamedSecurityInfoW(str(path), 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd))
    if rc != 0:
        return ""
    try:
        out = wt.LPWSTR()
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, 4, ctypes.byref(out), None):
            return ""
        try:
            return str(out.value or "")
        finally:
            kernel32.LocalFree(out)
    finally:
        kernel32.LocalFree(sd)


def secure_ledger_directory(path: Path) -> bool:
    if is_link_or_reparse_point(path):
        raise LedgerUnavailableError("El directorio del ledger no puede ser un enlace simbolico ni junction.")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LedgerUnavailableError(f"No se pudo preparar el directorio del ledger: {exc}") from exc
    if is_link_or_reparse_point(path):
        raise LedgerUnavailableError("El directorio del ledger es un enlace tras crearlo.")
    if os.name == "nt":
        if not _apply_windows_owner_dacl(path):
            raise LedgerUnavailableError("No se pudo aplicar una DACL privada al directorio del ledger.")
        _verify_windows_private_dacl(path)
        return True
    try:
        harden_directory(path)
        os.chmod(path, 0o700)
        st = path.stat()
    except OSError as exc:
        raise LedgerUnavailableError(f"No se pudieron asegurar permisos en directorio del ledger: {exc}") from exc
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid) and st.st_uid != geteuid():
        raise LedgerUnavailableError("El directorio del ledger pertenece a otro propietario.")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        raise LedgerUnavailableError(f"Permisos inseguros en directorio del ledger: {oct(mode)}")
    return True


def secure_ledger_file(path: Path, *, allow_vanished: bool = False) -> bool:
    if is_link_or_reparse_point(path):
        raise LedgerUnavailableError("Archivo del ledger no puede ser un enlace simbolico.")
    if not path.exists():
        return True
    if os.name == "nt":
        if not _apply_windows_owner_dacl(path):
            if allow_vanished and not path.exists() and not is_link_or_reparse_point(path):
                return True
            raise LedgerUnavailableError(f"No se pudo aplicar una DACL privada en {path.name}.")
        _verify_windows_private_dacl(path, allow_vanished=allow_vanished)
        return True
    try:
        os.chmod(path, 0o600)
        st = path.stat()
    except FileNotFoundError as exc:
        if allow_vanished and not is_link_or_reparse_point(path):
            return True
        raise LedgerUnavailableError(f"No se pudo asegurar {path.name}: desaparecio.") from exc
    except OSError as exc:
        raise LedgerUnavailableError(f"No se pudieron asegurar permisos en {path.name}: {exc}") from exc
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid) and st.st_uid != geteuid():
        raise LedgerUnavailableError(f"El archivo {path.name} pertenece a otro propietario.")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        raise LedgerUnavailableError(f"Permisos inseguros en archivo del ledger: {oct(mode)}")
    return True


def secure_sqlite_sidecars(db_path: Path) -> bool:
    ok = secure_ledger_file(db_path)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists() or is_link_or_reparse_point(sidecar):
            ok = secure_ledger_file(sidecar, allow_vanished=True) and ok
    return ok


@dataclass(frozen=True)
class LedgerStorageStatus:
    db_path: str
    storage_location: str
    fallback_reason: str
    available: bool
    wal_enabled: bool
    journal_mode: str
    sqlite_version: str
    acl_verified: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class BudgetProjection:
    job_id: str
    cursor_seq: int
    version: int
    total_tokens: int
    measured_tokens: int
    estimated_tokens: int
    unknown_tokens: int
    unknown_count: int
    budget_limit: int
    legacy_migrated_version: str
    legacy_migration_id: str
    entry_count: int
    last_op_id: str
    origin: str
    duplicate: bool = False
    storage_location: str = "primary"
    fallback_reason: str = ""
    journal_mode: str = "wal"
    sqlite_version: str = sqlite3.sqlite_version

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _legacy_integer(value: object) -> int:
    """Read a numeric value from persisted usage, preserving numeric strings."""
    if not value:
        return 0
    if isinstance(value, (int, float, str)):
        return int(value)
    raise TypeError("el uso historico contiene un campo numerico invalido")


def classify_usage_result(result: object) -> tuple[int, int, str]:
    """Extract (tokens, attempts, origin) strictly distinguishing measured/estimated/unknown."""
    if isinstance(result, Mapping):
        explicit_origin = str(result.get("usage_origin") or result.get("origin") or "").strip().lower()
        attempts = max(1, int(result.get("attempts", 1) or 1))
        measured_prompt = result.get("prompt_tokens")
        measured_output = result.get("output_tokens")
        if explicit_origin in VALID_USAGE_ORIGINS:
            raw_tokens = result.get("total_tokens", result.get("estimated_tokens", 0))
            if explicit_origin == "unknown":
                return 0, attempts, "unknown"
            return max(0, int(raw_tokens or 0)), attempts, explicit_origin
        if bool(result.get("usage_measured")) or (measured_prompt is not None and measured_output is not None):
            total = max(0, int(measured_prompt or 0) + int(measured_output or 0))
            return total, attempts, "measured"
        estimated = int(result.get("estimated_tokens", 0) or 0)
        if estimated > 0:
            return estimated, attempts, "estimated"
        return 0, attempts, "unknown"

    explicit_origin = str(getattr(result, "usage_origin", "") or "").strip().lower()
    attempts = max(1, int(getattr(result, "attempts", 1) or 1))
    if explicit_origin in VALID_USAGE_ORIGINS:
        if explicit_origin == "unknown":
            return 0, attempts, "unknown"
        raw = getattr(result, "measured_tokens", None)
        if raw is None:
            raw = getattr(result, "estimated_tokens", 0)
        return max(0, int(raw or 0)), attempts, explicit_origin
    prompt_toks = getattr(result, "prompt_tokens", None)
    output_toks = getattr(result, "output_tokens", None)
    if bool(getattr(result, "usage_measured", False)) or (prompt_toks is not None and output_toks is not None):
        return max(0, int(prompt_toks or 0) + int(output_toks or 0)), attempts, "measured"
    estimated_attr = getattr(result, "estimated_tokens", None)
    if isinstance(estimated_attr, int) and estimated_attr > 0:
        return estimated_attr, attempts, "estimated"
    return 0, attempts, "unknown"


class BudgetLedger:
    """Thread-safe and process-safe local SQLite authority for job LLM charges."""

    def __init__(
        self,
        data_dir: Path,
        *,
        local_fallback_dir: Path | None = None,
        sqlite_version_override: tuple[int, int, int] | None = None,
        allow_wsl_9p_host: bool = False,
        busy_retries: int = DEFAULT_BUSY_RETRY_ATTEMPTS,
    ) -> None:
        self._raw_requested = os.fspath(data_dir)
        self._requested_dir = Path(data_dir).expanduser().resolve(strict=False)
        self._local_fallback_dir = (
            Path(local_fallback_dir).expanduser().resolve(strict=False) if local_fallback_dir is not None else None
        )
        major, minor, patch = sqlite3.sqlite_version_info
        self._sqlite_version = sqlite_version_override or (major, minor, patch)
        self._allow_wsl_9p_host = allow_wsl_9p_host
        self._busy_retries = max(1, int(busy_retries))
        self._lock = threading.RLock()
        self._db_dir, self._storage_location, self._fallback_reason = self._resolve_storage_dir()
        self.db_path = self._db_dir / "budget_ledger.sqlite3"
        self._wal_enabled = sqlite_supports_safe_wal(self._sqlite_version)
        self._journal_mode = "wal" if self._wal_enabled else "delete"
        self._acl_verified = False
        self._unavailable = False
        self._init_schema()

    def _resolve_storage_dir(self) -> tuple[Path, str, str]:
        if is_link_or_reparse_point(self._requested_dir):
            raise LedgerUnavailableError("El directorio destino del ledger es un enlace no permitido.")
        reason = (
            "unc_network_path"
            if self._raw_requested.startswith(("\\\\", "//"))
            else _detect_network_or_synced_reason(self._requested_dir, allow_wsl_9p_host=self._allow_wsl_9p_host)
        )
        if not reason:
            return self._requested_dir, "primary", ""

        candidates: list[Path] = []
        if self._local_fallback_dir is not None:
            candidates.append(self._local_fallback_dir)
        env_fallback = os.environ.get("NEXO_BUDGET_LEDGER_LOCAL_DIR", "").strip()
        if env_fallback:
            candidates.append(Path(env_fallback).expanduser().resolve(strict=False))
        digest = hashlib.sha256(str(self._requested_dir).encode("utf-8")).hexdigest()[:16]
        if sys.platform == "win32":
            local_app = os.environ.get("LOCALAPPDATA", "").strip()
            if local_app:
                candidates.append(Path(local_app) / "nexo" / "budget_ledger" / digest)
        else:
            candidates.append(Path("/var/tmp") / "nexo-budget-ledger" / str(os.getuid()) / digest)

        for candidate in candidates:
            if is_link_or_reparse_point(candidate):
                continue
            if _detect_network_or_synced_reason(candidate, allow_wsl_9p_host=self._allow_wsl_9p_host):
                continue
            return candidate, "local_fallback", reason
        raise LedgerUnavailableError(f"Almacenamiento de red/sincronizado sin respaldo local permitido ({reason}).")

    def _verify_storage_security(self) -> None:
        self._acl_verified = False
        try:
            dir_ok = secure_ledger_directory(self._db_dir)
            if not dir_ok:
                raise LedgerUnavailableError("No se pudo verificar la proteccion del directorio del ledger.")
            files_ok = secure_sqlite_sidecars(self.db_path)
            if not files_ok:
                raise LedgerUnavailableError("No se pudo verificar la proteccion de archivos/sidecars del ledger.")
        except LedgerUnavailableError:
            self._unavailable = True
            self._acl_verified = False
            raise
        self._unavailable = False
        self._acl_verified = True

    def status(self) -> LedgerStorageStatus:
        try:
            self._verify_storage_security()
        except LedgerUnavailableError:
            pass
        return LedgerStorageStatus(
            db_path=str(self.db_path),
            storage_location=self._storage_location,
            fallback_reason=self._fallback_reason,
            available=bool(not self._unavailable and self._acl_verified),
            wal_enabled=self._wal_enabled,
            journal_mode=self._journal_mode,
            sqlite_version=".".join(str(x) for x in self._sqlite_version),
            acl_verified=bool(self._acl_verified),
        )

    def _connect(self) -> sqlite3.Connection:
        self._verify_storage_security()
        if is_link_or_reparse_point(self.db_path):
            self._unavailable = True
            self._acl_verified = False
            raise LedgerUnavailableError("La base SQLite del ledger no puede ser un enlace.")
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout={DEFAULT_BUSY_TIMEOUT_MS}")
            target_mode = "WAL" if self._wal_enabled else "DELETE"
            row = conn.execute(f"PRAGMA journal_mode={target_mode}").fetchone()
            actual_mode = str(row[0]).lower() if row else target_mode.lower()
            if target_mode == "WAL" and actual_mode != "wal":
                conn.execute("PRAGMA journal_mode=DELETE")
                self._wal_enabled = False
                self._journal_mode = "delete"
            else:
                self._journal_mode = actual_mode
            conn.execute("PRAGMA synchronous=FULL")
            if not secure_sqlite_sidecars(self.db_path):
                raise LedgerUnavailableError("No se pudo verificar la proteccion de sidecars SQLite del ledger.")
        except BaseException:
            self._acl_verified = False
            if isinstance(sys.exc_info()[1], LedgerUnavailableError):
                self._unavailable = True
            conn.close()
            raise
        self._unavailable = False
        self._acl_verified = True
        return conn

    def _run_with_retry(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        with self._lock:
            last_exc: Exception | None = None
            for attempt in range(self._busy_retries):
                conn: sqlite3.Connection | None = None
                try:
                    conn = self._connect()
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        value = fn(conn)
                        conn.execute("COMMIT")
                    except Exception:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                    if not secure_sqlite_sidecars(self.db_path):
                        raise LedgerUnavailableError("No se pudo verificar proteccion ACL tras transaccion.")
                    self._unavailable = False
                    self._acl_verified = True
                    return value
                except LedgerUnavailableError:
                    self._unavailable = True
                    self._acl_verified = False
                    raise
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if "full" in msg or "nospace" in msg or "enospc" in msg:
                        raise BudgetLedgerDiskFullError("Disco lleno al persistir contabilidad del job.") from exc
                    if "locked" in msg or "busy" in msg:
                        last_exc = exc
                        time.sleep(min(0.05 * (attempt + 1), 0.25))
                        continue
                    raise BudgetLedgerError(redact_sensitive_text(str(exc), 400)) from exc
                except sqlite3.DatabaseError as exc:
                    msg = str(exc).lower()
                    if "full" in msg or "nospace" in msg:
                        raise BudgetLedgerDiskFullError("Disco lleno al persistir contabilidad del job.") from exc
                    raise BudgetLedgerError(redact_sensitive_text(str(exc), 400)) from exc
                finally:
                    if conn is not None:
                        conn.close()
            raise BudgetLedgerBusyError("Base de contabilidad bloqueada tras reintentos acotados.") from last_exc

    def _init_schema(self) -> None:
        def _apply(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ledger_ops (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    op_id TEXT NOT NULL,
                    content_digest TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    component TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    delta_tokens INTEGER NOT NULL,
                    attempts INTEGER NOT NULL,
                    budget_limit INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(job_id, op_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ledger_conflicts (
                    conflict_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    op_id TEXT NOT NULL,
                    expected_digest TEXT NOT NULL,
                    received_digest TEXT NOT NULL,
                    component TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    delta_tokens INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS job_projections (
                    job_id TEXT PRIMARY KEY,
                    cursor_seq INTEGER NOT NULL,
                    version INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    measured_tokens INTEGER NOT NULL,
                    estimated_tokens INTEGER NOT NULL,
                    unknown_tokens INTEGER NOT NULL,
                    unknown_count INTEGER NOT NULL,
                    budget_limit INTEGER NOT NULL,
                    legacy_migrated_version TEXT NOT NULL,
                    legacy_migration_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

        self._run_with_retry(_apply)

    def _projection_from_db(
        self, conn: sqlite3.Connection, job_id: str, *, duplicate: bool = False
    ) -> BudgetProjection:
        row = conn.execute("SELECT * FROM job_projections WHERE job_id = ?", (job_id,)).fetchone()
        stats = conn.execute(
            "SELECT COUNT(*) AS cnt, MAX(seq) AS max_seq FROM ledger_ops WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        last_row = conn.execute(
            "SELECT op_id, origin FROM ledger_ops WHERE job_id = ? ORDER BY seq DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        entry_count = int(stats["cnt"]) if stats is not None else 0
        last_op_id = str(last_row["op_id"]) if last_row is not None else ""
        last_origin = str(last_row["origin"]) if last_row is not None else "unknown"
        if row is None:
            return BudgetProjection(
                job_id=job_id,
                cursor_seq=0,
                version=0,
                total_tokens=0,
                measured_tokens=0,
                estimated_tokens=0,
                unknown_tokens=0,
                unknown_count=0,
                budget_limit=0,
                legacy_migrated_version="",
                legacy_migration_id="",
                entry_count=entry_count,
                last_op_id=last_op_id,
                origin=last_origin,
                duplicate=duplicate,
                storage_location=self._storage_location,
                fallback_reason=self._fallback_reason,
                journal_mode=self._journal_mode,
                sqlite_version=".".join(str(x) for x in self._sqlite_version),
            )
        return BudgetProjection(
            job_id=job_id,
            cursor_seq=int(row["cursor_seq"]),
            version=int(row["version"]),
            total_tokens=int(row["total_tokens"]),
            measured_tokens=int(row["measured_tokens"]),
            estimated_tokens=int(row["estimated_tokens"]),
            unknown_tokens=int(row["unknown_tokens"]),
            unknown_count=int(row["unknown_count"]),
            budget_limit=int(row["budget_limit"]),
            legacy_migrated_version=str(row["legacy_migrated_version"]),
            legacy_migration_id=str(row["legacy_migration_id"]),
            entry_count=entry_count,
            last_op_id=last_op_id,
            origin=last_origin,
            duplicate=duplicate,
            storage_location=self._storage_location,
            fallback_reason=self._fallback_reason,
            journal_mode=self._journal_mode,
            sqlite_version=".".join(str(x) for x in self._sqlite_version),
        )

    def _rebuild_job_projection(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        *,
        budget_limit: int | None = None,
        legacy_version: str | None = None,
        legacy_id: str | None = None,
    ) -> BudgetProjection:
        rows = conn.execute(
            "SELECT seq, op_id, origin, delta_tokens, budget_limit FROM ledger_ops WHERE job_id = ? ORDER BY seq ASC",
            (job_id,),
        ).fetchall()
        existing = conn.execute("SELECT * FROM job_projections WHERE job_id = ?", (job_id,)).fetchone()
        measured = sum(int(r["delta_tokens"]) for r in rows if r["origin"] == "measured")
        estimated = sum(int(r["delta_tokens"]) for r in rows if r["origin"] == "estimated")
        unknown_toks = sum(int(r["delta_tokens"]) for r in rows if r["origin"] == "unknown")
        unknown_cnt = sum(1 for r in rows if r["origin"] == "unknown")
        total = measured + estimated + unknown_toks
        cursor_seq = max((int(r["seq"]) for r in rows), default=0)
        resolved_limit = max(
            int(budget_limit or 0),
            max((int(r["budget_limit"]) for r in rows), default=0),
            int(existing["budget_limit"]) if existing is not None else 0,
        )
        next_version = (int(existing["version"]) + 1) if existing is not None else 1
        mig_ver = (
            legacy_version
            if legacy_version is not None
            else (str(existing["legacy_migrated_version"]) if existing else "")
        )
        mig_id = legacy_id if legacy_id is not None else (str(existing["legacy_migration_id"]) if existing else "")
        conn.execute(
            """
            INSERT INTO job_projections (
                job_id, cursor_seq, version, total_tokens, measured_tokens,
                estimated_tokens, unknown_tokens, unknown_count, budget_limit,
                legacy_migrated_version, legacy_migration_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                cursor_seq = excluded.cursor_seq,
                version = excluded.version,
                total_tokens = excluded.total_tokens,
                measured_tokens = excluded.measured_tokens,
                estimated_tokens = excluded.estimated_tokens,
                unknown_tokens = excluded.unknown_tokens,
                unknown_count = excluded.unknown_count,
                budget_limit = excluded.budget_limit,
                legacy_migrated_version = excluded.legacy_migrated_version,
                legacy_migration_id = excluded.legacy_migration_id,
                updated_at = excluded.updated_at
            """,
            (
                job_id,
                cursor_seq,
                next_version,
                total,
                measured,
                estimated,
                unknown_toks,
                unknown_cnt,
                resolved_limit,
                mig_ver,
                mig_id,
                _utc_now(),
            ),
        )
        return self._projection_from_db(conn, job_id)

    def record_usage(
        self,
        job_id: str,
        op_id: str,
        *,
        component: str,
        delta_tokens: int,
        attempts: int = 1,
        budget_limit: int = 0,
        origin: str = "unknown",
        kind: str = "usage",
        metadata: Mapping[str, object] | None = None,
    ) -> BudgetProjection:
        clean_job = str(job_id).strip()
        clean_op = str(op_id).strip()
        clean_comp = redact_sensitive_text(str(component or "").strip(), 120) or "unknown"
        clean_origin = str(origin or "").strip().lower()
        if not clean_job or not clean_op:
            raise ValueError("job_id y op_id son obligatorios en el ledger.")
        if clean_origin not in VALID_USAGE_ORIGINS:
            raise ValueError(f"Origen de consumo invalido: {origin!r}")
        safe_tokens = 0 if clean_origin == "unknown" and int(delta_tokens or 0) <= 0 else max(0, int(delta_tokens or 0))
        safe_attempts = max(1, int(attempts or 1))
        safe_limit = max(0, int(budget_limit or 0))
        meta_obj = {str(k): v for k, v in (metadata or {}).items()}
        digest = _canonical_digest(
            {
                "kind": kind,
                "component": clean_comp,
                "origin": clean_origin,
                "delta_tokens": safe_tokens,
                "attempts": safe_attempts,
                "budget_limit": safe_limit,
                "metadata": meta_obj,
            }
        )

        conflict_error: BudgetOpConflictError | None = None

        def _tx(conn: sqlite3.Connection) -> BudgetProjection:
            nonlocal conflict_error
            existing = conn.execute(
                "SELECT content_digest FROM ledger_ops WHERE job_id = ? AND op_id = ?",
                (clean_job, clean_op),
            ).fetchone()
            if existing is not None:
                if str(existing["content_digest"]) == digest:
                    return self._projection_from_db(conn, clean_job, duplicate=True)
                conn.execute(
                    """
                    INSERT INTO ledger_conflicts (
                        job_id, op_id, expected_digest, received_digest,
                        component, origin, delta_tokens, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_job,
                        clean_op,
                        str(existing["content_digest"]),
                        digest,
                        clean_comp,
                        clean_origin,
                        safe_tokens,
                        _utc_now(),
                    ),
                )
                conflict_error = BudgetOpConflictError(
                    f"Conflicto de identidad op_id '{clean_op}' en job '{clean_job}': contenido distinto."
                )
                return self._projection_from_db(conn, clean_job)
            conn.execute(
                """
                INSERT INTO ledger_ops (
                    job_id, op_id, content_digest, kind, component, origin,
                    delta_tokens, attempts, budget_limit, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_job,
                    clean_op,
                    digest,
                    kind,
                    clean_comp,
                    clean_origin,
                    safe_tokens,
                    safe_attempts,
                    safe_limit,
                    json.dumps(meta_obj, sort_keys=True, ensure_ascii=False, default=str),
                    _utc_now(),
                ),
            )
            return self._rebuild_job_projection(conn, clean_job, budget_limit=safe_limit)

        projection = self._run_with_retry(_tx)
        if conflict_error is not None:
            raise conflict_error
        return projection

    def import_legacy_if_needed(
        self,
        job_id: str,
        legacy_usage: Mapping[str, object] | None,
        *,
        migration_version: str = "v1",
        budget_limit: int = 0,
    ) -> BudgetProjection:
        clean_job = str(job_id).strip()
        if not clean_job:
            raise ValueError("job_id requerido para migracion legacy.")
        usage = legacy_usage if isinstance(legacy_usage, Mapping) else {}
        mig_id = f"legacy_import:{migration_version}:{clean_job}"
        legacy_tokens = max(0, _legacy_integer(usage.get("estimated_tokens")))
        raw_origin = str(usage.get("origin", "") or "").strip().lower()
        origin = raw_origin if raw_origin in VALID_USAGE_ORIGINS else ("estimated" if legacy_tokens > 0 else "unknown")
        raw_entries = usage.get("entries")
        entries_list = list(raw_entries) if isinstance(raw_entries, list) else []
        ledger_version = usage.get("ledger_version")
        from_ledger = type(ledger_version) is int and ledger_version > 0

        def _tx(conn: sqlite3.Connection) -> BudgetProjection:
            existing_proj = conn.execute(
                "SELECT legacy_migrated_version FROM job_projections WHERE job_id = ?",
                (clean_job,),
            ).fetchone()
            if existing_proj is not None and (from_ledger or str(existing_proj["legacy_migrated_version"])):
                return self._projection_from_db(conn, clean_job, duplicate=True)
            if not usage or (legacy_tokens == 0 and not entries_list):
                return self._projection_from_db(conn, clean_job)

            existing_op = conn.execute(
                "SELECT content_digest FROM ledger_ops WHERE job_id = ? AND op_id = ?",
                (clean_job, mig_id),
            ).fetchone()
            if existing_op is not None:
                return self._projection_from_db(conn, clean_job, duplicate=True)

            legacy_limit = max(int(budget_limit or 0), _legacy_integer(usage.get("budget_limit")))
            if entries_list:
                entry_sum = sum(
                    max(0, int(item.get("estimated_tokens", 0) or 0))
                    for item in entries_list
                    if isinstance(item, Mapping)
                )
                remainder = max(0, legacy_tokens - entry_sum)
                for idx, item in enumerate(entries_list):
                    if not isinstance(item, Mapping):
                        continue
                    item_tok = max(0, int(item.get("estimated_tokens", 0) or 0))
                    item_origin = str(item.get("origin", "") or "").strip().lower()
                    if item_origin not in VALID_USAGE_ORIGINS:
                        item_origin = "estimated" if item_tok > 0 else "unknown"
                    op_key = f"{mig_id}:entry:{idx}"
                    meta = {"legacy_migration_version": migration_version, "legacy_migration_id": mig_id}
                    digest = _canonical_digest({"legacy": item_tok, "idx": idx, "origin": item_origin, "meta": meta})
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO ledger_ops (
                            job_id, op_id, content_digest, kind, component, origin,
                            delta_tokens, attempts, budget_limit, metadata_json, created_at
                        ) VALUES (?, ?, ?, 'legacy_import', ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean_job,
                            op_key,
                            digest,
                            redact_sensitive_text(str(item.get("component", "legacy") or "legacy"), 120),
                            item_origin,
                            item_tok,
                            max(1, int(item.get("attempts", 1) or 1)),
                            legacy_limit,
                            json.dumps(meta, sort_keys=True),
                            _utc_now(),
                        ),
                    )
                if remainder > 0:
                    meta = {"legacy_migration_version": migration_version, "legacy_migration_id": mig_id}
                    digest = _canonical_digest({"legacy_remainder": remainder, "meta": meta})
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO ledger_ops (
                            job_id, op_id, content_digest, kind, component, origin,
                            delta_tokens, attempts, budget_limit, metadata_json, created_at
                        ) VALUES (?, ?, ?, 'legacy_import', 'legacy_prior_balance', ?, ?, 1, ?, ?, ?)
                        """,
                        (clean_job, mig_id, digest, origin, remainder, legacy_limit, json.dumps(meta), _utc_now()),
                    )
            else:
                meta = {"legacy_migration_version": migration_version, "legacy_migration_id": mig_id}
                digest = _canonical_digest({"legacy_total": legacy_tokens, "origin": origin, "meta": meta})
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ledger_ops (
                        job_id, op_id, content_digest, kind, component, origin,
                        delta_tokens, attempts, budget_limit, metadata_json, created_at
                    ) VALUES (?, ?, ?, 'legacy_import', 'legacy_prior_balance', ?, ?, 1, ?, ?, ?)
                    """,
                    (clean_job, mig_id, digest, origin, legacy_tokens, legacy_limit, json.dumps(meta), _utc_now()),
                )
            return self._rebuild_job_projection(
                conn, clean_job, budget_limit=legacy_limit, legacy_version=migration_version, legacy_id=mig_id
            )

        return self._run_with_retry(_tx)

    def get_projection(self, job_id: str) -> BudgetProjection:
        return self._run_with_retry(lambda conn: self._projection_from_db(conn, str(job_id).strip()))

    def list_entries(self, job_id: str, *, limit: int | None = None) -> list[dict[str, object]]:
        clean_job = str(job_id).strip()

        def _tx(conn: sqlite3.Connection) -> list[dict[str, object]]:
            if limit is None:
                rows = conn.execute(
                    "SELECT seq, op_id, kind, component, origin, delta_tokens, attempts, budget_limit, created_at "
                    "FROM ledger_ops WHERE job_id = ? ORDER BY seq ASC",
                    (clean_job,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT seq, op_id, kind, component, origin, delta_tokens, attempts, budget_limit, created_at "
                    "FROM (SELECT * FROM ledger_ops WHERE job_id = ? ORDER BY seq DESC LIMIT ?) ORDER BY seq ASC",
                    (clean_job, max(0, int(limit))),
                ).fetchall()
            return [
                {
                    "seq": int(row["seq"]),
                    "op_id": str(row["op_id"]),
                    "kind": str(row["kind"]),
                    "component": str(row["component"]),
                    "origin": str(row["origin"]),
                    "estimated_tokens": int(row["delta_tokens"]),
                    "attempts": int(row["attempts"]),
                    "budget_limit": int(row["budget_limit"]),
                    "created_at": str(row["created_at"]),
                }
                for row in rows
            ]

        return self._run_with_retry(_tx)

    def list_conflicts(self, job_id: str) -> list[dict[str, object]]:
        clean_job = str(job_id).strip()

        def _tx(conn: sqlite3.Connection) -> list[dict[str, object]]:
            rows = conn.execute(
                "SELECT conflict_id, op_id, expected_digest, received_digest, component, origin, delta_tokens, created_at "
                "FROM ledger_conflicts WHERE job_id = ? ORDER BY conflict_id ASC",
                (clean_job,),
            ).fetchall()
            return [dict(row) for row in rows]

        return self._run_with_retry(_tx)

    def artifact_projection(
        self,
        job_id: str,
        *,
        max_view_entries: int = DEFAULT_VIEW_ENTRIES_LIMIT,
    ) -> dict[str, object]:
        def _tx(conn: sqlite3.Connection) -> tuple[BudgetProjection, list[dict[str, object]], dict[str, int]]:
            proj = self._projection_from_db(conn, str(job_id).strip())
            rows = conn.execute(
                "SELECT seq, op_id, kind, component, origin, delta_tokens, attempts, budget_limit, created_at "
                "FROM ledger_ops WHERE job_id = ? ORDER BY seq ASC",
                (str(job_id).strip(),),
            ).fetchall()
            comp_totals: dict[str, int] = {}
            entries: list[dict[str, object]] = []
            for row in rows:
                comp = str(row["component"])
                tok = int(row["delta_tokens"])
                comp_totals[comp] = comp_totals.get(comp, 0) + tok
                entries.append(
                    {
                        "seq": int(row["seq"]),
                        "op_id": str(row["op_id"]),
                        "component": comp,
                        "origin": str(row["origin"]),
                        "estimated_tokens": tok,
                        "attempts": int(row["attempts"]),
                    }
                )
            return proj, entries, comp_totals

        proj, all_entries, comp_totals = self._run_with_retry(_tx)
        view_entries = all_entries[-max(1, int(max_view_entries)) :]
        return {
            "estimated_tokens": proj.total_tokens,
            "total_tokens": proj.total_tokens,
            "measured_tokens": proj.measured_tokens,
            "estimated_only_tokens": proj.estimated_tokens,
            "unknown_tokens": proj.unknown_tokens,
            "unknown_count": proj.unknown_count,
            "origin": proj.origin,
            "origin_breakdown": {
                "measured": proj.measured_tokens,
                "estimated": proj.estimated_tokens,
                "unknown": proj.unknown_tokens,
                "unknown_count": proj.unknown_count,
            },
            "budget_limit": proj.budget_limit,
            "cursor_seq": proj.cursor_seq,
            "ledger_version": proj.version,
            "legacy_migrated_version": proj.legacy_migrated_version,
            "legacy_migration_id": proj.legacy_migration_id,
            "total_entries": len(all_entries),
            "history_truncated": len(all_entries) > len(view_entries),
            "component_totals": comp_totals,
            "storage_location": proj.storage_location,
            "fallback_reason": proj.fallback_reason,
            "journal_mode": proj.journal_mode,
            "sqlite_version": proj.sqlite_version,
            "last_op_id": proj.last_op_id,
            "entries": view_entries,
        }

    def checkpoint(self, mode: str = "TRUNCATE") -> dict[str, object]:
        clean_mode = str(mode or "TRUNCATE").strip().upper()
        if clean_mode not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
            raise ValueError(f"Modo de checkpoint invalido: {mode!r}")

        with self._lock:
            conn = self._connect()
            try:
                if self._journal_mode != "wal":
                    return {"journal_mode": self._journal_mode, "busy": 0, "log": 0, "checkpointed": 0}
                row = conn.execute(f"PRAGMA wal_checkpoint({clean_mode})").fetchone()
                if not secure_sqlite_sidecars(self.db_path):
                    self._unavailable = True
                    self._acl_verified = False
                    raise LedgerUnavailableError("No se pudo verificar proteccion ACL tras checkpoint.")
                self._unavailable = False
                self._acl_verified = True
                return {
                    "journal_mode": self._journal_mode,
                    "busy": int(row[0]) if row else 0,
                    "log": int(row[1]) if row else 0,
                    "checkpointed": int(row[2]) if row else 0,
                }
            finally:
                conn.close()

    def backup_to(self, destination: Path) -> dict[str, object]:
        dest = Path(destination).expanduser().resolve(strict=False)
        if is_link_or_reparse_point(dest) or is_link_or_reparse_point(dest.parent):
            raise LedgerUnavailableError("El destino de respaldo no puede ser un enlace simbolico.")
        with self._lock:
            self._verify_storage_security()
            if not secure_ledger_directory(dest.parent):
                raise LedgerUnavailableError("No se pudo asegurar el directorio de respaldo.")
            if dest.exists() and not secure_ledger_file(dest):
                raise LedgerUnavailableError("No se pudo asegurar el archivo destino de respaldo.")
            tmp_dest = dest.parent / f".backup-{os.getpid()}-{uuid4().hex[:8]}.sqlite3"
            src = self._connect()
            dst: sqlite3.Connection | None = None
            try:
                dst = sqlite3.connect(str(tmp_dest), timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0)
                src.backup(dst)
                check = dst.execute("PRAGMA integrity_check").fetchone()
                if not check or str(check[0]).lower() != "ok":
                    raise BudgetLedgerError("Respaldo SQLite no supero integrity_check.")
                dst.close()
                dst = None
                for suffix in ("-wal", "-shm", "-journal"):
                    Path(f"{tmp_dest}{suffix}").unlink(missing_ok=True)
                if not secure_ledger_file(tmp_dest):
                    raise LedgerUnavailableError("No se pudo asegurar el archivo de respaldo.")
                os.replace(tmp_dest, dest)
                if not secure_ledger_file(dest):
                    raise LedgerUnavailableError("No se pudo verificar el archivo de respaldo.")
            except Exception:
                if dst is not None:
                    dst.close()
                for suffix in ("", "-wal", "-shm", "-journal"):
                    Path(f"{tmp_dest}{suffix}").unlink(missing_ok=True)
                raise
            finally:
                src.close()
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            return {"path": str(dest), "sha256": digest, "bytes": dest.stat().st_size, "integrity": "ok"}

    def restore_from_backup(self, backup_path: Path) -> dict[str, object]:
        src_path = Path(backup_path).expanduser().resolve(strict=False)
        if is_link_or_reparse_point(src_path) or is_link_or_reparse_point(src_path.parent) or not src_path.is_file():
            raise LedgerUnavailableError("El respaldo SQLite no existe o es un enlace no permitido.")
        with self._lock:
            self._verify_storage_security()
            src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
            tmp_restore = self._db_dir / f".restore-{os.getpid()}-{uuid4().hex[:8]}.sqlite3"
            try:
                check = src.execute("PRAGMA integrity_check").fetchone()
                if not check or str(check[0]).lower() != "ok":
                    raise BudgetLedgerError("El archivo de respaldo esta corrupto.")
                if not secure_ledger_directory(self._db_dir):
                    raise LedgerUnavailableError("No se pudo asegurar el directorio para restaurar respaldo.")
                tmp_restore.unlink(missing_ok=True)
                dst = sqlite3.connect(str(tmp_restore), timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0, isolation_level=None)
                try:
                    src.backup(dst)
                    dst_check = dst.execute("PRAGMA integrity_check").fetchone()
                    if not dst_check or str(dst_check[0]).lower() != "ok":
                        raise BudgetLedgerError("Fallo verificacion tras restaurar el respaldo.")
                finally:
                    dst.close()
                for suffix in ("-wal", "-shm", "-journal"):
                    sidecar_tmp = Path(f"{tmp_restore}{suffix}")
                    sidecar_tmp.unlink(missing_ok=True)
                    target_sidecar = Path(f"{self.db_path}{suffix}")
                    if is_link_or_reparse_point(target_sidecar):
                        raise LedgerUnavailableError("Un archivo auxiliar SQLite destino es un enlace no permitido.")
                if not secure_ledger_file(tmp_restore):
                    raise LedgerUnavailableError("No se pudo asegurar la copia temporal restaurada.")
                for suffix in ("-wal", "-shm", "-journal"):
                    Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
                os.replace(tmp_restore, self.db_path)
            except Exception:
                tmp_restore.unlink(missing_ok=True)
                raise
            finally:
                src.close()
            self._verify_storage_security()
            return {"restored_from": str(src_path), "db_path": str(self.db_path), "integrity": "ok"}
