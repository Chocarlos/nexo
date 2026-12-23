from __future__ import annotations

import threading
from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from nexo.core import ChatbotEngine
from nexo.models import ModelProfile
from nexo.ollama_client import ChatClientError
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore
from tests.test_bridge_graph import _Client


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    result = _Client(tmp_path, engine_factory=factory)
    yield result
    result.mux.close()


def policy(client):
    result = client.call("cloud.policy.get")[-1]
    assert result["type"] == "cloud.policy.changed", result
    return result["policy"]


def set_policy(client, **fields):
    prepared = client.call("cloud.policy.set", prepare=True, **fields)[-1]
    assert prepared["type"] == "cloud.policy.changed", prepared
    return client.call("cloud.policy.set", **fields, **prepared["policy"]["confirmation"])


def test_prepare_policy_preserves_current_consent_until_confirmed(client):
    previous = policy(client)
    fields = {"enabled": True, "consent_version": CURRENT_CLOUD_CONSENT_VERSION}
    prepared = client.call("cloud.policy.set", prepare=True, **fields)[-1]
    assert prepared["type"] == "cloud.policy.changed"
    assert policy(client) == previous
    assert client.call("cloud.policy.set", **fields)[-1]["type"] == "error"
    assert policy(client) == previous
    committed = client.call("cloud.policy.set", **fields, **prepared["policy"]["confirmation"])[-1]
    assert committed["policy"]["enabled"] is True
    assert client.call("cloud.policy.set", **fields, **prepared["policy"]["confirmation"])[-1]["type"] == "error"


def test_bridge_policy_restores_the_store_used_by_real_model_caller(client, tmp_path):
    initial = policy(client)
    assert initial["inherits_global"] and not initial["configured"]
    engine = client.engines["a"]
    caller = engine.model_caller
    caller.settings = replace(caller.settings, allow_cloud_fallback=True, model_privacy_mode="balanced")
    assert caller._project_cloud_allowed()
    blocked = set_policy(client, enabled=False, consent_version=initial["current_consent_version"])[-1]
    assert blocked["type"] == "cloud.policy.changed", blocked
    assert blocked["policy"]["configured"] and not caller._project_cloud_allowed()
    provider = MagicMock()
    caller.providers.providers["cloud_fallback"] = provider
    with pytest.raises(ChatClientError, match="Cloud bloqueado"):
        caller._call_profile_and_collect(
            [{"role": "user", "content": "controlled"}],
            ModelProfile(provider="openai_compatible_cloud", model="cloud", base_url="https://example.com/v1"),
            cloud_grant_expires_at=4102444800.0,
        )
    provider.generate.assert_not_called()
    permitted = set_policy(
        client,
        enabled=True,
        consent_version=initial["current_consent_version"],
        project_id=initial["project_id"],
    )[-1]
    assert permitted["type"] == "cloud.policy.changed", permitted
    assert caller._project_cloud_allowed()
    restored = ChatbotEngine.create_for_conversation(
        conversation_id="a", data_root=tmp_path / "data", resume_jobs=False
    )
    saved = ProjectCloudPolicyStore(tmp_path / "data").load(restored.conversation_scope)
    assert saved.enabled and saved.configured and not saved.requires_reconsent
    # Project permission never relaxes the independent global gate.
    caller.settings = replace(caller.settings, allow_cloud_fallback=False)
    assert not caller._cloud_capability_allowed_for_attempt()
    caller.settings = replace(caller.settings, allow_cloud_fallback=True, model_privacy_mode="privacy_strict")
    assert not caller._cloud_capability_allowed_for_attempt()


@pytest.mark.parametrize(
    "args",
    [
        {"enabled": "true", "consent_version": CURRENT_CLOUD_CONSENT_VERSION},
        {"enabled": True},
        {"enabled": True, "consent_version": "obsolete"},
        {"enabled": True, "consent_version": CURRENT_CLOUD_CONSENT_VERSION, "project_id": "0" * 24},
        {"enabled": False, "consent_version": CURRENT_CLOUD_CONSENT_VERSION, "permission_mode": "automatic"},
    ],
)
def test_policy_rejects_invalid_consent_scope_and_permission_fields(client, args):
    original = policy(client)
    result = client.call("cloud.policy.set", **args)[-1]
    assert (result["type"], result["id"], result["conversation_id"]) == ("error", "request", "a")
    assert policy(client) == original


def test_failure_does_not_announce_persisted_consent(client, monkeypatch):
    original = policy(client)

    def fail(*args, **kwargs):
        raise OSError("controlled policy failure")

    monkeypatch.setattr("nexo.project_cloud_policy.write_private_text", fail)
    result = set_policy(client, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)[-1]
    assert result["type"] == "error"
    assert policy(client) == original


def test_busy_turn_cannot_change_project_consent(client, monkeypatch):
    initial = policy(client)
    entered, release = threading.Event(), threading.Event()

    def turn(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return "done"

    monkeypatch.setattr(client.engines["a"], "_process_turn", turn)
    client.mux.handle({"type": "chat", "id": "chat", "conversation_id": "a", "text": "Consulta"})
    try:
        assert entered.wait(5)
        result = client.call("cloud.policy.set", enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)[-1]
        assert result["type"] == "busy", result
        assert (
            not ProjectCloudPolicyStore(client.engines["a"].conversation_scope_store.data_root)
            .load(client.engines["a"].conversation_scope)
            .configured
        )
    finally:
        release.set()
    assert initial["inherits_global"]


def test_stale_engine_cannot_grant_consent_for_another_project(client, tmp_path):
    original = policy(client)
    engine = client.engines["a"]
    other = tmp_path / "other"
    other.mkdir()
    changed = engine.conversation_scope.open_as_project(other, data_root=tmp_path / "data")
    engine.conversation_scope_store.save(changed)
    result = client.call(
        "cloud.policy.set",
        enabled=True,
        consent_version=CURRENT_CLOUD_CONSENT_VERSION,
        project_id=original["project_id"],
    )[-1]
    assert result["type"] == "error", result
    assert not ProjectCloudPolicyStore(tmp_path / "data").load(changed).configured


def test_project_revocation_is_observed_by_another_live_conversation(client, tmp_path):
    initial = policy(client)
    first = client.engines["a"]
    second = ChatbotEngine.create_for_conversation(
        conversation_id="b",
        data_root=tmp_path / "data",
        primary_working_directory=first.conversation_scope.primary_working_directory,
        open_as_project=True,
        resume_jobs=False,
    )
    assert second.conversation_scope.project_id == initial["project_id"]
    allowed = set_policy(client, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)[-1]
    assert allowed["type"] == "cloud.policy.changed"
    assert second.model_caller._project_cloud_allowed()
    blocked = set_policy(client, enabled=False, consent_version=CURRENT_CLOUD_CONSENT_VERSION)[-1]
    assert blocked["type"] == "cloud.policy.changed"
    assert not second.model_caller._project_cloud_allowed()


def test_unwired_peer_does_not_announce_policy_controls(tmp_path):
    client = _Client(tmp_path, wired=False)
    try:
        client.mux.handle({"type": "hello"})
        ready = next(event for event in client.events if event["type"] == "ready")
        assert "project_cloud_policy" not in ready["capabilities"]["features"]
    finally:
        client.mux.close()
