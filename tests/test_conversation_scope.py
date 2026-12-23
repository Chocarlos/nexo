from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

import nexo.conversation_scope as conversation_scope_module
from nexo.contracts import ReasoningEffort
from nexo.conversation_scope import (
    CONVERSATION_SCOPE_SCHEMA,
    CONVERSATION_SCOPE_VERSION,
    DEFAULT_CONVERSATION_TITLE,
    NETWORK_ACCESS_LEVELS,
    ConversationScope,
    ConversationScopeStore,
    PermissionMode,
    parse_network_access,
)


def test_permission_mode_parse_falls_back_safely() -> None:
    assert PermissionMode.parse("invalid") is PermissionMode.ASK
    assert PermissionMode.parse("invalid", default=PermissionMode.ACCEPT_EDITS) is PermissionMode.ACCEPT_EDITS


def test_working_directories_can_be_removed_without_changing_unrelated_scope(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    primary = tmp_path / "primary"
    additional = tmp_path / "additional"
    primary.mkdir()
    additional.mkdir()
    scope = store.create("remove-directories").open_as_project(primary, data_root=store.data_root)
    scope = scope.with_additional_working_directory(additional)

    without_additional = scope.without_working_directory(additional)
    without_primary = without_additional.without_working_directory(primary)

    assert without_additional.project_id == scope.project_id
    assert without_additional.additional_working_directories == ()
    assert without_primary.primary_working_directory is None
    assert without_primary.project_id is None
    assert scope.close_project().project_id is None


def test_new_conversation_starts_without_project_and_in_ask_mode(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")

    scope = store.create("conversation-1")

    assert scope.conversation_id == "conversation-1"
    assert scope.permission_mode is PermissionMode.ASK
    assert scope.project_id is None
    assert scope.primary_working_directory is None
    assert scope.additional_working_directories == ()
    assert scope.title == DEFAULT_CONVERSATION_TITLE
    assert scope.reasoning_effort is ReasoningEffort.MEDIUM
    assert scope.model_target_id == "auto"
    assert scope.archived_at is None
    assert scope.created_at == scope.updated_at
    assert datetime.fromisoformat(scope.created_at.replace("Z", "+00:00")).tzinfo is timezone.utc
    assert scope.schema_version == CONVERSATION_SCOPE_VERSION == 2
    assert scope.scratch_directory.is_dir()
    assert scope.scratch_directory.is_relative_to(store.data_root)
    assert scope.scratch_directory != store.data_root


def test_reopened_conversation_restores_automatic_and_working_directories(tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    additional = tmp_path / "additional"
    primary.mkdir()
    additional.mkdir()
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("conversation-2")
    scope = scope.with_primary_working_directory(primary)
    scope = scope.with_additional_working_directory(additional)
    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    store.save(scope)

    restored = ConversationScopeStore(store.data_root).load("conversation-2")

    assert restored.permission_mode is PermissionMode.AUTOMATIC
    assert restored.automatic_warning_accepted is True
    assert restored.primary_working_directory == primary.resolve()
    assert restored.additional_working_directories == (additional.resolve(),)


def test_automatic_warning_acceptance_is_permanent_for_the_conversation(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("warning-once")

    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    scope = scope.with_permission_mode(PermissionMode.ASK)
    scope = scope.with_permission_mode(PermissionMode.ACCEPT_EDITS)
    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC)

    assert scope.permission_mode is PermissionMode.AUTOMATIC
    assert scope.automatic_warning_accepted is True


def test_automatic_warning_requires_an_exact_bool_and_cannot_be_bypassed(tmp_path: Path) -> None:
    scope = ConversationScopeStore(tmp_path / "nexo-data").create("strict-warning")

    with pytest.raises(ValueError, match="advertencia reforzada"):
        scope.with_permission_mode(PermissionMode.AUTOMATIC)
    for truthy_non_bool in (1, "true", [True]):
        with pytest.raises(TypeError, match="debe ser bool"):
            scope.with_permission_mode(
                PermissionMode.AUTOMATIC,
                warning_accepted=truthy_non_bool,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="debe ser bool"):
        replace(scope, automatic_warning_accepted=1)
    with pytest.raises(ValueError, match="advertencia reforzada"):
        replace(scope, permission_mode=PermissionMode.AUTOMATIC)


def test_v1_positional_constructor_arguments_keep_their_original_meaning(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    primary = tmp_path / "primary"
    additional = tmp_path / "additional"
    scratch.mkdir()

    scope = ConversationScope(
        "positional-v1",
        scratch,
        "project-id",
        primary,
        (additional,),
        PermissionMode.ACCEPT_EDITS,
        True,
        ("search-id",),
        "job-id",
        1,
    )

    assert scope.project_id == "project-id"
    assert scope.primary_working_directory == primary
    assert scope.additional_working_directories == (additional,)
    assert scope.permission_mode is PermissionMode.ACCEPT_EDITS
    assert scope.active_search_ids == ("search-id",)
    assert scope.interrupted_job_id == "job-id"
    assert scope.schema_version == CONVERSATION_SCOPE_VERSION
    assert scope.title == DEFAULT_CONVERSATION_TITLE


def test_persisted_automatic_without_warning_acceptance_fails_safe_to_ask(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("tampered-automatic")
    payload = scope.to_dict()
    payload["permission_mode"] = "automatic"
    payload["automatic_warning_accepted"] = False
    store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

    restored = store.load(scope.conversation_id)

    assert restored.permission_mode is PermissionMode.ASK
    assert restored.automatic_warning_accepted is False


@pytest.mark.parametrize("forged_consent", ["false", "true", 1, 0, None, []])
def test_persisted_non_boolean_warning_consent_never_enables_automatic(
    tmp_path: Path,
    forged_consent: object,
) -> None:
    store = ConversationScopeStore(tmp_path / f"nexo-data-{type(forged_consent).__name__}")
    scope = store.create("forged-consent")
    payload = scope.to_dict()
    payload["permission_mode"] = "automatic"
    payload["automatic_warning_accepted"] = forged_consent
    store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

    restored = store.load(scope.conversation_id)

    assert restored.permission_mode is PermissionMode.ASK
    assert restored.automatic_warning_accepted is False


def test_missing_working_directory_is_preserved_but_reported_unavailable(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("conversation-3").with_primary_working_directory(missing)
    store.save(scope)

    restored = store.load("conversation-3")

    statuses = restored.working_directory_statuses()
    assert statuses[0].path == missing.resolve()
    assert statuses[0].available is False
    assert restored.primary_working_directory == missing.resolve()


def test_legacy_technical_electron_directory_is_never_migrated_as_project(tmp_path: Path) -> None:
    data_root = tmp_path / "AppData" / "Roaming" / "nexo-desktop"
    store = ConversationScopeStore(data_root)
    scope_file = store.scope_file("legacy")
    scope_file.parent.mkdir(parents=True, exist_ok=True)
    scope_file.write_text(
        json.dumps(
            {
                "schema_version": 0,
                "conversation_id": "legacy",
                "project_id": "wrong-project",
                "primary_working_directory": str(data_root),
                "project_selected_explicitly": True,
                "permission_mode": "automatic",
            }
        ),
        encoding="utf-8",
    )

    migrated = store.load("legacy")

    assert migrated.permission_mode is PermissionMode.ASK
    assert migrated.project_id is None
    assert migrated.primary_working_directory is None
    assert migrated.scratch_directory != data_root.resolve()


def test_legacy_explicit_existing_project_is_preserved_but_permission_resets(tmp_path: Path) -> None:
    project = tmp_path / "explicit-project"
    project.mkdir()
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope_file = store.scope_file("legacy-project")
    scope_file.parent.mkdir(parents=True, exist_ok=True)
    scope_file.write_text(
        json.dumps(
            {
                "schema_version": 0,
                "conversation_id": "legacy-project",
                "project_id": "explicit-id",
                "primary_working_directory": str(project),
                "project_selected_explicitly": True,
                "permission_mode": "automatic",
            }
        ),
        encoding="utf-8",
    )

    migrated = store.load("legacy-project")

    assert migrated.permission_mode is PermissionMode.ASK
    assert migrated.project_id == "explicit-id"
    assert migrated.primary_working_directory == project.resolve()


def test_atomic_updates_from_separate_store_instances_preserve_both_changes(tmp_path: Path) -> None:
    data_root = tmp_path / "nexo-data"
    first = ConversationScopeStore(data_root)
    second = ConversationScopeStore(data_root)
    first.create("concurrent")

    with ThreadPoolExecutor(max_workers=2) as pool:
        permission = pool.submit(
            first.update,
            "concurrent",
            lambda current: current.with_permission_mode(
                PermissionMode.AUTOMATIC,
                warning_accepted=True,
            ),
        )
        interrupted = pool.submit(
            second.update,
            "concurrent",
            lambda current: replace(current, interrupted_job_id="job-1"),
        )
        permission.result()
        interrupted.result()

    restored = first.load("concurrent")
    assert restored.permission_mode is PermissionMode.AUTOMATIC
    assert restored.automatic_warning_accepted is True
    assert restored.interrupted_job_id == "job-1"


def test_v1_migration_preserves_fields_and_is_idempotent(tmp_path: Path) -> None:
    project = tmp_path / "project"
    additional = tmp_path / "additional"
    project.mkdir()
    additional.mkdir()
    store = ConversationScopeStore(tmp_path / "nexo-data")
    target = store.scope_file("from-v1")
    target.parent.mkdir(parents=True)
    target.write_text(
        json.dumps(
            {
                "schema": CONVERSATION_SCOPE_SCHEMA,
                "schema_version": 1,
                "conversation_id": "from-v1",
                "project_id": "project-id",
                "primary_working_directory": str(project),
                "additional_working_directories": [str(additional)],
                "permission_mode": "automatic",
                "automatic_warning_accepted": True,
                "active_search_ids": ["search-1"],
                "interrupted_job_id": "job-1",
            }
        ),
        encoding="utf-8",
    )

    migrated = store.load("from-v1")
    first_payload = target.read_text(encoding="utf-8")
    reloaded = store.load("from-v1")

    assert migrated == reloaded
    assert target.read_text(encoding="utf-8") == first_payload
    assert migrated.project_id == "project-id"
    assert migrated.primary_working_directory == project.resolve()
    assert migrated.additional_working_directories == (additional.resolve(),)
    assert migrated.permission_mode is PermissionMode.AUTOMATIC
    assert migrated.active_search_ids == ("search-1",)
    assert migrated.interrupted_job_id == "job-1"
    assert migrated.title == DEFAULT_CONVERSATION_TITLE
    assert migrated.created_at == migrated.updated_at
    assert migrated.reasoning_effort is ReasoningEffort.MEDIUM
    assert migrated.model_target_id == "auto"
    assert json.loads(first_payload)["schema_version"] == 2


def test_v1_migration_failure_leaves_original_payload_intact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    target = store.scope_file("migration-failure")
    target.parent.mkdir(parents=True)
    original = json.dumps(
        {
            "schema": CONVERSATION_SCOPE_SCHEMA,
            "schema_version": 1,
            "conversation_id": "migration-failure",
            "permission_mode": "ask",
        }
    )
    target.write_text(original, encoding="utf-8")

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("fallo inyectado")

    monkeypatch.setattr(conversation_scope_module, "write_private_text", fail_write)

    with pytest.raises(OSError, match="fallo inyectado"):
        store.load("migration-failure")

    assert target.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("effort", list(ReasoningEffort))
def test_v2_roundtrip_accepts_all_reasoning_efforts(tmp_path: Path, effort: ReasoningEffort) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create(f"effort-{effort.value}").with_reasoning_effort(effort)
    scope = scope.with_model_target("ollama:qwen3:8b")
    store.save(scope)

    restored = store.load(scope.conversation_id)

    assert restored.reasoning_effort is effort
    assert restored.model_target_id == "ollama:qwen3:8b"
    assert restored.to_dict()["schema_version"] == 2


@pytest.mark.parametrize(
    "model_target",
    [
        "",
        "ollama",
        "unknown:model",
        "none:model",
        "ollama:",
        "ollama:model with space",
        "https://x",
        "ollama:https://example.invalid/model",
        "ollama:file:/etc/passwd",
        "ollama:data:text/plain",
        "ollama:model\x7fsecret",
        "ollama:model\n",
        "\tollama:model",
    ],
)
def test_model_target_rejects_arbitrary_values(tmp_path: Path, model_target: str) -> None:
    scope = ConversationScopeStore(tmp_path / "nexo-data").create("invalid-model")

    with pytest.raises(ValueError, match="model_target_id invalido"):
        scope.with_model_target(model_target)


def test_v2_load_rejects_invalid_effort_without_rewriting(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("invalid-effort")
    payload = scope.to_dict()
    payload["reasoning_effort"] = "turbo"
    rendered = json.dumps(payload)
    store.scope_file(scope.conversation_id).write_text(rendered, encoding="utf-8")

    with pytest.raises(ValueError, match="reasoning_effort invalido"):
        store.load(scope.conversation_id)

    assert store.scope_file(scope.conversation_id).read_text(encoding="utf-8") == rendered


def test_v2_load_rejects_missing_or_mismatched_persisted_id(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("identity")

    for persisted_id in (None, "IDENTITY", "other"):
        payload = scope.to_dict()
        if persisted_id is None:
            payload.pop("conversation_id")
        else:
            payload["conversation_id"] = persisted_id
        store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ValueError, match="conversation_id persistido no coincide"):
            store.load(scope.conversation_id)

    store.scope_file(scope.conversation_id).write_text(json.dumps(scope.to_dict()), encoding="utf-8")
    assert store.load("identity").conversation_id == "identity"


@pytest.mark.parametrize("invalid_version", [True, "2", 2.0, 2.9, -1, 3])
def test_scope_schema_version_requires_a_non_boolean_integer(
    tmp_path: Path,
    invalid_version: object,
) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("strict-schema-version")
    payload = scope.to_dict()
    payload["schema_version"] = invalid_version
    rendered = json.dumps(payload)
    store.scope_file(scope.conversation_id).write_text(rendered, encoding="utf-8")

    with pytest.raises(ValueError, match="schema_version"):
        store.load(scope.conversation_id)

    assert store.scope_file(scope.conversation_id).read_text(encoding="utf-8") == rendered


@pytest.mark.parametrize("invalid_schema", [None, True, [CONVERSATION_SCOPE_SCHEMA]])
def test_v2_scope_schema_requires_the_exact_string(tmp_path: Path, invalid_schema: object) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("strict-schema")
    payload = scope.to_dict()
    if invalid_schema is None:
        payload.pop("schema")
    else:
        payload["schema"] = invalid_schema
    store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="Schema de ConversationScope"):
        store.load(scope.conversation_id)


def test_missing_version_is_only_allowed_for_schema_less_v0_payload(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("missing-version")
    payload = scope.to_dict()
    payload.pop("schema_version")
    store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="schema_version"):
        store.load(scope.conversation_id)


def test_scope_store_rolls_back_directory_when_initial_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("fallo inicial")

    monkeypatch.setattr(conversation_scope_module, "write_private_text", fail_write)
    with pytest.raises(OSError, match="fallo inicial"):
        store.create("rollback-write")

    assert not store.conversation_dir("rollback-write").exists()


def test_update_bumps_timestamp_strictly_when_transform_uses_replace(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    original = store.create("timestamp")

    updated = store.update(
        original.conversation_id,
        lambda current: replace(current, interrupted_job_id="job-2"),
    )

    assert updated.created_at == original.created_at
    assert updated.updated_at > original.updated_at


# ───────────────────────── network_access (/web) ─────────────────────────


def test_network_access_is_off_by_default_and_listed_in_to_dict(tmp_path: Path) -> None:
    scope = ConversationScopeStore(tmp_path / "nexo-data").create("net-default")

    assert scope.network_access == "off"
    assert scope.to_dict()["network_access"] == "off"
    assert NETWORK_ACCESS_LEVELS == ("off", "docs", "todo")


@pytest.mark.parametrize("level", NETWORK_ACCESS_LEVELS)
def test_network_access_roundtrips_through_disk(tmp_path: Path, level: str) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create(f"net-{level}")

    store.save(scope.with_network_access(level))

    assert store.load(scope.conversation_id).network_access == level


@pytest.mark.parametrize("raw", ["", "  ", "internet", "TODO!", None, 3, ["todo"], "docs "])
def test_persisted_network_access_is_read_tolerantly_and_fails_closed(tmp_path: Path, raw: object) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("net-tolerant")
    payload = scope.to_dict()
    payload["network_access"] = raw
    store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

    restored = store.load(scope.conversation_id)

    # "docs " con espacio sobrante se normaliza; todo lo demas desconocido cae a apagado, nunca a abierto.
    assert restored.network_access == ("docs" if raw == "docs " else "off")


def test_a_scope_file_without_the_field_loads_as_off(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = store.create("net-legacy-file")
    payload = scope.to_dict()
    del payload["network_access"]
    store.scope_file(scope.conversation_id).write_text(json.dumps(payload), encoding="utf-8")

    assert store.load(scope.conversation_id).network_access == "off"


@pytest.mark.parametrize(("raw", "expected"), [("TODO", "todo"), ("Docs", "docs"), ("apagado", "off"), ("all", "todo")])
def test_with_network_access_accepts_aliases(tmp_path: Path, raw: str, expected: str) -> None:
    scope = ConversationScopeStore(tmp_path / "nexo-data").create("net-alias")

    assert scope.with_network_access(raw).network_access == expected


@pytest.mark.parametrize("raw", ["", "internet", "nunca"])
def test_with_network_access_rejects_unknown_levels(tmp_path: Path, raw: str) -> None:
    scope = ConversationScopeStore(tmp_path / "nexo-data").create("net-invalid")

    with pytest.raises(ValueError, match="network_access invalido"):
        scope.with_network_access(raw)
    with pytest.raises(ValueError, match="network_access invalido"):
        replace(scope, network_access="internet")


def test_changing_network_access_bumps_the_timestamp_and_same_value_does_not(tmp_path: Path) -> None:
    scope = ConversationScopeStore(tmp_path / "nexo-data").create("net-timestamp")

    changed = scope.with_network_access("docs")

    assert changed.updated_at > scope.updated_at
    assert changed.with_network_access("docs") is changed


def test_parse_network_access_default_is_overridable() -> None:
    assert parse_network_access("zzz") == "off"
    assert parse_network_access("zzz", default="") == ""
