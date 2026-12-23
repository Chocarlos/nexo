"""Precedencia de fuentes de llaves publicas de licencia (C6).

Orden de resolucion en `_public_keys_from_env`:
`NEXO_LICENSE_PUBLIC_KEYS` (mapa JSON) > `NEXO_LICENSE_PUBLIC_KEYS_FILE`
(archivo) > `NEXO_LICENSE_PUBLIC_KEY` (+`NEXO_LICENSE_KEY_ID`) > llaves
empaquetadas (`license_public_keys.json` del paquete). No hay cache: cambiar
el entorno cambia la resolucion en la siguiente llamada. Solo se usan llaves
EFIMERAS de prueba; el par oficial vive fuera del repo y solo se commitea la
parte publica (checkpoint de Carlos).
"""

from __future__ import annotations

import base64
import importlib
import json
from pathlib import Path

from nexo import licensing
from nexo.licensing import (
    LICENSE_KEY_ID_ENV,
    LICENSE_PUBLIC_KEY_ENV,
    LICENSE_PUBLIC_KEYS_ENV,
    LICENSE_PUBLIC_KEYS_FILE_ENV,
)

KEY_ENV_NAMES = (LICENSE_PUBLIC_KEYS_ENV, LICENSE_PUBLIC_KEYS_FILE_ENV, LICENSE_PUBLIC_KEY_ENV, LICENSE_KEY_ID_ENV)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text.strip()) % 4)
    return base64.urlsafe_b64decode((text.strip() + padding).encode("ascii"))


def _clear_key_env(monkeypatch) -> None:
    for name in KEY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_key_source_precedence_map_over_file_over_single_over_packaged(tmp_path: Path, monkeypatch) -> None:
    _clear_key_env(monkeypatch)
    key_file = tmp_path / "public_keys.json"
    key_file.write_text(json.dumps({"file-key": _b64url(b"F" * 32)}), encoding="utf-8")

    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_ENV, json.dumps({"map-key": _b64url(b"M" * 32)}))
    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_FILE_ENV, str(key_file))
    monkeypatch.setenv(LICENSE_PUBLIC_KEY_ENV, _b64url(b"S" * 32))
    monkeypatch.setenv(LICENSE_KEY_ID_ENV, "single-key")
    monkeypatch.setattr(licensing, "_packaged_public_keys", lambda: {"packaged-key": b"P" * 32})

    assert licensing._public_keys_from_env() == {"map-key": b"M" * 32}

    monkeypatch.delenv(LICENSE_PUBLIC_KEYS_ENV, raising=False)
    assert licensing._public_keys_from_env() == {"file-key": b"F" * 32}

    monkeypatch.delenv(LICENSE_PUBLIC_KEYS_FILE_ENV, raising=False)
    assert licensing._public_keys_from_env() == {"single-key": b"S" * 32}

    monkeypatch.delenv(LICENSE_PUBLIC_KEY_ENV, raising=False)
    monkeypatch.delenv(LICENSE_KEY_ID_ENV, raising=False)
    assert licensing._public_keys_from_env() == {"packaged-key": b"P" * 32}


def test_key_resolution_is_not_cached_between_calls(tmp_path: Path, monkeypatch) -> None:
    _clear_key_env(monkeypatch)
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps({"k-first": _b64url(b"A" * 32)}), encoding="utf-8")
    second.write_text(json.dumps({"k-second": _b64url(b"B" * 32)}), encoding="utf-8")

    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_FILE_ENV, str(first))
    assert "k-first" in licensing._public_keys_from_env()
    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_FILE_ENV, str(second))
    resolved = licensing._public_keys_from_env()
    assert "k-second" in resolved and "k-first" not in resolved


def test_verification_via_env_file_source_and_fail_closed_on_wrong_key(tmp_path: Path, monkeypatch) -> None:
    _clear_key_env(monkeypatch)
    ed25519 = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
    serialization = importlib.import_module("cryptography.hazmat.primitives.serialization")
    private_key = ed25519.Ed25519PrivateKey.generate()
    private_raw = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    other_public = (
        ed25519.Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    )

    payload = {"edition": "professional", "status": "active", "issued_at": "2026-10-26T00:00:00Z"}
    signature = private_key.sign(licensing._canonical_payload(payload))
    document = {
        "schema": "nexo.license",
        "version": "1.0",
        "algorithm": "ed25519",
        "key_id": "probe-c6",
        "payload": payload,
        "signature": _b64url(signature),
    }

    good_file = tmp_path / "good.json"
    good_file.write_text(json.dumps({"probe-c6": _b64url(public_raw)}), encoding="utf-8")
    wrong_file = tmp_path / "wrong.json"
    wrong_file.write_text(json.dumps({"probe-c6": _b64url(other_public)}), encoding="utf-8")

    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_FILE_ENV, str(good_file))
    verifier = licensing.LicenseVerifier()
    verified_payload, verification = verifier.verify(document)
    assert verified_payload["edition"] == "professional"
    assert verification["signature"] == "valid"

    # Fail-closed: con otra llave publica la misma firma no verifica.
    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_FILE_ENV, str(wrong_file))
    try:
        licensing.LicenseVerifier().verify(document)
    except ValueError as exc:
        assert "invalida" in str(exc) or "no configurada" in str(exc)
    else:
        raise AssertionError("una firma verificada con la llave equivocada debe fallar")
