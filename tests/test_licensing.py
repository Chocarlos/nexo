from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import pytest

from nexo.commands.license_commands import render_license_status
from nexo.http_handlers.license_payloads import license_status_payload
from nexo.licensing import (
    CLEAR_LICENSE_TOKEN,
    KNOWN_LICENSE_TYPES,
    LICENSE_ENFORCEMENT_ENV,
    LICENSE_FILE_ENV,
    LICENSE_PUBLIC_KEY_ENV,
    LICENSE_PUBLIC_KEYS_ENV,
    LicenseGate,
    LicenseService,
    LicenseStore,
    LicenseVerifier,
    count_limited_jobs,
    license_enforcement_enabled,
    license_enforcement_mode,
)


class FakeVerifier:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error

    def verify(self, document, *, installation_id_provider=None):
        if self.error is not None:
            raise self.error
        payload = document.get("payload", {})
        return dict(payload), {"signature": "valid", "key_id": "test"}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _ed25519_keypair():
    ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private_key, public_raw


def _signed_license_document(private_key, payload: dict[str, object], *, key_id: str = "test") -> dict[str, object]:
    signature = private_key.sign(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )
    return {
        "schema": "nexo.license",
        "version": "1.0",
        "algorithm": "ed25519",
        "key_id": key_id,
        "payload": payload,
        "signature": _b64url(signature),
    }


def test_missing_license_defaults_to_free_without_creating_installation(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    service = LicenseService(store=store, verifier=FakeVerifier())

    status = service.status().to_dict()

    assert status["status"] == "free"
    assert status["effective_edition"] == "free"
    assert status["source"] == "default_free"
    assert status["local_first"] is True
    assert status["entitlements"]["features"]["cli"] is True
    assert status["entitlements"]["features"]["commercial_use"] is False
    assert not (tmp_path / "installation.json").exists()


def test_activation_request_exposes_stable_installation_fingerprint(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    service = LicenseService(store=store, verifier=FakeVerifier())

    first = service.activation_request()
    second = service.activation_request()

    assert first["schema"] == "nexo.activation_request"
    assert first["binding_field"] == "installation_id_sha256"
    assert first["installation_id_sha256"] == second["installation_id_sha256"]
    assert len(str(first["installation_id_sha256"])) == 64
    assert (tmp_path / "installation.json").exists()


def test_active_professional_license_applies_paid_entitlements(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "professional",
                "status": "active",
                "license_id": "lic_prof_1",
                "expires_at": "2099-01-01T00:00:00Z",
                "limits": {"max_parallel_missions": 8},
            }
        }
    )
    service = LicenseService(store=store, verifier=FakeVerifier())

    status = service.status().to_dict()

    assert status["status"] == "active"
    assert status["effective_edition"] == "professional"
    assert status["degraded_to_free"] is False
    assert status["license_id"] == "lic_prof_1"
    assert status["entitlements"]["features"]["commercial_use"] is True
    assert status["entitlements"]["features"]["advanced_reports"] is True
    assert status["entitlements"]["limits"]["max_parallel_missions"] == 8


def test_expired_license_degrades_to_free_after_grace(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "enterprise",
                "status": "active",
                "expires_at": "2026-07-01T00:00:00Z",
                "offline_grace_days": 1,
            }
        }
    )
    service = LicenseService(
        store=store,
        verifier=FakeVerifier(),
        clock=lambda: datetime(2026, 7, 3, tzinfo=timezone.utc),
    )

    status = service.status().to_dict()

    assert status["status"] == "expired"
    assert status["edition"] == "enterprise"
    assert status["effective_edition"] == "free"
    assert status["degraded_to_free"] is True
    assert status["entitlements"]["features"]["enterprise_offline_activation"] is False


def test_import_saves_verified_license_and_clear_requires_token(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    service = LicenseService(store=store, verifier=FakeVerifier())
    raw = json.dumps({"payload": {"edition": "personal", "status": "active", "license_id": "lic_personal"}})

    imported = service.import_license_text(raw).to_dict()

    assert imported["effective_edition"] == "personal"
    assert store.license_path.exists()
    with pytest.raises(ValueError, match="confirmacion requerida"):
        service.clear_license("wrong")
    cleared = service.clear_license(CLEAR_LICENSE_TOKEN)
    assert cleared["cleared"] is True
    assert not store.license_path.exists()


def test_invalid_stored_license_falls_back_to_free(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document({"payload": {"edition": "professional", "status": "active"}})
    service = LicenseService(store=store, verifier=FakeVerifier(error=ValueError("bad signature")))

    status = service.status().to_dict()

    assert status["status"] == "free"
    assert status["source"] == "stored_invalid"
    assert status["degraded_to_free"] is True
    assert "bad signature" in status["messages"][0]


def test_import_without_public_key_rejects_and_does_not_write(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(LICENSE_PUBLIC_KEYS_ENV, raising=False)
    monkeypatch.delenv(LICENSE_PUBLIC_KEY_ENV, raising=False)
    store = LicenseStore(tmp_path / "license.json")
    service = LicenseService(store=store)
    raw = json.dumps(
        {
            "schema": "nexo.license",
            "version": "1.0",
            "algorithm": "ed25519",
            "key_id": "missing",
            "payload": {"edition": "professional", "status": "active"},
            "signature": "AA",
        }
    )

    with pytest.raises(ValueError, match="llave publica"):
        service.import_license_text(raw)

    assert not store.license_path.exists()


def test_ed25519_signed_license_happy_path_when_crypto_available(tmp_path) -> None:
    ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    payload = {
        "edition": "professional",
        "status": "active",
        "license_id": "lic_real",
        "issued_at": "2026-07-03T00:00:00Z",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    signature = private_key.sign(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )
    document = {
        "schema": "nexo.license",
        "version": "1.0",
        "algorithm": "ed25519",
        "key_id": "test",
        "payload": payload,
        "signature": _b64url(signature),
    }
    service = LicenseService(
        store=LicenseStore(tmp_path / "license.json"),
        verifier=LicenseVerifier(public_keys={"test": public_raw}),
    )

    imported = service.import_license_text(json.dumps(document)).to_dict()

    assert imported["status"] == "active"
    assert imported["effective_edition"] == "professional"
    assert imported["verification"]["signature"] == "valid"


def test_count_limited_jobs_ignores_closed_or_blocked_jobs_and_counts_active_statuses() -> None:
    jobs = [
        {"status": "completed"},
        {"status": "failed"},
        {"status": "cancelled"},
        {"status": "blocked"},
        {"status": "queued"},
        {"status": "running"},
        {"status": "awaiting_approval"},
        {"status": "validating"},
        SimpleNamespace(status="planning"),
        SimpleNamespace(status="repairing"),
    ]

    assert count_limited_jobs(jobs) == 6


def test_license_enforcement_env_permutations_control_mode() -> None:
    for raw_value in ("1", "true", "yes", "on", "TRUE", "Yes", " on ", "ON "):
        with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: raw_value}):
            assert license_enforcement_enabled() is True, raw_value
            assert license_enforcement_mode() == "enforced", raw_value
    for raw_value in ("", "0", "false", "off", "2", "si"):
        with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: raw_value}):
            assert license_enforcement_enabled() is False, raw_value
            assert license_enforcement_mode() == "advisory", raw_value
    with mock.patch.dict(os.environ), mock.patch("nexo.licensing._packaged_public_keys", return_value={}):
        os.environ.pop(LICENSE_ENFORCEMENT_ENV, None)
        assert license_enforcement_enabled() is False
        assert license_enforcement_mode() == "advisory"


def test_packaged_keys_enable_enforcement_by_default_and_explicit_env_wins(monkeypatch) -> None:
    from nexo import licensing

    monkeypatch.delenv(LICENSE_ENFORCEMENT_ENV, raising=False)
    monkeypatch.setattr(licensing, "_packaged_public_keys", lambda: {"prod": b"key"})
    assert licensing.license_enforcement_enabled() is True
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "0")
    assert licensing.license_enforcement_enabled() is False


def test_feature_gate_fails_closed_only_when_enforced(monkeypatch, tmp_path) -> None:
    service = LicenseService(store=LicenseStore(tmp_path / "license.json"), verifier=FakeVerifier())
    gate = LicenseGate(service)
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")
    assert gate.check_feature("cloud_profiles")[0] is False
    assert gate.check_feature("local_models") == (True, "")
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "0")
    assert gate.check_feature("cloud_profiles") == (True, "")


def test_signed_professional_expired_with_zero_grace_degrades_to_free_entitlements(tmp_path) -> None:
    private_key, public_raw = _ed25519_keypair()
    payload: dict[str, object] = {
        "edition": "professional",
        "status": "active",
        "license_id": "lic_prof_expirada",
        "expires_at": "2026-01-01T00:00:00Z",
        "offline_grace_days": 0,
    }
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(_signed_license_document(private_key, payload))
    service = LicenseService(
        store=store,
        verifier=LicenseVerifier(public_keys={"test": public_raw}),
        clock=lambda: datetime(2026, 7, 7, tzinfo=timezone.utc),
    )

    status = service.status().to_dict()

    assert status["status"] == "expired"
    assert status["effective_edition"] == "free"
    assert status["degraded_to_free"] is True
    assert status["verification"]["signature"] == "valid"
    assert status["entitlements"]["edition"] == "free"
    assert status["entitlements"]["features"]["advanced_reports"] is False
    assert status["entitlements"]["features"]["commercial_use"] is False
    assert status["entitlements"]["limits"]["max_persistent_jobs"] == 3


def test_trial_license_keeps_declared_edition_and_trial_type(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "professional",
                "status": "trial",
                "license_type": "trial",
                "expires_at": "2026-08-01T00:00:00Z",
            }
        }
    )
    service = LicenseService(
        store=store,
        verifier=FakeVerifier(),
        clock=lambda: datetime(2026, 7, 7, tzinfo=timezone.utc),
    )

    status = service.status().to_dict()

    assert status["status"] == "trial"
    assert status["effective_edition"] == "professional"
    assert status["license_type"] == "trial"
    assert status["degraded_to_free"] is False
    assert status["entitlements"]["features"]["commercial_use"] is True


def test_license_overrides_apply_only_while_effective_edition_matches(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "personal",
                "status": "active",
                "expires_at": "2026-08-01T00:00:00Z",
                "features": {"advanced_reports": True},
                "limits": {"max_persistent_jobs": 999},
            }
        }
    )
    active_service = LicenseService(
        store=store,
        verifier=FakeVerifier(),
        clock=lambda: datetime(2026, 7, 7, tzinfo=timezone.utc),
    )
    expired_service = LicenseService(
        store=store,
        verifier=FakeVerifier(),
        clock=lambda: datetime(2026, 9, 1, tzinfo=timezone.utc),
    )

    active = active_service.status().to_dict()
    expired = expired_service.status().to_dict()

    assert active["status"] == "active"
    assert active["effective_edition"] == "personal"
    assert active["entitlements"]["features"]["advanced_reports"] is True
    assert active["entitlements"]["limits"]["max_persistent_jobs"] == 999
    assert expired["status"] == "expired"
    assert expired["effective_edition"] == "free"
    assert expired["entitlements"]["features"]["advanced_reports"] is False
    assert expired["entitlements"]["limits"]["max_persistent_jobs"] == 3


def test_license_bound_to_other_installation_rejects_import_and_degrades_status(tmp_path) -> None:
    private_key, public_raw = _ed25519_keypair()
    foreign_binding = hashlib.sha256(b"nexo-installation-v1:otra-instalacion").hexdigest()
    payload: dict[str, object] = {
        "edition": "professional",
        "status": "active",
        "expires_at": "2099-01-01T00:00:00Z",
        "installation_id_sha256": foreign_binding,
    }
    document = _signed_license_document(private_key, payload)
    store = LicenseStore(tmp_path / "license.json")
    service = LicenseService(store=store, verifier=LicenseVerifier(public_keys={"test": public_raw}))

    with pytest.raises(ValueError, match="ligada a otra instalacion"):
        service.import_license_text(json.dumps(document))
    assert not store.license_path.exists()

    store.save_document(document)
    status = service.status().to_dict()

    assert status["status"] == "free"
    assert status["source"] == "stored_invalid"
    assert status["effective_edition"] == "free"
    assert status["degraded_to_free"] is True
    assert "ligada a otra instalacion" in status["messages"][0]


def test_injected_clock_flips_valid_license_to_free_without_sleep(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "professional",
                "status": "active",
                "expires_at": "2026-07-17T00:00:00Z",
            }
        }
    )
    reference = datetime(2026, 7, 7, tzinfo=timezone.utc)
    active_service = LicenseService(store=store, verifier=FakeVerifier(), clock=lambda: reference)
    late_service = LicenseService(store=store, verifier=FakeVerifier(), clock=lambda: reference + timedelta(days=11))

    active = active_service.status().to_dict()
    late = late_service.status().to_dict()

    assert active["status"] == "active"
    assert active["effective_edition"] == "professional"
    assert active["degraded_to_free"] is False
    assert late["status"] == "expired"
    assert late["effective_edition"] == "free"
    assert late["degraded_to_free"] is True


def test_one_byte_payload_tamper_invalidates_signature_and_degrades(tmp_path) -> None:
    private_key, public_raw = _ed25519_keypair()
    payload: dict[str, object] = {
        "edition": "professional",
        "status": "active",
        "customer_id": "cust-0001",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    document = _signed_license_document(private_key, payload)
    payload["customer_id"] = "cust-0002"
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(document)
    service = LicenseService(store=store, verifier=LicenseVerifier(public_keys={"test": public_raw}))

    status = service.status().to_dict()

    assert status["effective_edition"] == "free"
    assert status["degraded_to_free"] is True
    assert status["source"] == "stored_invalid"
    assert status["verification"]["signature"] == "invalid"
    assert "firma de licencia invalida" in status["messages"][0]


def test_unknown_license_type_is_preserved_without_crashing(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "personal",
                "status": "active",
                "license_type": "premium_deluxe",
                "expires_at": "2099-01-01T00:00:00Z",
            }
        }
    )
    service = LicenseService(store=store, verifier=FakeVerifier())

    status = service.status().to_dict()

    assert "premium_deluxe" not in KNOWN_LICENSE_TYPES
    assert status["license_type"] == "premium_deluxe"
    assert status["status"] == "active"
    assert status["effective_edition"] == "personal"
    assert status["degraded_to_free"] is False
    assert status["entitlements"]["limits"]["max_persistent_jobs"] == 20


def test_malformed_expires_at_is_tolerated_as_missing(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "professional",
                "status": "active",
                "expires_at": "not-a-date",
            }
        }
    )
    service = LicenseService(store=store, verifier=FakeVerifier())

    status = service.status().to_dict()

    assert status["status"] == "active"
    assert status["expires_at"] is None
    assert status["effective_edition"] == "professional"
    assert status["degraded_to_free"] is False


def test_active_subscription_without_expires_at_warns_without_degrading(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "professional",
                "status": "active",
                "license_type": "subscription",
            }
        }
    )
    service = LicenseService(store=store, verifier=FakeVerifier())

    status = service.status().to_dict()

    assert status["messages"] == ["suscripcion sin expires_at: la emision comercial debe fijar expiracion"]
    assert status["status"] == "active"
    assert status["effective_edition"] == "professional"
    assert status["degraded_to_free"] is False
    assert status["entitlements"]["features"]["commercial_use"] is True


def test_render_license_status_shows_license_type_line(tmp_path) -> None:
    store = LicenseStore(tmp_path / "license.json")
    store.save_document(
        {
            "payload": {
                "edition": "professional",
                "status": "active",
                "license_type": "subscription",
                "expires_at": "2099-01-01T00:00:00Z",
            }
        }
    )
    service = LicenseService(store=store, verifier=FakeVerifier())

    rendered = render_license_status(service.status().to_dict())

    assert "- Tipo de licencia: subscription" in rendered


def test_license_status_payload_includes_license_type_from_env_configured_artifact(tmp_path) -> None:
    private_key, public_raw = _ed25519_keypair()
    payload: dict[str, object] = {
        "edition": "professional",
        "status": "active",
        "license_type": "subscription",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    document = _signed_license_document(private_key, payload)
    license_path = tmp_path / "license.json"
    license_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    env = {
        LICENSE_FILE_ENV: str(license_path),
        LICENSE_PUBLIC_KEYS_ENV: json.dumps({"test": _b64url(public_raw)}),
    }

    with mock.patch.dict(os.environ, env):
        status = license_status_payload()

    assert status["license_type"] == "subscription"
    assert status["verification"]["signature"] == "valid"
    assert status["effective_edition"] == "professional"
