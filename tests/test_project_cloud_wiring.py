from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.http_routes import dispatch_get, dispatch_post
from nexo.model_caller import ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from nexo.ollama_client import ChatClientError
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore
from nexo.project_context import ProjectContextManager


def build_caller(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create().open_as_project(root, data_root=store.data_root)
    store.save(scope)
    resolver = FilesystemScopeResolver(ProjectContextManager(root, ".nexo_data"), scope, store)
    registry = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="local"),
        local_fast=ModelProfile(provider="ollama", model="local"),
        cloud_fallback=ModelProfile(
            provider="openai_compatible_cloud",
            model="cloud",
            base_url="https://api.example.com/v1",
            api_key_env="NEXO_TEST_CLOUD_KEY",
        ),
    )
    monkeypatch.setenv("NEXO_TEST_CLOUD_KEY", "synthetic")
    client = MagicMock()
    client.list_models.return_value = ("local",)
    caller = ModelCaller(
        client=client,
        settings=Settings(workspace_path=root, allow_cloud_fallback=True, ask_before_cloud=False),
        model_registry=registry,
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )
    caller.permission_scope_resolver = resolver
    return caller, store, scope


def test_project_policy_restricts_real_model_candidates(tmp_path, monkeypatch):
    caller, store, scope = build_caller(tmp_path, monkeypatch)
    policies = ProjectCloudPolicyStore(store.data_root)
    # Sin politica guardada el proyecto hereda el opt-in global ya dado.
    assert "cloud_fallback" in dict(caller.model_candidates("local_default", prefer_cloud_fallback=True))
    policies.set(scope, enabled=False, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    assert "cloud_fallback" not in dict(caller.model_candidates("local_default", prefer_cloud_fallback=True))
    policies.set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    assert "cloud_fallback" in dict(caller.model_candidates("local_default", prefer_cloud_fallback=True))
    caller.settings = replace(caller.settings, model_privacy_mode="privacy_strict")
    caller.permission_scope_resolver.conversation_scope = scope.with_permission_mode(
        PermissionMode.AUTOMATIC,
        warning_accepted=True,
    )
    assert "cloud_fallback" not in dict(caller.model_candidates("local_default", prefer_cloud_fallback=True))


def test_policy_http_reconsent_and_health_revocation(tmp_path, monkeypatch):
    caller, store, scope = build_caller(tmp_path, monkeypatch)
    handler = SimpleNamespace(
        engine=SimpleNamespace(conversation_scope=scope, conversation_scope_store=store),
        _json=MagicMock(),
        _read_body=MagicMock(),
    )
    parsed = SimpleNamespace(path="/conversation/cloud-policy")
    dispatch_get(handler, parsed)
    assert handler._json.call_args.args[0] == 200
    handler._read_body.return_value = {"enabled": True}
    dispatch_post(handler, parsed)
    assert handler._json.call_args.args[0] == 409
    handler._read_body.return_value = {"enabled": True, "consent_version": CURRENT_CLOUD_CONSENT_VERSION}
    dispatch_post(handler, parsed)
    assert handler._json.call_args.args[0] == 200
    assert caller._cloud_capability_allowed_for_attempt()
    ProjectCloudPolicyStore(store.data_root).set(scope, enabled=False, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    provider = MagicMock()
    caller.providers.providers["cloud_fallback"] = provider
    assert not caller.providers.health_for_alias("cloud_fallback", force=True).available
    provider.healthcheck.assert_not_called()
    with pytest.raises(ChatClientError, match="Cloud bloqueado"):
        caller._call_profile_and_collect(
            [{"role": "user", "content": "hola"}],
            caller.model_registry.cloud_fallback,
            cloud_grant_expires_at=4102444800.0,
        )
    provider.generate.assert_not_called()


def test_absent_project_policy_inherits_global_optin(tmp_path, monkeypatch):
    caller, store, scope = build_caller(tmp_path, monkeypatch)
    assert caller._cloud_capability_allowed_for_attempt()
    caller.permission_scope_resolver = None
    assert caller._cloud_capability_allowed_for_attempt()
    caller.settings = replace(caller.settings, allow_cloud_fallback=False)
    assert not caller._cloud_capability_allowed_for_attempt()


def test_obsolete_or_unreadable_project_policy_blocks_cloud(tmp_path, monkeypatch):
    caller, store, scope = build_caller(tmp_path, monkeypatch)
    policy_file = ProjectCloudPolicyStore(store.data_root).set(
        scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION
    )
    assert policy_file.configured and caller._cloud_capability_allowed_for_attempt()
    target = store.data_root / "projects" / str(scope.project_id) / "cloud-policy.json"
    target.write_text(target.read_text(encoding="utf-8").replace(CURRENT_CLOUD_CONSENT_VERSION, "2020-01-01.v0"))
    assert not caller._cloud_capability_allowed_for_attempt()
    target.write_text("{no json", encoding="utf-8")
    assert not caller._cloud_capability_allowed_for_attempt()


def test_cloud_profiles_license_gate_applies_at_call_time(tmp_path, monkeypatch):
    """NEXO-2a4.21: un perfil cloud ya configurado no salta el gate de licencia en runtime."""
    from unittest.mock import patch

    from nexo.licensing import LICENSE_ENFORCEMENT_ENV, Entitlements, LicenseService, LicenseSnapshot

    caller, store, scope = build_caller(tmp_path, monkeypatch)
    ProjectCloudPolicyStore(store.data_root).set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    assert caller._cloud_capability_allowed_for_attempt()  # advisory: Free sin enforcement intacto

    def snapshot(cloud: bool) -> LicenseSnapshot:
        return LicenseSnapshot(
            edition="free",
            effective_edition="free",
            status="valid",
            source="mock",
            entitlements=Entitlements(edition="free", features={"cloud_profiles": cloud}),
        )

    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")
    provider = MagicMock()
    caller.providers.providers["cloud_fallback"] = provider
    with patch.object(LicenseService, "status", return_value=snapshot(False)):
        assert not caller._cloud_capability_allowed_for_attempt()
        assert "cloud_fallback" not in dict(caller.model_candidates("local_default", prefer_cloud_fallback=True))
        with pytest.raises(ChatClientError, match="Cloud bloqueado"):
            caller._call_profile_and_collect(
                [{"role": "user", "content": "hola"}],
                caller.model_registry.cloud_fallback,
                cloud_grant_expires_at=4102444800.0,
            )
    provider.generate.assert_not_called()
    with patch.object(LicenseService, "status", return_value=snapshot(True)):
        assert caller._cloud_capability_allowed_for_attempt()
