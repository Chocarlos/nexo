"""Cifrado de adjuntos privados: almacen de claves por conversacion y
payloads sellados con autenticacion ligada al propietario. El contenedor
seekable por bloques (NEXOATT1) vivia aqui; se retiro en la poda de 2026-11
por no tener callers de produccion (recuperable desde git si se cablea).
"""

from __future__ import annotations

import base64
import json
import os
import stat
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

from nexo.storage import harden_directory

ATTACHMENT_KEY_SCHEMA = "nexo.attachment_key"
ATTACHMENT_KEY_VERSION = 1
SEALED_PAYLOAD_MAGIC = b"NXSEA001"
_MAX_KEY_FILE_BYTES = 8 * 1024
_SEALED_HEADER = struct.Struct(">8sQ12s")


class AttachmentCryptoError(RuntimeError):
    """An encrypted attachment or its owner key is unavailable/corrupt."""


def _crypto_primitives():
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise AttachmentCryptoError(
            "El cifrado de adjuntos requiere cryptography; instala nexo-agent[license]."
        ) from exc
    return AESGCM, InvalidTag


@dataclass(frozen=True)
class AttachmentKeyMaterial:
    key: bytes
    protection: str


@dataclass(frozen=True)
class AttachmentKeyStore:
    """Conversation-scoped AES key with OS protection when available.

    Windows uses per-user DPAPI.  Other platforms keep the random key in an
    owner-only file when no platform keychain integration is available; the
    declared ``protection`` value makes that degradation observable.
    """

    @staticmethod
    def load_or_create(path: Path, *, conversation_id: str) -> AttachmentKeyMaterial:
        target = Path(path)
        if target.exists() or target.is_symlink():
            return AttachmentKeyStore._load(target, conversation_id=conversation_id)
        target.parent.mkdir(parents=False, exist_ok=True)
        harden_directory(target.parent)
        key = os.urandom(32)
        protection = "dpapi" if sys.platform == "win32" else "private_file"
        protected = _dpapi_crypt(key, conversation_id=conversation_id, encrypt=True) if protection == "dpapi" else key
        payload = {
            "schema": ATTACHMENT_KEY_SCHEMA,
            "schema_version": ATTACHMENT_KEY_VERSION,
            "conversation_id": conversation_id,
            "protection": protection,
            "payload": base64.b64encode(protected).decode("ascii"),
        }
        rendered = (json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        try:
            descriptor = os.open(target, flags, 0o600)
        except FileExistsError:
            return AttachmentKeyStore._load(target, conversation_id=conversation_id)
        try:
            with os.fdopen(descriptor, "wb", closefd=True) as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            _restrict_owner_file(target)
        except BaseException:
            try:
                target.unlink()
            except OSError:
                pass
            raise
        return AttachmentKeyMaterial(key=key, protection=protection)

    @staticmethod
    def _load(path: Path, *, conversation_id: str) -> AttachmentKeyMaterial:
        try:
            before = os.lstat(path)
            if (
                not stat.S_ISREG(before.st_mode)
                or stat.S_ISLNK(before.st_mode)
                or int(getattr(before, "st_nlink", 1)) != 1
                or int(before.st_size) > _MAX_KEY_FILE_BYTES
            ):
                raise AttachmentCryptoError("El archivo de clave de adjuntos no es privado/regular")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            try:
                opened = os.fstat(descriptor)
                if _identity(before) != _identity(opened):
                    raise AttachmentCryptoError("La clave de adjuntos cambio durante la apertura")
                raw = os.read(descriptor, _MAX_KEY_FILE_BYTES + 1)
            finally:
                os.close(descriptor)
            if len(raw) > _MAX_KEY_FILE_BYTES:
                raise AttachmentCryptoError("El archivo de clave de adjuntos excede el limite")
            payload = json.loads(raw.decode("utf-8", errors="strict"))
        except AttachmentCryptoError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise AttachmentCryptoError("No se pudo leer la clave de adjuntos") from exc
        expected = {"schema", "schema_version", "conversation_id", "protection", "payload"}
        if not isinstance(payload, dict) or set(payload) != expected:
            raise AttachmentCryptoError("Contrato de clave de adjuntos invalido")
        if (
            payload.get("schema") != ATTACHMENT_KEY_SCHEMA
            or payload.get("schema_version") != ATTACHMENT_KEY_VERSION
            or payload.get("conversation_id") != conversation_id
        ):
            raise AttachmentCryptoError("La clave no pertenece a esta conversacion")
        protection = payload.get("protection")
        encoded = payload.get("payload")
        if protection not in {"dpapi", "private_file"} or not isinstance(encoded, str):
            raise AttachmentCryptoError("Proteccion de clave de adjuntos invalida")
        try:
            protected = base64.b64decode(encoded.encode("ascii"), validate=True)
            if protection == "dpapi":
                if sys.platform != "win32":
                    raise AttachmentCryptoError("DPAPI no esta disponible para recuperar la clave")
                key = _dpapi_crypt(protected, conversation_id=conversation_id, encrypt=False)
            else:
                key = protected
        except AttachmentCryptoError:
            raise
        except (ValueError, OSError) as exc:
            raise AttachmentCryptoError("Payload de clave de adjuntos invalido") from exc
        if len(key) != 32:
            raise AttachmentCryptoError("Longitud de clave de adjuntos invalida")
        _restrict_owner_file(path)
        return AttachmentKeyMaterial(key=key, protection=str(protection))


def seal_private_payload(payload: bytes, *, key: bytes, owner: str) -> bytes:
    """Seal a bounded derived payload (artifact/thumbnail) with AES-GCM."""

    if len(key) != 32:
        raise ValueError("La clave AES de adjuntos debe tener 32 bytes")
    raw = bytes(payload)
    nonce = os.urandom(12)
    owner_bytes = _owner_bytes(owner)
    header = _SEALED_HEADER.pack(SEALED_PAYLOAD_MAGIC, len(raw), nonce)
    aesgcm, _ = _crypto_primitives()
    ciphertext = aesgcm(key).encrypt(nonce, raw, header + owner_bytes)
    return header + ciphertext


def unseal_private_payload(
    container: bytes,
    *,
    key: bytes,
    owner: str,
    max_plaintext_bytes: int,
) -> bytes:
    if len(key) != 32 or max_plaintext_bytes <= 0:
        raise ValueError("Parametros de payload cifrado invalidos")
    raw = bytes(container)
    if len(raw) < _SEALED_HEADER.size + 16:
        raise AttachmentCryptoError("Payload privado cifrado truncado")
    try:
        magic, size, nonce = _SEALED_HEADER.unpack(raw[: _SEALED_HEADER.size])
    except struct.error as exc:
        raise AttachmentCryptoError("Header de payload privado invalido") from exc
    if magic != SEALED_PAYLOAD_MAGIC or size > max_plaintext_bytes or len(raw) != _SEALED_HEADER.size + size + 16:
        raise AttachmentCryptoError("Manifiesto de payload privado invalido")
    header = raw[: _SEALED_HEADER.size]
    aesgcm, invalid_tag = _crypto_primitives()
    try:
        plaintext = aesgcm(key).decrypt(nonce, raw[_SEALED_HEADER.size :], header + _owner_bytes(owner))
    except invalid_tag as exc:
        raise AttachmentCryptoError("Autenticacion de payload privado invalida") from exc
    if len(plaintext) != size:
        raise AttachmentCryptoError("Tamano de payload privado inconsistente")
    return plaintext


def _owner_bytes(conversation_id: str) -> bytes:
    encoded = str(conversation_id).encode("utf-8", errors="strict")
    if not encoded or len(encoded) > 512:
        raise ValueError("conversation_id invalido para cifrado")
    return struct.pack(">H", len(encoded)) + encoded


def _identity(metadata: os.stat_result) -> tuple[int, int]:
    # ctime can be rounded differently by lstat/fstat on Windows.  dev+ino is
    # the stable file identity; nlink/regular-file checks are enforced beside
    # it before any bytes are consumed.
    return (int(getattr(metadata, "st_dev", 0)), int(getattr(metadata, "st_ino", 0)))


def _restrict_owner_file(path: Path) -> None:
    if os.name == "posix":
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass


def _dpapi_crypt(data: bytes, *, conversation_id: str, encrypt: bool) -> bytes:
    import ctypes
    import ctypes.wintypes as wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes) -> tuple[DATA_BLOB, object]:
        buffer = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer

    input_blob, input_buffer = blob(data)
    entropy_blob, entropy_buffer = blob(b"nexo-attachment-key:" + conversation_id.encode("utf-8"))
    output_blob = DATA_BLOB()
    crypt32 = ctypes.windll.crypt32  # pyright: ignore[reportAttributeAccessIssue]
    function = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = function(
        ctypes.byref(input_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        0x01,
        ctypes.byref(output_blob),
    )
    # ctypes pointers do not own their backing buffers. Keep both alive until
    # CryptProtectData/CryptUnprotectData has returned.
    del input_buffer, entropy_buffer
    if not ok:
        raise AttachmentCryptoError("DPAPI no pudo proteger la clave de adjuntos")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)  # pyright: ignore[reportAttributeAccessIssue]
