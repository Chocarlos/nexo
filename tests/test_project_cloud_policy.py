from __future__ import annotations

import json
from dataclasses import replace

import pytest

from nexo.conversation_scope import ConversationScopeStore
from nexo.project_cloud_policy import (
    CURRENT_CLOUD_CONSENT_VERSION,
    ProjectCloudPolicyStore,
)


def _project_scope(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    scopes = ConversationScopeStore(tmp_path / "data")
    created = scopes.create("conversation-a")
    return scopes.update(created.conversation_id, lambda scope: scope.open_as_project(workspace))


def test_cloud_is_disabled_without_project_or_prior_consent(tmp_path) -> None:
    scopes = ConversationScopeStore(tmp_path / "data")
    scope = scopes.create("conversation-a")
    store = ProjectCloudPolicyStore(tmp_path / "data")

    without_project = store.load(scope)
    assert without_project.available is False
    assert without_project.enabled is False

    project_scope = scopes.update(
        scope.conversation_id,
        lambda current: current.open_as_project(tmp_path),
    )
    initial = store.load(project_scope)
    assert initial.available is True
    assert initial.enabled is False


def test_cloud_consent_is_shared_by_project_versioned_and_revocable(tmp_path) -> None:
    scope = _project_scope(tmp_path)
    scopes = ConversationScopeStore(tmp_path / "data")
    sibling = scopes.create("conversation-b")
    sibling = scopes.update(
        sibling.conversation_id,
        lambda current: current.open_as_project(tmp_path / "workspace"),
    )
    store = ProjectCloudPolicyStore(tmp_path / "data")

    enabled = store.set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    assert enabled.enabled is True
    assert enabled.accepted_at
    assert store.load(scope).enabled is True
    assert store.load(sibling).enabled is True

    disabled = store.set(scope, enabled=False, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    assert disabled.enabled is False
    assert disabled.accepted_at == enabled.accepted_at
    assert store.load(scope).enabled is False


def test_cloud_consent_rejects_stale_version_and_fails_closed_on_tamper(tmp_path) -> None:
    scope = _project_scope(tmp_path)
    store = ProjectCloudPolicyStore(tmp_path / "data")

    with pytest.raises(ValueError, match="vigente"):
        store.set(scope, enabled=True, consent_version="old")

    store.set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    target = store.projects_root / str(scope.project_id) / "cloud-policy.json"
    payload = json.loads(target.read_text(encoding="utf-8"))
    payload["project_id"] = "0" * 24
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="no pertenece"):
        store.load(scope)


def test_cloud_policy_rejects_invalid_scope_and_non_boolean_updates(tmp_path) -> None:
    store = ProjectCloudPolicyStore(tmp_path / "data")
    scopes = ConversationScopeStore(tmp_path / "data")
    scope = scopes.create("conversation-a")
    with pytest.raises(ValueError, match="proyecto abierto"):
        store.set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    with pytest.raises(TypeError, match="booleano"):
        store.set(scope, enabled=1, consent_version=CURRENT_CLOUD_CONSENT_VERSION)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="ConversationScope"):
        store.load(object())  # type: ignore[arg-type]

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project = scopes.update(scope.conversation_id, lambda current: current.open_as_project(workspace))
    with pytest.raises(ValueError, match="project_id"):
        store.load(replace(project, project_id="invalid"))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("schema", "other", "Schema"),
        ("schema_version", True, "Version"),
        ("enabled", 1, "enabled"),
        ("consent_version", "  ", "consent_version"),
        ("accepted_at", "not-a-timeZ", "Timestamp"),
        ("updated_at", None, "Timestamp"),
        ("accepted_at", None, "requiere accepted_at"),
    ],
)
def test_cloud_policy_rejects_corrupt_persisted_contract(tmp_path, field: str, value: object, message: str) -> None:
    scope = _project_scope(tmp_path)
    store = ProjectCloudPolicyStore(tmp_path / "data")
    store.set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    target = store.projects_root / str(scope.project_id) / "cloud-policy.json"
    payload = json.loads(target.read_text(encoding="utf-8"))
    payload[field] = value
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        store.load(scope)


def test_cloud_policy_rejects_extra_fields_invalid_json_and_root_replacement(tmp_path) -> None:
    scope = _project_scope(tmp_path)
    store = ProjectCloudPolicyStore(tmp_path / "data")
    store.set(scope, enabled=True, consent_version=CURRENT_CLOUD_CONSENT_VERSION)
    target = store.projects_root / str(scope.project_id) / "cloud-policy.json"
    payload = json.loads(target.read_text(encoding="utf-8"))
    payload["unexpected"] = True
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="campos invalidos"):
        store.load(scope)

    target.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="persistida invalida"):
        store.load(scope)

    store.projects_root.rename(store.data_root / "projects-old")
    with pytest.raises(ValueError, match="root privado"):
        store.load(scope)
