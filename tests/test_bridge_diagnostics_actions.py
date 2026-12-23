"""Real maintenance services behind bridge approvals, isolated from the user's installation."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import zipfile
from dataclasses import replace
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nexo.bridge.diagnostics_actions as actions
import nexo.bridge.managed_runtime_updates as updates
from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers.diagnostics import handle
from nexo.conversation_scope import ConversationScope
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.licensing import LICENSE_FILE_ENV, LICENSE_PUBLIC_KEYS_ENV, default_license_service
from nexo.updater import ReleaseManifest, _signature_payload
from tests.test_bridge_graph import _Client


def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


@pytest.fixture
def maintenance(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv(LICENSE_FILE_ENV, str(tmp_path / "private" / "license.json"))
    monkeypatch.setenv(LICENSE_PUBLIC_KEYS_ENV, json.dumps({"qa": _b64(public)}))
    monkeypatch.delenv(updates.ROOT_ENV, raising=False)
    monkeypatch.setattr(actions, "_GRANTS", HttpActionGrantStore())
    root, data = tmp_path / "project", tmp_path / "data"
    root.mkdir()
    data.mkdir()
    scope = [ConversationScope("a", tmp_path / "scratch", primary_working_directory=root)]
    session = SimpleNamespace(
        _lock=threading.RLock(),
        _turn_seq=0,
        is_busy=lambda: False,
        engine=SimpleNamespace(project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root, data_dir=data))),
    )
    events = []
    context = RequestContext("diagnostics.action", "a", "qa", events.append, lambda: scope[0], lambda: session)
    return SimpleNamespace(
        key=key, root=root, data=data, scope=scope, session=session, context=context, events=events, tmp=tmp_path
    )


def invoke(state, operation, **kwargs):
    return actions.perform(
        state.context,
        {"type": "diagnostics.action", "id": "qa", "conversation_id": "a", "operation": operation, **kwargs},
    )


def approve(state, operation, **kwargs):
    grant = invoke(state, operation, **kwargs)
    assert grant["status"] == "approval_required"
    return invoke(
        state, operation, **kwargs, approval_id=grant["approval_id"], confirmation_token=grant["confirmation_token"]
    )


def license_document(state):
    payload = {"edition": "professional", "license_type": "license", "license_id": "secret-license-id"}
    return json.dumps(
        {
            "schema": "nexo.license",
            "version": "1.0",
            "algorithm": "ed25519",
            "key_id": "qa",
            "payload": payload,
            "signature": _b64(
                state.key.sign(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
            ),
        }
    )


def package(state, *, signed=True, marker=True):
    folder = state.data / "updates"
    folder.mkdir(exist_ok=True)
    archive, manifest = folder / "release.zip", folder / "release.json"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("payload/app.txt", "new")
        if marker:
            bundle.writestr(
                f"payload/{updates.MARKER}",
                json.dumps({"schema": "nexo.managed_runtime", "product": "nexo-agent", "version": "9.1.0"}),
            )
    document = {
        "product": "nexo-agent",
        "version": "9.1.0",
        "channel": "stable",
        "platforms": ["any"],
        "architectures": ["any"],
        "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "signed": signed,
    }
    if signed:
        document.update(key_id="qa", signature="placeholder")
        signature = state.key.sign(
            json.dumps(
                _signature_payload(ReleaseManifest.from_object(document)),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        )
        document["signature"] = _b64(signature)
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return archive, manifest


def managed_installation(state, monkeypatch):
    install = state.tmp / "rt"
    install.mkdir()
    (install / "app.txt").write_text("old", encoding="utf-8")
    (install / updates.MARKER).write_text(
        json.dumps({"schema": "nexo.managed_runtime", "product": "nexo-agent", "version": "9.0.0"})
    )
    monkeypatch.setenv(updates.ROOT_ENV, str(install))
    return install


def test_real_signed_license_import_clear_and_no_secret_projection(maintenance):
    state = maintenance
    raw = license_document(state)
    service = default_license_service()
    grant = invoke(state, "license.import", license=raw)
    assert not service.store.license_path.exists() and not service.store.installation_path.exists()
    assert raw not in json.dumps(grant) and "secret-license-id" not in json.dumps(grant)
    approved = invoke(
        state,
        "license.import",
        license=raw,
        approval_id=grant["approval_id"],
        confirmation_token=grant["confirmation_token"],
    )
    assert approved["status"] == "imported" and service.status().edition == "professional"
    assert approve(state, "license.clear")["status"] == "cleared"
    assert not service.store.license_path.exists() and service.status().edition == "free"


@pytest.mark.parametrize("change", ["args", "operation", "turn", "scope", "token", "restart"])
def test_grants_reject_changed_context_or_restart(maintenance, monkeypatch, change):
    state = maintenance
    raw = license_document(state)
    grant = invoke(state, "license.import", license=raw)
    kwargs = {"license": raw, "approval_id": grant["approval_id"], "confirmation_token": grant["confirmation_token"]}
    operation = "license.import"
    if change == "args":
        kwargs["license"] = raw + " "
    elif change == "operation":
        operation = "license.clear"
        kwargs.pop("license")
        kwargs["confirmation_token"] = "CONFIRM-CLEAR-LICENSE"
    elif change == "turn":
        state.session._turn_seq += 1
    elif change == "scope":
        state.scope[0] = replace(state.scope[0], primary_working_directory=state.tmp / "other")
    elif change == "token":
        kwargs["confirmation_token"] = "wrong"
    else:
        monkeypatch.setattr(actions, "_GRANTS", HttpActionGrantStore())
    with pytest.raises(ValueError):
        invoke(state, operation, **kwargs)
    assert not default_license_service().store.license_path.exists()


def test_replay_and_cancel_preserve_original_license(maintenance):
    state = maintenance
    approve(state, "license.import", license=license_document(state))
    service = default_license_service()
    before = service.store.license_path.read_bytes()
    # Cancel = never redeem the grant. No mutation is performed while reviewing.
    grant = invoke(state, "license.clear")
    assert service.store.license_path.read_bytes() == before
    args = {"approval_id": grant["approval_id"], "confirmation_token": grant["confirmation_token"]}
    assert invoke(state, "license.clear", **args)["status"] == "cleared"
    with pytest.raises(ValueError):
        invoke(state, "license.clear", **args)


def test_rejected_invalid_license_never_saved_and_error_does_not_echo_input(maintenance):
    state = maintenance
    raw = json.dumps({"key_id": "private-user-secret", "payload": {}})
    grant = invoke(state, "license.import", license=raw)
    handle(
        state.context,
        {
            "type": "diagnostics.action",
            "operation": "license.import",
            "license": raw,
            "approval_id": grant["approval_id"],
            "confirmation_token": grant["confirmation_token"],
        },
    )
    assert state.events[-1]["type"] == "error"
    assert "private-user-secret" not in json.dumps(state.events)
    assert not default_license_service().store.license_path.exists()


def test_offline_check_works_without_configured_installation(maintenance):
    state = maintenance
    package(state)
    listing = invoke(state, "update.list")
    assert not listing["apply_available"] and listing["reason"] == "managed_runtime_not_configured"
    assert listing["packages"][0]["id"] == "release"
    assert invoke(state, "update.check", package_id="release")["status"] == "verified"
    assert invoke(state, "update.apply", package_id="release")["status"] == "unavailable"


def test_signed_apply_restart_and_durable_rollback_preserve_user_data(maintenance, monkeypatch):
    state = maintenance
    install = managed_installation(state, monkeypatch)
    package(state)
    (state.data / "user.txt").write_text("preserved")
    (state.root / "project.txt").write_text("preserved")
    grant = invoke(state, "update.apply", package_id="release")
    assert (install / "app.txt").read_text() == "old"
    assert (
        invoke(
            state,
            "update.apply",
            package_id="release",
            approval_id=grant["approval_id"],
            confirmation_token=grant["confirmation_token"],
        )["status"]
        == "applied"
    )
    assert (install / "app.txt").read_text() == "new"
    # New service instance discovers version/rollback from disk, never process cache.
    monkeypatch.setattr(actions, "_GRANTS", HttpActionGrantStore())
    assert invoke(state, "update.list")["rollback_versions"] == ["9.1.0"]
    assert approve(state, "update.rollback", version="9.1.0")["status"] == "rolled_back"
    assert (install / "app.txt").read_text() == "old"
    assert invoke(state, "update.list")["rollback_versions"] == []
    assert (state.data / "user.txt").read_text() == (state.root / "project.txt").read_text() == "preserved"


@pytest.mark.parametrize(
    "failure", ["unsigned", "missing_marker", "archive_changed", "manifest_changed", "active", "protected", "busy"]
)
def test_update_failures_never_replace_installation(maintenance, monkeypatch, failure):
    state = maintenance
    install = managed_installation(state, monkeypatch)
    archive, manifest = package(state, signed=failure != "unsigned", marker=failure != "missing_marker")
    if failure == "active":
        (install / ".nexo-runtime-active").write_text("active")
        assert invoke(state, "update.apply", package_id="release")["status"] == "unavailable"
    elif failure == "protected":
        monkeypatch.setenv(updates.ROOT_ENV, str(state.root))
        assert invoke(state, "update.apply", package_id="release")["status"] == "unavailable"
    elif failure == "busy":
        state.session.is_busy = lambda: True
        with pytest.raises(ValueError, match="idle"):
            invoke(state, "update.apply", package_id="release")
    else:
        grant = invoke(state, "update.apply", package_id="release")
        if failure == "archive_changed":
            archive.write_bytes(b"changed")
        if failure == "manifest_changed":
            document = json.loads(manifest.read_text())
            document["channel"] = "experimental"
            manifest.write_text(json.dumps(document))
        with pytest.raises((ValueError, KeyError, zipfile.BadZipFile)):
            invoke(
                state,
                "update.apply",
                package_id="release",
                approval_id=grant["approval_id"],
                confirmation_token=grant["confirmation_token"],
            )
    assert (install / "app.txt").read_text() == "old"


@pytest.mark.parametrize(
    "args",
    [
        {"package_id": "../escape"},
        {"package_id": "C:\\file"},
        {"package_id": "release", "path": "/"},
        {"package_id": "release", "license": "secret"},
    ],
)
def test_no_renderer_paths_or_unknown_fields(maintenance, args):
    with pytest.raises((ValueError, OSError)):
        invoke(maintenance, "update.check", **args)


def test_registered_multiplexer_announces_and_reaches_actions(tmp_path, monkeypatch):
    from nexo.project_context import ProjectContextManager

    monkeypatch.setenv(LICENSE_FILE_ENV, str(tmp_path / "license.json"))
    monkeypatch.delenv(updates.ROOT_ENV, raising=False)

    def minimal_engine(root, conversation):
        root.mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
            conversation_scope=ConversationScope(conversation, root),
            project_context=ProjectContextManager(root, ".nexo_data", data_dir_override=root / "d"),
        )

    client = _Client(tmp_path, engine_factory=minimal_engine)
    try:
        result = client.call("diagnostics.action", operation="update.list")[-1]
        assert result["type"] == "diagnostics.action.result", result
        client.mux.handle({"type": "hello"})
        ready = next(event for event in reversed(client.events) if event["type"] == "ready")
        assert ready["capabilities"]["features"]["diagnostics_actions"] == 1
    finally:
        client.mux.close()
