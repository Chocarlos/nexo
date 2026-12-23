from __future__ import annotations

import builtins
import json
from pathlib import Path

import pytest

import nexo.attachment_crypto as crypto
from nexo.attachment_crypto import (
    AttachmentCryptoError,
    AttachmentKeyStore,
    seal_private_payload,
    unseal_private_payload,
)


def test_sealed_payload_is_owner_bound_bounded_and_authenticated() -> None:
    key = b"p" * 32
    payload = b"preview privado"
    sealed = seal_private_payload(payload, key=key, owner="conversation-a:att:artifact")
    assert payload not in sealed
    assert (
        unseal_private_payload(
            sealed,
            key=key,
            owner="conversation-a:att:artifact",
            max_plaintext_bytes=1_024,
        )
        == payload
    )

    with pytest.raises(AttachmentCryptoError):
        unseal_private_payload(
            sealed,
            key=key,
            owner="conversation-b:att:artifact",
            max_plaintext_bytes=1_024,
        )
    with pytest.raises(AttachmentCryptoError):
        unseal_private_payload(
            sealed,
            key=key,
            owner="conversation-a:att:artifact",
            max_plaintext_bytes=4,
        )
    altered = sealed[:-1] + bytes([sealed[-1] ^ 1])
    with pytest.raises(AttachmentCryptoError):
        unseal_private_payload(
            altered,
            key=key,
            owner="conversation-a:att:artifact",
            max_plaintext_bytes=1_024,
        )


def test_key_store_roundtrips_and_rejects_cross_conversation_reuse(tmp_path: Path) -> None:
    target = tmp_path / "key.json"
    first = AttachmentKeyStore.load_or_create(target, conversation_id="conversation-a")
    second = AttachmentKeyStore.load_or_create(target, conversation_id="conversation-a")
    assert first == second
    assert len(first.key) == 32
    assert first.protection in {"dpapi", "private_file"}
    assert first.key not in target.read_bytes()

    with pytest.raises(AttachmentCryptoError, match="no pertenece"):
        AttachmentKeyStore.load_or_create(target, conversation_id="conversation-b")


def test_missing_cryptography_has_actionable_optional_dependency_error(monkeypatch: pytest.MonkeyPatch) -> None:
    original_import = builtins.__import__

    def without_crypto(name, *args, **kwargs):
        if name.startswith("cryptography"):
            raise ImportError(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_crypto)
    with pytest.raises(AttachmentCryptoError, match=r"cryptography.*\[license\]"):
        seal_private_payload(b"private", key=b"k" * 32, owner="conversation-a")


def test_key_store_rejects_malformed_and_unsafe_key_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "key.json"
    target.write_text("not json", encoding="utf-8")
    with pytest.raises(AttachmentCryptoError, match="leer la clave"):
        AttachmentKeyStore.load_or_create(target, conversation_id="owner")

    target.write_text(json.dumps({"schema": "wrong"}), encoding="utf-8")
    with pytest.raises(AttachmentCryptoError, match="Contrato"):
        AttachmentKeyStore.load_or_create(target, conversation_id="owner")

    payload = {
        "schema": crypto.ATTACHMENT_KEY_SCHEMA,
        "schema_version": crypto.ATTACHMENT_KEY_VERSION,
        "conversation_id": "owner",
        "protection": "private_file",
        "payload": "eA==",
    }
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(AttachmentCryptoError, match="Longitud"):
        AttachmentKeyStore.load_or_create(target, conversation_id="owner")

    payload["protection"] = "unknown"
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(AttachmentCryptoError, match="Proteccion"):
        AttachmentKeyStore.load_or_create(target, conversation_id="owner")

    payload["protection"] = "private_file"
    payload["payload"] = "!"
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(AttachmentCryptoError, match="Payload"):
        AttachmentKeyStore.load_or_create(target, conversation_id="owner")

    payload["protection"] = "dpapi"
    payload["payload"] = "eA=="
    target.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(crypto.sys, "platform", "linux")
    with pytest.raises(AttachmentCryptoError, match="DPAPI no esta disponible"):
        AttachmentKeyStore.load_or_create(target, conversation_id="owner")


def test_dpapi_key_store_uses_platform_protection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[bytes, bool]] = []

    def protect(data: bytes, *, conversation_id: str, encrypt: bool) -> bytes:
        assert conversation_id == "owner"
        calls.append((data, encrypt))
        return data[::-1]

    monkeypatch.setattr(crypto.sys, "platform", "win32")
    monkeypatch.setattr(crypto, "_dpapi_crypt", protect)
    target = tmp_path / "key.json"
    created = AttachmentKeyStore.load_or_create(target, conversation_id="owner")
    loaded = AttachmentKeyStore.load_or_create(target, conversation_id="owner")
    assert created == loaded
    assert created.protection == "dpapi"
    assert calls[0][1] is True and calls[1][1] is False


def test_private_payload_bounds_owner_and_detection_helpers(tmp_path: Path) -> None:
    key = b"k" * 32
    with pytest.raises(ValueError, match="32 bytes"):
        seal_private_payload(b"data", key=b"short", owner="owner")
    with pytest.raises(ValueError, match="Parametros"):
        unseal_private_payload(b"", key=key, owner="owner", max_plaintext_bytes=0)
    with pytest.raises(AttachmentCryptoError, match="truncado"):
        unseal_private_payload(b"tiny", key=key, owner="owner", max_plaintext_bytes=10)
    sealed = seal_private_payload(b"data", key=key, owner="owner")
    with pytest.raises(AttachmentCryptoError, match="Manifiesto"):
        unseal_private_payload(b"BADMAGIC" + sealed[8:], key=key, owner="owner", max_plaintext_bytes=10)
    with pytest.raises(ValueError, match="conversation_id"):
        seal_private_payload(b"data", key=key, owner="x" * 513)


def test_module_imports_without_collections_abc_buffer() -> None:
    # Python 3.10/3.11 no tienen collections.abc.Buffer (PEP 688, 3.12). Se
    # importa en un proceso aparte para no recargar el modulo de esta suite.
    import subprocess
    import sys

    code = (
        "import collections.abc; collections.abc.__dict__.pop('Buffer', None); "
        "import nexo.attachment_crypto as module; assert module.SEALED_PAYLOAD_MAGIC == b'NXSEA001'"
    )
    completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0, completed.stderr
