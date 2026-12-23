from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path

from nexo.storage import atomic_write_text, harden_directory

_KEYRING_ACCESS_AUTHORIZED: ContextVar[bool] = ContextVar("_nexo_keyring_access_authorized", default=False)


def keyring_probe_allowed(
    *,
    privacy_mode: str | None = None,
    decision_authorized: bool | None = None,
) -> bool:
    """Return True only when OS keyring/Secret Service IPC probing is permitted."""
    if os.getenv("NEXO_DISABLE_KEYRING", "").strip():
        return False
    from nexo.egress_policy import is_privacy_strict

    if is_privacy_strict(privacy_mode=privacy_mode):
        return False
    if decision_authorized is False:
        return False
    return True


@contextmanager
def authorize_keyring_access() -> Iterator[None]:
    """Explicitly mark a credential-management call as user-authorized to use keyring."""
    token = _KEYRING_ACCESS_AUTHORIZED.set(True)
    try:
        yield
    finally:
        _KEYRING_ACCESS_AUTHORIZED.reset(token)


_STORE_VERSION = 1
_ENTROPY_PREFIX = b"nexo-credential-store:"
# Nombre de servicio bajo el que el backend keyring registra cada credencial
# en el almacen de claves del sistema (Secret Service, macOS Keychain).
_KEYRING_SERVICE = "nexo-agent"
# Allowed credential names follow env-var conventions so the same name can be
# referenced from `api_key_env` in models.yaml without translation.
CREDENTIAL_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")

# Commands whose trailing argument is secret material and must never reach
# logs, memory or traces verbatim. The match is NOT anchored to the start of
# the input: a credential command embedded mid-string (e.g. "por favor corre
# /keys set NAME <secreto>") must be scrubbed too, not only when it leads the
# line. The value is captured as a single whitespace-delimited token (\S+);
# validate_credential_value already forbids whitespace inside a credential, so
# masking only that token redacts the secret without over-masking trailing
# legitimate words on the same line.
_KEYS_COMMAND_RE = re.compile(
    r"(?i)(/keys\s+(?:set|add|edit|update)\s+\S+\s+)(\S+)",
)


def default_credentials_path() -> Path:
    override = os.getenv("NEXO_CREDENTIALS_FILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    appdata = os.getenv("APPDATA", "").strip()
    if appdata:
        return (Path(appdata) / "Nexo" / "credentials.json").resolve()
    return (Path.home() / ".config" / "nexo" / "credentials.json").resolve()


def mask_secret(value: object) -> str:
    """Render a secret for display. Never reveals more than 6 characters."""
    rendered = str(value or "")
    if not rendered:
        return "(vacia)"
    if len(rendered) < 12:
        return "****"
    return f"{rendered[:2]}...{rendered[-4:]} ({len(rendered)} chars)"


def validate_credential_name(name: str) -> str:
    """Return '' if valid, else a human-readable reason."""
    candidate = str(name or "").strip()
    if not candidate:
        return "nombre vacio"
    if not CREDENTIAL_NAME_RE.match(candidate):
        return "nombre invalido: usa formato de variable de entorno (mayusculas, digitos y _, ej. OPENAI_API_KEY)"
    return ""


def validate_credential_value(value: str) -> str:
    """Return '' if the raw value looks like a usable API key, else a reason.

    The reason must never echo the value itself.
    """
    if not value:
        return "credencial vacia"
    if value != value.strip():
        return "la credencial tiene espacios al inicio o final"
    if any(ch in value for ch in ("\n", "\r", "\t", " ")):
        return "la credencial contiene espacios o saltos de linea"
    if len(value) < 8:
        return "credencial demasiado corta (minimo 8 caracteres)"
    if len(value) > 512:
        return "credencial demasiado larga (maximo 512 caracteres)"
    if not all(32 < ord(ch) < 127 for ch in value):
        return "la credencial contiene caracteres no imprimibles"
    return ""


def scrub_secret_arguments(text: str) -> str:
    """Mask the secret argument of credential commands before logging."""
    return _KEYS_COMMAND_RE.sub(lambda m: m.group(1) + "[REDACTED]", str(text or ""))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class CredentialBackendError(RuntimeError):
    """Raised when a storage backend cannot protect or recover a secret."""


class CredentialStoreCorruptError(ValueError):
    """Raised when a mutating operation would overwrite a corrupt store."""


class _DpapiBackend:
    """Per-user encryption via Windows DPAPI (no extra dependencies)."""

    name = "dpapi"

    @staticmethod
    def available() -> bool:
        return sys.platform == "win32"

    def protect(self, credential_name: str, value: str) -> str:
        blob = self._crypt(value.encode("utf-8"), credential_name, encrypt=True)
        return base64.b64encode(blob).decode("ascii")

    def unprotect(self, credential_name: str, payload: str) -> str:
        blob = base64.b64decode(payload.encode("ascii"))
        return self._crypt(blob, credential_name, encrypt=False).decode("utf-8")

    @staticmethod
    def _crypt(data: bytes, credential_name: str, *, encrypt: bool) -> bytes:
        import ctypes
        import ctypes.wintypes as wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        def _to_blob(raw: bytes) -> DATA_BLOB:
            buffer = ctypes.create_string_buffer(raw, len(raw))
            return DATA_BLOB(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

        entropy_raw = _ENTROPY_PREFIX + credential_name.encode("utf-8")
        blob_in = _to_blob(data)
        entropy = _to_blob(entropy_raw)
        blob_out = DATA_BLOB()
        crypt32 = ctypes.windll.crypt32  # pyright: ignore[reportAttributeAccessIssue]  # windll: solo Windows (DPAPI)
        CRYPTPROTECT_UI_FORBIDDEN = 0x01
        func = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
        ok = func(
            ctypes.byref(blob_in),
            None,
            ctypes.byref(entropy),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise CredentialBackendError("DPAPI no pudo proteger/recuperar la credencial (cuenta de usuario distinta?)")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)  # pyright: ignore[reportAttributeAccessIssue]  # windll: solo Windows (DPAPI)

    def discard(self, credential_name: str) -> None:
        """No external material to clean up: the blob lives in the JSON entry."""
        del credential_name


class _KeyringBackend:
    """OS keychain via the optional ``keyring`` package (Linux/macOS).

    Import-guarded: when ``keyring`` is missing or has no usable backend
    (e.g. no Secret Service daemon), the store degrades to the file fallback.
    The secret lives in the system keychain; the JSON entry only keeps a
    marker payload plus metadata. ``NEXO_DISABLE_KEYRING`` opts out.
    """

    name = "keyring"

    @staticmethod
    def available() -> bool:
        if not keyring_probe_allowed():
            return False
        try:
            import keyring
        except Exception:
            return False
        try:
            backend = keyring.get_keyring()
        except Exception:
            return False
        module = type(backend).__module__
        return "fail" not in module and "null" not in module

    def protect(self, credential_name: str, value: str) -> str:
        try:
            import keyring

            keyring.set_password(_KEYRING_SERVICE, credential_name, value)
        except Exception as exc:
            raise CredentialBackendError(
                f"el keyring del sistema no pudo guardar la credencial ({exc.__class__.__name__})"
            ) from exc
        return "keyring"

    def unprotect(self, credential_name: str, payload: str) -> str:
        del payload
        try:
            import keyring

            value = keyring.get_password(_KEYRING_SERVICE, credential_name)
        except Exception as exc:
            raise CredentialBackendError(
                f"el keyring del sistema no pudo recuperar la credencial ({exc.__class__.__name__})"
            ) from exc
        if value is None:
            raise CredentialBackendError("credencial ausente en el keyring del sistema")
        return str(value)

    def discard(self, credential_name: str) -> None:
        try:
            import keyring
        except Exception as exc:
            raise CredentialBackendError(
                f"el keyring del sistema no esta disponible para borrar la credencial ({exc.__class__.__name__})"
            ) from exc
        absent_error = getattr(getattr(keyring, "errors", None), "PasswordDeleteError", None)
        try:
            keyring.delete_password(_KEYRING_SERVICE, credential_name)
        except Exception as exc:
            if isinstance(absent_error, type) and isinstance(exc, absent_error):
                return  # ya no estaba en el keyring: no queda nada que borrar
            raise CredentialBackendError(
                f"el keyring del sistema no pudo borrar la credencial ({exc.__class__.__name__})"
            ) from exc


class _FileBackend:
    """Fallback when no OS-backed protection exists.

    Values are base64-encoded (not encrypted) in a file restricted to the
    current user. The store reports this backend explicitly so the UI can
    warn the user instead of failing silently.
    """

    name = "file"

    @staticmethod
    def available() -> bool:
        return True

    def protect(self, credential_name: str, value: str) -> str:
        del credential_name
        return base64.b64encode(value.encode("utf-8")).decode("ascii")

    def unprotect(self, credential_name: str, payload: str) -> str:
        del credential_name
        return base64.b64decode(payload.encode("ascii")).decode("utf-8")

    def discard(self, credential_name: str) -> None:
        del credential_name


# Registry keyed by the persisted ``storage`` field: each entry remembers the
# backend that wrote it, so reads keep working after the active backend changes.
_BACKENDS: dict[str, type] = {
    _DpapiBackend.name: _DpapiBackend,
    _KeyringBackend.name: _KeyringBackend,
    _FileBackend.name: _FileBackend,
}


# NX-13 / GAP-NEXO-018: el fallback en archivo guarda base64 REVERSIBLE. Sin un
# backend cifrado por el SO (DPAPI/keyring), escribir credenciales nuevas exige
# opt-in explicito; la LECTURA de entradas ya escritas sigue funcionando (el
# backend por entrada vive en el campo ``storage``), asi que instalaciones
# existentes no pierden acceso.
NEXO_ALLOW_FILE_CREDENTIALS_ENV = "NEXO_ALLOW_FILE_CREDENTIALS"


def _file_fallback_allowed() -> bool:
    raw = os.getenv(NEXO_ALLOW_FILE_CREDENTIALS_ENV, "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _select_backend(*, decision_authorized: bool | None = None) -> _DpapiBackend | _KeyringBackend | _FileBackend:
    if _DpapiBackend.available():
        return _DpapiBackend()
    if keyring_probe_allowed(decision_authorized=decision_authorized) and _KeyringBackend.available():
        return _KeyringBackend()
    return _FileBackend()


@dataclass(frozen=True)
class CredentialInfo:
    """Metadata safe to display or persist. Contains no secret material."""

    name: str
    hint: str
    length: int
    storage: str
    created_at: str
    updated_at: str
    env_override_active: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "hint": self.hint,
            "length": self.length,
            "storage": self.storage,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "env_override_active": self.env_override_active,
        }


class CredentialStore:
    """Centralized secure storage for cloud API keys.

    Contract:
    - secrets never appear in ``describe()``/``list_names()`` output;
    - environment variables always take precedence over stored values, so
      existing env-based workflows keep working unchanged;
    - DPAPI (per-user) on Windows, restricted file fallback elsewhere.
    """

    def __init__(self, file_path: Path | None = None, *, authorized_keyring: bool | None = None) -> None:
        self.file_path = (file_path or default_credentials_path()).resolve()
        self._authorized_keyring = authorized_keyring

    @property
    def keyring_allowed(self) -> bool:
        effective = True if _KEYRING_ACCESS_AUTHORIZED.get() else self._authorized_keyring
        return keyring_probe_allowed(decision_authorized=effective)

    @cached_property
    def _backend(self) -> _DpapiBackend | _KeyringBackend | _FileBackend:
        # Consultar una credencial inexistente o bajo privacy_strict no contacta al llavero IPC del sistema.
        effective = True if _KEYRING_ACCESS_AUTHORIZED.get() else self._authorized_keyring
        return _select_backend(decision_authorized=effective)

    @property
    def backend_name(self) -> str:
        return self._backend.name

    @property
    def backend_is_secure(self) -> bool:
        return self._backend.name != "file"

    def list_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._load().keys()))

    def describe(self) -> tuple[CredentialInfo, ...]:
        infos = []
        for name, entry in sorted(self._load().items()):
            infos.append(
                CredentialInfo(
                    name=name,
                    hint=str(entry.get("hint", "****")),
                    length=int(entry.get("length", 0) or 0),
                    storage=str(entry.get("storage") or _FileBackend.name),
                    created_at=str(entry.get("created_at", "")),
                    updated_at=str(entry.get("updated_at", "")),
                    env_override_active=bool(os.getenv(name, "").strip()),
                )
            )
        return tuple(infos)

    def has(self, name: str) -> bool:
        return str(name or "").strip() in self._load()

    def set(self, name: str, value: str) -> CredentialInfo:
        """Validate and store a credential. Raises ValueError with a safe message."""
        clean_name = str(name or "").strip()
        name_issue = validate_credential_name(clean_name)
        if name_issue:
            raise ValueError(name_issue)
        value_issue = validate_credential_value(value)
        if value_issue:
            raise ValueError(value_issue)
        if self._backend.name == _FileBackend.name and not _file_fallback_allowed():
            raise ValueError(
                "sin DPAPI/keyring disponible, el fallback en archivo guardaria la "
                "credencial en base64 REVERSIBLE (no cifrado). Para aceptarlo "
                f"explicitamente exporta {NEXO_ALLOW_FILE_CREDENTIALS_ENV}=1, o instala "
                "un backend seguro: pip install -e .[keyring]"
            )
        entries = self._load_for_update()
        previous = entries.get(clean_name)
        now = _now()
        entries[clean_name] = {
            "storage": self._backend.name,
            "payload": self._backend.protect(clean_name, value),
            "hint": mask_secret(value),
            "length": len(value),
            "created_at": str(previous.get("created_at", now)) if previous else now,
            "updated_at": now,
        }
        self._save(entries)
        if previous is not None:
            previous_storage = str(previous.get("storage", ""))
            if previous_storage and previous_storage != self._backend.name:
                self._discard_external(previous_storage, clean_name)
        return self.describe_one(clean_name)

    def get(self, name: str, *, authorized_keyring: bool | None = None) -> str:
        """Return the raw secret, or '' if absent or unrecoverable.

        Callers must never log or display the returned value.
        """
        entry = self._load().get(str(name or "").strip())
        if not entry:
            return ""
        # Entradas previas a la version con campo storage se escribieron con
        # el fallback de archivo.
        storage = str(entry.get("storage", "")) or _FileBackend.name
        if storage == _KeyringBackend.name:
            allowed = (
                self.keyring_allowed
                if authorized_keyring is None
                else keyring_probe_allowed(decision_authorized=authorized_keyring)
            )
            if not allowed:
                return ""
        payload = str(entry.get("payload", ""))
        if not payload:
            return ""
        backend_cls = _BACKENDS.get(storage)
        if backend_cls is None or not backend_cls.available():
            return ""
        try:
            return backend_cls().unprotect(str(name).strip(), payload)
        except (CredentialBackendError, ValueError, OSError):
            return ""

    def delete(self, name: str) -> bool:
        clean_name = str(name or "").strip()
        entries = self._load_for_update()
        if clean_name not in entries:
            return False
        storage = str(entries[clean_name].get("storage", ""))
        # Primero el material externo: si falla, la entrada se conserva (se puede
        # reintentar) y el error llega al usuario en vez de un falso "eliminada".
        self._discard_external(storage, clean_name)
        del entries[clean_name]
        self._save(entries)
        return True

    @staticmethod
    def _discard_external(storage: str, credential_name: str) -> None:
        """Borra el material secreto guardado fuera del JSON; falla de forma explicita.

        Lanza ``CredentialBackendError`` si el secreto vive en el keyring y no se
        puede borrar (keyring ausente o error del backend).
        """
        backend_cls = _BACKENDS.get(storage)
        if backend_cls is None:
            return
        if not backend_cls.available():
            if storage == _KeyringBackend.name:
                raise CredentialBackendError("el keyring del sistema no esta disponible; la credencial no se borro")
            return
        backend_cls().discard(credential_name)

    def describe_one(self, name: str) -> CredentialInfo:
        for info in self.describe():
            if info.name == str(name or "").strip():
                return info
        raise KeyError(name)

    def _load(self) -> dict[str, dict[str, object]]:
        if not self.file_path.exists():
            return {}
        try:
            payload = json.loads(self.file_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            return {}
        credentials = payload.get("credentials") if isinstance(payload, dict) else None
        if not isinstance(credentials, dict):
            return {}
        return {str(key): dict(value) for key, value in credentials.items() if isinstance(value, dict)}

    def _load_for_update(self) -> dict[str, dict[str, object]]:
        if not self.file_path.exists():
            return {}
        try:
            payload = json.loads(self.file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self._preserve_corrupt_store()
            raise CredentialStoreCorruptError(
                "credentials.json corrupto; no se sobrescribio. Corrige o elimina el archivo antes de guardar."
            ) from exc
        credentials = payload.get("credentials") if isinstance(payload, dict) else None
        if not isinstance(credentials, dict):
            self._preserve_corrupt_store()
            raise CredentialStoreCorruptError("credentials.json no contiene un store valido; no se sobrescribio.")
        return {str(key): dict(value) for key, value in credentials.items() if isinstance(value, dict)}

    def _preserve_corrupt_store(self) -> None:
        backup = self.file_path.with_suffix(self.file_path.suffix + ".corrupt")
        if backup.exists() or not self.file_path.exists():
            return
        try:
            shutil.copy2(self.file_path, backup)
        except OSError:
            return

    def _save(self, entries: dict[str, dict[str, object]]) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        # NX-13: el directorio (no solo el archivo) queda owner-only en POSIX, de
        # modo que otro usuario local no pueda listar nombres/metadatos de
        # credenciales. No-op en Windows (ACLs de %APPDATA%).
        harden_directory(self.file_path.parent)
        content = json.dumps(
            {"version": _STORE_VERSION, "credentials": entries},
            ensure_ascii=False,
            indent=2,
        )
        if sys.platform == "win32":
            # DPAPI blobs are already bound to the user account; NTFS ACLs of
            # %APPDATA% restrict access to the profile owner by default, so the
            # shared atomic-write utility is sufficient here.
            atomic_write_text(self.file_path, content, retries=3)
            self._restrict_permissions()
            return
        # POSIX: the file fallback stores base64-decodable secrets, so the file
        # (and its temporary sibling) must be owner-only from creation. The
        # shared atomic_write_text creates its tmp file under the process umask
        # (typically 0644) and only the caller chmods afterwards, leaving a
        # window where another local user can read the secrets. We perform an
        # equivalent atomic write here with an owner-only tmp file instead. We
        # deliberately avoid os.umask(): it is process-global and not
        # thread-safe, and Nexo is multi-threaded.
        self._atomic_write_owner_only(self.file_path, content)

    @staticmethod
    def _atomic_write_owner_only(target: Path, content: str) -> None:
        """Atomically write *content* to *target* with 0600 from creation (POSIX).

        Mirrors storage.atomic_write_text's atomicity (write tmp + os.replace)
        but creates the temporary file owner-only, closing the window in which
        the base64 file-fallback secrets would otherwise be group/world-readable.
        """
        import threading
        import time

        target.parent.mkdir(parents=True, exist_ok=True)
        harden_directory(target.parent)
        tmp_file = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
        mode = stat.S_IRUSR | stat.S_IWUSR  # 0o600
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        try:
            # os.open's mode is itself masked by umask, so chmod defensively to
            # guarantee 0600 regardless of the inherited umask.
            fd = os.open(tmp_file, flags, mode)
            try:
                os.fchmod(fd, mode)
            except (AttributeError, OSError):
                pass
            try:
                handle = os.fdopen(fd, "w", encoding="utf-8")
            except BaseException:
                # fdopen failed without taking ownership of the descriptor.
                os.close(fd)
                raise
            with handle:
                handle.write(content)
            for attempt in range(4):
                try:
                    os.replace(tmp_file, target)
                    break
                except PermissionError:
                    if attempt >= 3:
                        raise
                    time.sleep(0.02 * (attempt + 1))
            # Belt-and-suspenders: ensure the final path is owner-only too.
            try:
                os.chmod(target, mode)
            except OSError:
                pass
        except Exception:
            try:
                if tmp_file.exists():
                    tmp_file.unlink()
            except OSError:
                pass
            raise

    def _restrict_permissions(self) -> None:
        if sys.platform == "win32":
            # DPAPI blobs are already bound to the user account; NTFS ACLs of
            # %APPDATA% restrict access to the profile owner by default.
            return
        try:
            os.chmod(self.file_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass


_DEFAULT_STORE: CredentialStore | None = None


def default_credential_store() -> CredentialStore:
    """Process-wide store. Re-created if the target path changes (tests)."""
    global _DEFAULT_STORE
    expected = default_credentials_path()
    if _DEFAULT_STORE is None or _DEFAULT_STORE.file_path != expected:
        _DEFAULT_STORE = CredentialStore(expected)
    return _DEFAULT_STORE


def resolve_api_key(
    env_name: str,
    *,
    store: CredentialStore | None = None,
    decision_authorized: bool | None = None,
) -> str:
    """Resolve a cloud API key: environment first, then the secure store.

    Never probes external OS keyring / Secret Service under ``privacy_strict`` or
    when ``decision_authorized is False``.
    """
    from nexo.egress_policy import is_privacy_strict

    name = str(env_name or "").strip()
    if not name or decision_authorized is False:
        return ""
    if is_privacy_strict():
        return ""
    from_env = os.getenv(name, "").strip()
    if from_env:
        return from_env
    try:
        return (store or default_credential_store()).get(name)
    except Exception:
        return ""


def credential_source(
    env_name: str,
    *,
    store: CredentialStore | None = None,
    decision_authorized: bool | None = None,
) -> str:
    """Where a credential would be resolved from: 'env', 'store' or ''."""
    from nexo.egress_policy import is_privacy_strict

    name = str(env_name or "").strip()
    if not name or decision_authorized is False or is_privacy_strict():
        return ""
    if os.getenv(name, "").strip():
        return "env"
    active_store = store or default_credential_store()
    if active_store.has(name) and active_store.get(name):
        return "store"
    return ""


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    endpoint: str
    detail: str
    latency_ms: int = 0
    error_code: str = ""

    def render(self) -> str:
        status = "OK" if self.ok else "FALLO"
        return f"[{status}] {self.endpoint} ({self.latency_ms} ms): {self.detail}"


def test_connection(
    *,
    base_url: str,
    api_key: str,
    timeout_seconds: float = 8.0,
    egress_grant: object | None = None,
) -> ConnectionTestResult:
    """Authenticated probe against an OpenAI-compatible /models endpoint.

    Error details never include the credential; HTTP bodies are dropped
    because they can echo request headers.
    """
    import ipaddress
    import time
    from urllib.parse import urlsplit

    import requests

    from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
    from nexo.http_contracts import redact_base_url
    from nexo.http_pinning import is_public_ip
    from nexo.ollama_client import loopback_proxies, request_with_loopback_proxies
    from nexo.provider_egress import validate_cloud_destination

    base = str(base_url or "").rstrip("/")
    safe_endpoint = redact_base_url(base or "(sin base_url)")
    if not base:
        return ConnectionTestResult(False, safe_endpoint, "base_url no configurado", error_code="missing_base_url")
    if not api_key:
        return ConnectionTestResult(False, safe_endpoint, "credencial no disponible", error_code="missing_api_key")
    strict = is_privacy_strict()
    if strict:
        return ConnectionTestResult(False, safe_endpoint, "bloqueado por privacy_strict", error_code="privacy_strict")
    try:
        base = validate_cloud_destination(base).rstrip("/")
    except ValueError:
        return ConnectionTestResult(
            False, safe_endpoint, "base_url invalido para egreso", error_code="invalid_base_url"
        )
    grant = (
        egress_grant
        if isinstance(egress_grant, EgressGrant)
        else EgressGrant(
            component="provider",
            destination=base,
            purpose="probe de conexion solicitado por usuario",
            data_categories=("prompts",),
            expires_at=time.time() + 60,
        )
    )
    allowed, reason = authorize_component_egress(
        grant,
        privacy_strict=strict,
        category="prompts",
        channel="provider",
        destination=base,
        consume=True,
    )
    if not allowed:
        return ConnectionTestResult(False, safe_endpoint, f"egreso bloqueado ({reason})", error_code=reason)
    host = (urlsplit(base).hostname or "").strip().lower()
    if loopback_proxies(base) is None:
        try:
            literal_ip = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            literal_ip = None
        if literal_ip is not None and not is_public_ip(literal_ip):
            return ConnectionTestResult(
                False, safe_endpoint, "destino IP no publico bloqueado", error_code="invalid_base_url"
            )
    endpoints = [f"{base}/models"] if base.endswith("/v1") else [f"{base}/models", f"{base}/v1/models"]
    headers = {"Authorization": f"Bearer {api_key}"}
    started = time.perf_counter()
    last_detail = "sin respuesta"
    for endpoint in endpoints:
        try:
            response = request_with_loopback_proxies(
                requests.get,
                endpoint,
                proxy_target=base,
                headers=headers,
                timeout=timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            last_detail = f"error de red ({exc.__class__.__name__})"
            continue
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code in (401, 403):
            return ConnectionTestResult(
                False,
                safe_endpoint,
                f"credencial rechazada (HTTP {response.status_code})",
                elapsed_ms,
                error_code="auth_rejected",
            )
        if 200 <= response.status_code < 300:
            return ConnectionTestResult(True, safe_endpoint, "credencial aceptada", elapsed_ms)
        last_detail = f"HTTP {response.status_code}"
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    error_code = "network_error" if last_detail.startswith("error de red") else "http_error"
    return ConnectionTestResult(False, safe_endpoint, last_detail, elapsed_ms, error_code=error_code)


# Es una utilidad, no un caso de prueba: pytest la recolectaria como test al
# importarse en tests/ por el prefijo `test_`. __test__=False lo evita.
test_connection.__test__ = False  # type: ignore[attr-defined]
