from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

import nexo.conversation_catalog as catalog_module
from nexo.contracts import ReasoningEffort
from nexo.conversation_catalog import (
    CATALOG_SCHEMA,
    CATALOG_VERSION,
    ConversationCatalog,
    ConversationDeleteContext,
    ConversationDeletionPendingError,
    ConversationRuntimeStatus,
    ConversationSummary,
    UnsafeConversationDeleteError,
)
from nexo.conversation_scope import DEFAULT_CONVERSATION_TITLE, ConversationScopeStore, PermissionMode


class _RecordingCleanupHook:
    hook_id = "attachments"

    def __init__(self) -> None:
        self.calls: list[ConversationDeleteContext] = []

    def cleanup(self, context: ConversationDeleteContext) -> None:
        self.calls.append(context)


class _FailOnceCleanupHook(_RecordingCleanupHook):
    hook_id = "fail_once"

    def cleanup(self, context: ConversationDeleteContext) -> None:
        self.calls.append(context)
        if len(self.calls) == 1:
            raise OSError("fallo parcial")


def _seed_pending_deletion(
    catalog: ConversationCatalog,
    target: ConversationSummary,
    *,
    phase: str,
    deletion_id: str = "a" * 32,
) -> catalog_module._DeletionRecord:
    record = catalog_module._DeletionRecord(
        deletion_id=deletion_id,
        conversation_id=target.conversation_id,
        quarantine_name=f".{target.conversation_id}.{deletion_id}.deleting",
        expected_updated_at=target.updated_at,
        hook_ids=(),
        phase=phase,
    )
    catalog._state.deletions[target.conversation_id] = record
    catalog._save_state()
    return record


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"status": 1, "queued_position": None},
        {"status": "queued", "queued_position": True},
        {"status": "queued", "queued_position": 0},
        {"status": "idle", "queued_position": 1},
    ],
)
def test_runtime_entry_parser_rejects_corrupt_persisted_states(payload: object) -> None:
    with pytest.raises(ValueError):
        catalog_module._RuntimeEntry.from_dict(payload)


def _valid_deletion_payload() -> dict[str, object]:
    conversation_id = "conversation-a"
    deletion_id = "a" * 32
    return {
        "deletion_id": deletion_id,
        "conversation_id": conversation_id,
        "quarantine_name": f".{conversation_id}.{deletion_id}.deleting",
        "expected_updated_at": "2026-07-16T00:00:00+00:00",
        "hook_ids": ["attachments"],
        "completed_hook_ids": [],
        "phase": "intent",
        "quarantine_identity": None,
    }


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {**_valid_deletion_payload(), "conversation_id": "../escape"},
        {**_valid_deletion_payload(), "deletion_id": "short"},
        {**_valid_deletion_payload(), "quarantine_name": "wrong"},
        {**_valid_deletion_payload(), "phase": "unknown"},
        {**_valid_deletion_payload(), "hook_ids": ["bad/hook"]},
        {**_valid_deletion_payload(), "completed_hook_ids": ["other"]},
        {**_valid_deletion_payload(), "quarantine_identity": [1, 2, 3]},
        {**_valid_deletion_payload(), "phase": "purging", "quarantine_identity": None},
        {
            **_valid_deletion_payload(),
            "phase": "purging",
            "quarantine_identity": [1, 2, 3],
            "completed_hook_ids": [],
        },
    ],
)
def test_deletion_record_parser_rejects_forged_journal(payload: object) -> None:
    with pytest.raises(ValueError):
        catalog_module._DeletionRecord.from_dict(payload)


@pytest.mark.parametrize(
    "value",
    [None, "bad", [""], [" spaced "], ["duplicate", "duplicate"]],
)
def test_catalog_persistence_helpers_reject_invalid_lists(value: object) -> None:
    with pytest.raises(ValueError):
        catalog_module._safe_string_tuple(value)


@pytest.mark.parametrize("value", [[], [1, 2], [1, 2, -1], [1, 2, True]])
def test_catalog_persistence_helpers_reject_invalid_path_identity(value: object) -> None:
    with pytest.raises(ValueError):
        catalog_module._optional_path_identity(value)


@pytest.mark.parametrize("value", [None, "", " spaced "])
def test_catalog_persistence_helpers_reject_invalid_required_string(value: object) -> None:
    with pytest.raises(ValueError):
        catalog_module._required_string({"field": value}, "field")


@pytest.mark.parametrize(
    "mutation",
    [
        lambda payload: payload.update(extra=True),
        lambda payload: payload.update(schema="bad"),
        lambda payload: payload.update(schema_version=True),
        lambda payload: payload.update(active_conversation_id="../escape"),
        lambda payload: payload.update(runtime=[]),
        lambda payload: payload.update(deletions=[]),
        lambda payload: payload.update(runtime={"../escape": {"status": "idle", "queued_position": None}}),
        lambda payload: payload.update(deletions={"../escape": _valid_deletion_payload()}),
    ],
)
def test_catalog_corruption_is_preserved_and_blocks_destructive_actions(
    tmp_path: Path,
    mutation,
) -> None:
    data_root = tmp_path / "data"
    store = ConversationScopeStore(data_root)
    store.create("conversation-a")
    state_file = data_root / "conversation_catalog.json"
    payload: dict[str, object] = {
        "schema": CATALOG_SCHEMA,
        "schema_version": CATALOG_VERSION,
        "active_conversation_id": None,
        "runtime": {},
        "deletions": {},
    }
    mutation(payload)
    state_file.write_text(json.dumps(payload), encoding="utf-8")

    catalog = ConversationCatalog(store)

    assert catalog.get("conversation-a").conversation_id == "conversation-a"
    assert list(data_root.glob("conversation_catalog.json.*.corrupt"))
    with pytest.raises(UnsafeConversationDeleteError, match="reconciliacion"):
        catalog.delete(
            "conversation-a",
            confirmed=True,
            expected_updated_at=store.load("conversation-a").updated_at,
        )


def test_catalog_salvages_only_valid_deletion_records() -> None:
    valid = _valid_deletion_payload()
    payload = {
        "deletions": {
            "conversation-a": valid,
            "wrong-key": {**valid, "conversation_id": "conversation-a"},
            3: valid,
            "broken": None,
        }
    }
    recovered = catalog_module._salvage_deletions(payload)
    assert tuple(recovered) == ("conversation-a",)
    assert catalog_module._salvage_deletions(None) == {}


def test_create_defaults_and_typed_summary(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))

    summary = catalog.create("new-conversation")

    assert summary.conversation_id == "new-conversation"
    assert summary.permission_mode is PermissionMode.ASK
    assert summary.reasoning_effort is ReasoningEffort.MEDIUM
    assert summary.model_target_id == "auto"
    assert summary.project_id is None
    assert summary.primary_working_directory is None
    assert summary.runtime_status is ConversationRuntimeStatus.IDLE
    assert summary.queued_position is None
    assert catalog.active_conversation_id is None
    with pytest.raises(FrozenInstanceError):
        summary.title = "otro"  # type: ignore[misc]


class _CountingTitleGenerator:
    local_only = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def generate_title(self, first_message: str) -> str:
        self.calls.append(first_message)
        return "No debe usarse"


def test_create_with_explicit_title_sanitizes_without_calling_generator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generator = _CountingTitleGenerator()
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(
        store,
        title_generator=generator,
    )

    def unexpected_update(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("create(title=...) no debe requerir un segundo update")

    monkeypatch.setattr(store, "update", unexpected_update)

    created = catalog.create(
        "explicit-title",
        title='Revisa "C:\\Users\\Jane Doe\\secret project\\key.txt"\u202e ahora',
    )

    assert created.title == "Revisa [ruta] ahora"
    assert generator.calls == []
    assert catalog.get(created.conversation_id).title == created.title


def test_create_rejects_title_and_first_message_together_without_side_effects(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)

    with pytest.raises(ValueError, match="mutuamente excluyentes"):
        catalog.create(
            "ambiguous-title",
            title="Titulo explicito",
            first_message="Mensaje inicial",
        )

    assert not store.conversation_dir("ambiguous-title").exists()


def test_create_activate_and_active_state_survive_new_catalog_instance(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    first = ConversationCatalog(store)
    first.create("one")
    first.create("two")

    activated = first.activate("two")
    reopened = ConversationCatalog(ConversationScopeStore(store.data_root))

    assert activated.conversation_id == "two"
    assert reopened.active_conversation_id == "two"


def test_title_is_generated_once_from_first_message(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))
    catalog.create("title-once")

    first = catalog.ensure_title_from_first_message("title-once", "Primer mensaje del usuario")
    second = catalog.ensure_title_from_first_message("title-once", "Otro mensaje")

    assert first.title == "Primer mensaje del usuario"
    assert second.title == first.title
    assert second.updated_at == first.updated_at


def test_rename_archive_restore_preserve_private_conversation_data(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    created = catalog.create("lifecycle", activate=True)
    history = store.conversation_dir("lifecycle") / "runtime" / "state.json"
    attachment = store.conversation_dir("lifecycle") / "attachments" / "file.txt"
    history.parent.mkdir(parents=True)
    attachment.parent.mkdir(parents=True)
    history.write_text("history", encoding="utf-8")
    attachment.write_text("attachment", encoding="utf-8")

    renamed = catalog.rename("lifecycle", "  Titulo   local  ")
    archived = catalog.archive("lifecycle")

    assert renamed.title == "Titulo local"
    assert renamed.created_at == created.created_at
    assert renamed.updated_at > created.updated_at
    assert archived.archived_at == archived.updated_at
    assert catalog.active_conversation_id is None
    assert catalog.list() == ()
    assert catalog.list(include_archived=True)[0].conversation_id == "lifecycle"
    assert history.read_text(encoding="utf-8") == "history"
    assert attachment.read_text(encoding="utf-8") == "attachment"

    restored = catalog.restore("lifecycle")

    assert restored.archived_at is None
    assert restored.updated_at > archived.updated_at
    assert history.exists() and attachment.exists()


def test_runtime_state_validates_queue_and_allows_background_work(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))
    catalog.create("active", activate=True)
    catalog.create("other")

    running = catalog.set_runtime_status("active", ConversationRuntimeStatus.RUNNING)

    assert running.runtime_status is ConversationRuntimeStatus.RUNNING
    assert catalog.activate("other").conversation_id == "other"
    assert catalog.get("active").runtime_status is ConversationRuntimeStatus.RUNNING
    with pytest.raises(ValueError, match="queued_position"):
        catalog.set_runtime_status("other", ConversationRuntimeStatus.IDLE, queued_position=1)
    queued = catalog.set_runtime_status("other", ConversationRuntimeStatus.QUEUED, queued_position=2)
    assert queued.queued_position == 2


def test_first_catalog_open_recovers_running_and_queued_as_interrupted(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "fresh-data")
    store.create("was-running")
    store.create("was-queued")
    state_file = store.data_root / "conversation_catalog.json"
    state_file.write_text(
        json.dumps(
            {
                "schema": CATALOG_SCHEMA,
                "schema_version": CATALOG_VERSION,
                "active_conversation_id": "was-running",
                "runtime": {
                    "was-running": {"status": "running", "queued_position": None},
                    "was-queued": {"status": "queued", "queued_position": 1},
                },
                "deletions": {},
            }
        ),
        encoding="utf-8",
    )

    catalog = ConversationCatalog(store)
    summaries = {item.conversation_id: item for item in catalog.list()}

    assert summaries["was-running"].runtime_status is ConversationRuntimeStatus.INTERRUPTED
    assert summaries["was-queued"].runtime_status is ConversationRuntimeStatus.INTERRUPTED
    assert summaries["was-queued"].queued_position is None


def test_catalog_updates_from_multiple_instances_do_not_lose_changes(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    first = ConversationCatalog(store)
    second = ConversationCatalog(ConversationScopeStore(store.data_root))
    first.create("shared")
    first.activate("shared")

    with ThreadPoolExecutor(max_workers=2) as pool:
        renamed = pool.submit(first.rename, "shared", "Nombre concurrente")
        status = pool.submit(second.set_runtime_status, "shared", ConversationRuntimeStatus.FAILED)
        renamed.result()
        status.result()

    summary = first.get("shared")
    assert summary.title == "Nombre concurrente"
    assert summary.runtime_status is ConversationRuntimeStatus.FAILED


def test_concurrent_creates_from_two_catalogs_preserve_every_scope(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    first = ConversationCatalog(store)
    second = ConversationCatalog(ConversationScopeStore(store.data_root))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit((first if index % 2 == 0 else second).create, f"parallel-{index}") for index in range(24)
        ]
        for future in futures:
            future.result()

    assert {item.conversation_id for item in first.list()} == {f"parallel-{index}" for index in range(24)}


def test_delete_requires_fresh_confirmation_and_rejects_active_or_running(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))
    active = catalog.create("active-delete", activate=True)

    with pytest.raises(UnsafeConversationDeleteError, match="confirmacion reforzada"):
        catalog.delete("active-delete", expected_updated_at=active.updated_at)
    with pytest.raises(UnsafeConversationDeleteError, match="activa"):
        catalog.delete("active-delete", confirmed=True, expected_updated_at=active.updated_at)

    running = catalog.create("running-delete")
    running = catalog.set_runtime_status("running-delete", ConversationRuntimeStatus.RUNNING)
    with pytest.raises(UnsafeConversationDeleteError, match="trabajo en curso"):
        catalog.delete("running-delete", confirmed=True, expected_updated_at=running.updated_at)

    catalog.set_runtime_status("running-delete", ConversationRuntimeStatus.IDLE)
    with pytest.raises(UnsafeConversationDeleteError, match="desactualizada"):
        catalog.delete("running-delete", confirmed=True, expected_updated_at=running.updated_at)


def test_delete_uses_hook_and_removes_only_target(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    hook = _RecordingCleanupHook()
    catalog = ConversationCatalog(store, cleanup_hooks=[hook])
    target = catalog.create("delete-me")
    sibling = catalog.create("keep-me")
    outside = tmp_path / "outside.txt"
    outside.write_text("safe", encoding="utf-8")

    catalog.delete("delete-me", confirmed=True, expected_updated_at=target.updated_at)

    assert not store.conversation_dir("delete-me").exists()
    assert store.conversation_dir(sibling.conversation_id).exists()
    assert outside.read_text(encoding="utf-8") == "safe"
    assert len(hook.calls) == 1
    assert hook.calls[0].conversation_id == "delete-me"
    assert hook.calls[0].quarantine_path.is_relative_to(store.conversations_root)


def test_delete_fails_closed_when_hook_recreates_source_owner(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")

    class _RecreateSourceHook:
        hook_id = "recreate_source"

        def cleanup(self, context: ConversationDeleteContext) -> None:
            source = store.conversation_dir(context.conversation_id)
            catalog_module.shutil.copytree(context.quarantine_path, source)
            (source / "new-owner.txt").write_text("preserve", encoding="utf-8")

    catalog = ConversationCatalog(store, cleanup_hooks=[_RecreateSourceHook()])
    target = catalog.create("recreated-by-hook")

    with pytest.raises(ConversationDeletionPendingError) as error:
        catalog.delete(
            target.conversation_id,
            confirmed=True,
            expected_updated_at=target.updated_at,
        )

    assert isinstance(error.value.__cause__, UnsafeConversationDeleteError)
    source = store.conversation_dir(target.conversation_id)
    assert (source / "new-owner.txt").read_text(encoding="utf-8") == "preserve"
    record = catalog._state.deletions[target.conversation_id]
    quarantine = store.conversations_root / record.quarantine_name
    assert record.phase == "quarantined"
    assert quarantine.exists()
    persisted = json.loads(catalog.state_file.read_text(encoding="utf-8"))
    assert target.conversation_id in persisted["deletions"]

    with pytest.raises(ConversationDeletionPendingError):
        catalog.retry_pending_deletions(target.conversation_id)

    assert (source / "new-owner.txt").read_text(encoding="utf-8") == "preserve"
    assert quarantine.exists()
    assert target.conversation_id in catalog._state.deletions


def test_partial_delete_failure_stays_quarantined_and_retry_is_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    hook = _RecordingCleanupHook()
    catalog = ConversationCatalog(store, cleanup_hooks=[hook])
    target = catalog.create("partial")
    real_rmtree = catalog_module.shutil.rmtree

    def fail_rmtree(path: Path) -> None:
        raise OSError(str(path))

    monkeypatch.setattr(catalog_module.shutil, "rmtree", fail_rmtree)
    with pytest.raises(ConversationDeletionPendingError):
        catalog.delete("partial", confirmed=True, expected_updated_at=target.updated_at)

    assert not store.conversation_dir("partial").exists()
    assert catalog.list() == ()
    assert len(hook.calls) == 1

    monkeypatch.setattr(catalog_module.shutil, "rmtree", real_rmtree)
    assert catalog.retry_pending_deletions("partial") == ("partial",)
    assert len(hook.calls) == 1
    assert not list(store.conversations_root.glob(".*.deleting"))


def test_partial_purge_after_scope_removal_is_retryable_and_hook_runs_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    hook = _RecordingCleanupHook()
    catalog = ConversationCatalog(store, cleanup_hooks=[hook])
    target = catalog.create("partial-purge")
    real_rmtree = catalog_module.shutil.rmtree

    def remove_identity_file_then_fail(path: Path) -> None:
        quarantine = Path(path)
        (quarantine / "scope.json").unlink()
        scratch = quarantine / "scratch"
        if scratch.exists():
            real_rmtree(scratch)
        raise OSError("purge parcial real")

    monkeypatch.setattr(catalog_module.shutil, "rmtree", remove_identity_file_then_fail)
    with pytest.raises(ConversationDeletionPendingError):
        catalog.delete(
            target.conversation_id,
            confirmed=True,
            expected_updated_at=target.updated_at,
        )

    record = catalog._state.deletions[target.conversation_id]
    assert record.phase == "purging"
    assert record.quarantine_identity is not None
    assert len(hook.calls) == 1
    assert not (store.conversations_root / record.quarantine_name / "scope.json").exists()

    monkeypatch.setattr(catalog_module.shutil, "rmtree", real_rmtree)
    assert catalog.retry_pending_deletions(" partial-purge ") == (target.conversation_id,)
    assert len(hook.calls) == 1
    assert not list(store.conversations_root.glob(".*.deleting"))


def test_purging_rejects_a_replaced_quarantine_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("replaced-purge")
    record = _seed_pending_deletion(catalog, target, phase="quarantined")
    source = store.conversation_dir(target.conversation_id)
    quarantine = store.conversations_root / record.quarantine_name
    os.replace(source, quarantine)
    record.phase = "purging"
    record.quarantine_identity = catalog_module._path_identity(quarantine)
    catalog._save_state()
    real_identity = catalog_module._path_identity

    def replaced_identity(path: Path) -> tuple[int, int, int]:
        identity = real_identity(path)
        if Path(path) == quarantine:
            return identity[0], identity[1] + 1, identity[2]
        return identity

    monkeypatch.setattr(catalog_module, "_path_identity", replaced_identity)

    with pytest.raises(ConversationDeletionPendingError) as error:
        catalog.retry_pending_deletions(target.conversation_id)

    assert isinstance(error.value.__cause__, UnsafeConversationDeleteError)
    assert "cambio" in str(error.value.__cause__)
    assert quarantine.exists()


def test_hook_failure_keeps_recoverable_journal_and_retry_continues(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    hook = _FailOnceCleanupHook()
    catalog = ConversationCatalog(store, cleanup_hooks=[hook])
    target = catalog.create("hook-failure")

    with pytest.raises(ConversationDeletionPendingError):
        catalog.delete("hook-failure", confirmed=True, expected_updated_at=target.updated_at)

    assert not store.conversation_dir("hook-failure").exists()
    assert len(hook.calls) == 1
    assert catalog.retry_pending_deletions("hook-failure") == ("hook-failure",)
    assert len(hook.calls) == 2


def test_atomic_catalog_write_failure_preserves_last_valid_sidebar_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    catalog.create("atomic-state")
    original = catalog.state_file.read_bytes()

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("fallo atomico")

    monkeypatch.setattr(catalog_module, "write_private_text", fail_write)
    with pytest.raises(OSError, match="fallo atomico"):
        catalog.activate("atomic-state")

    assert catalog.state_file.read_bytes() == original


def test_archive_rejects_running_conversation(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))
    catalog.create("archive-running")
    catalog.set_runtime_status("archive-running", ConversationRuntimeStatus.RUNNING)

    with pytest.raises(UnsafeConversationDeleteError, match="trabajo en curso"):
        catalog.archive("archive-running")


def test_public_id_aliases_use_one_canonical_runtime_and_lifecycle_key(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    catalog.create("foo", activate=True)

    running = catalog.set_runtime_status(" foo ", ConversationRuntimeStatus.RUNNING)

    assert running.conversation_id == "foo"
    with pytest.raises(UnsafeConversationDeleteError, match="trabajo en curso"):
        catalog.archive("\tfoo\n")
    assert catalog.active_conversation_id == "foo"
    assert set(catalog._state.runtime) == {"foo"}

    catalog.set_runtime_status(" foo ", ConversationRuntimeStatus.IDLE)
    archived = catalog.archive(" foo ")
    assert archived.archived_at is not None
    assert catalog.active_conversation_id is None
    restored = catalog.restore(" foo ")
    assert restored.archived_at is None
    renamed = catalog.rename(" foo ", "Titulo canonico")
    assert catalog.get(" foo ").title == renamed.title

    store.update("foo", lambda scope: scope.with_model_target("ollama:qwen3:8b"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        status = pool.submit(
            catalog.set_runtime_status,
            " foo ",
            ConversationRuntimeStatus.FAILED,
        )
        model = pool.submit(catalog.get, "\nfoo\t")
        assert status.result(timeout=5).conversation_id == "foo"
        assert model.result(timeout=5).model_target_id == "ollama:qwen3:8b"

    alias_created = catalog.create(" alias-created ")
    titled = catalog.ensure_title_from_first_message(" alias-created ", "Primer titulo")
    assert alias_created.conversation_id == "alias-created"
    assert titled.title == "Primer titulo"
    catalog.activate(" alias-created ")
    catalog.activate(" foo ")
    catalog.delete(
        " alias-created ",
        confirmed=True,
        expected_updated_at=titled.updated_at,
    )
    assert not store.conversation_dir("alias-created").exists()

    payload = json.loads(catalog.state_file.read_text(encoding="utf-8"))
    assert set(payload["runtime"]) == {"foo"}
    assert payload["active_conversation_id"] == "foo"


@pytest.mark.parametrize("conversation_id", ["../x", "..\\x", "C:\\x", "x/y", "CON", "a."])
def test_delete_rejects_traversal_and_reserved_ids(tmp_path: Path, conversation_id: str) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))

    with pytest.raises((ValueError, UnsafeConversationDeleteError)):
        catalog.delete(conversation_id, confirmed=True, expected_updated_at="stale")


def test_corrupt_catalog_recovers_scopes_without_inventing_active(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    store.create("orphan-scope")
    state_file = store.data_root / "conversation_catalog.json"
    state_file.write_text("{broken", encoding="utf-8")

    catalog = ConversationCatalog(store)

    assert catalog.active_conversation_id is None
    assert catalog.list()[0].conversation_id == "orphan-scope"
    assert list(store.data_root.glob("conversation_catalog.json.*.corrupt"))


def test_corrupt_catalog_fails_closed_for_delete_until_explicit_reconciliation(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("integrity-guard")
    catalog.state_file.write_text("{broken", encoding="utf-8")

    with pytest.raises(UnsafeConversationDeleteError, match="reconciliacion"):
        catalog.delete("integrity-guard", confirmed=True, expected_updated_at=target.updated_at)

    assert store.conversation_dir("integrity-guard").exists()
    catalog.acknowledge_state_recovery(no_active_work=True)
    refreshed = catalog.get("integrity-guard")
    catalog.delete("integrity-guard", confirmed=True, expected_updated_at=refreshed.updated_at)
    assert not store.conversation_dir("integrity-guard").exists()


def test_corrupt_sidecar_alone_keeps_delete_fail_closed_after_restart(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    first = ConversationCatalog(store)
    target = first.create("sidecar-guard")
    first.state_file.unlink()
    corrupt = store.data_root / "conversation_catalog.json.injected.corrupt"
    corrupt.write_text("{broken", encoding="utf-8")

    reopened = ConversationCatalog(ConversationScopeStore(store.data_root))
    with pytest.raises(UnsafeConversationDeleteError, match="reconciliacion"):
        reopened.delete("sidecar-guard", confirmed=True, expected_updated_at=target.updated_at)

    assert store.conversation_dir("sidecar-guard").exists()
    reopened.acknowledge_state_recovery(no_active_work=True)
    assert not corrupt.exists()
    assert list(store.data_root.glob("conversation_catalog.json.injected.reviewed"))


def test_integrity_recovery_acknowledged_by_peer_unblocks_existing_instance(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    stale = ConversationCatalog(store)
    peer = ConversationCatalog(ConversationScopeStore(store.data_root))
    target = stale.create("shared-integrity")
    stale.state_file.write_text("{broken", encoding="utf-8")

    assert stale.get(target.conversation_id).conversation_id == target.conversation_id
    assert stale._integrity_lost is True
    peer.acknowledge_state_recovery(no_active_work=True)

    refreshed = stale.get(target.conversation_id)
    assert stale._integrity_lost is False
    stale.delete(
        refreshed.conversation_id,
        confirmed=True,
        expected_updated_at=refreshed.updated_at,
    )
    assert not store.conversation_dir(target.conversation_id).exists()


def test_malicious_journal_cannot_escape_or_delete_conversations_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    keep = store.create("keep-safe")
    state_file = store.data_root / "conversation_catalog.json"
    state_file.write_text(
        json.dumps(
            {
                "schema": CATALOG_SCHEMA,
                "schema_version": CATALOG_VERSION,
                "active_conversation_id": None,
                "runtime": {},
                "deletions": {
                    "missing": {
                        "deletion_id": "a" * 32,
                        "conversation_id": "missing",
                        "quarantine_name": "..",
                        "expected_updated_at": "2026-01-01T00:00:00.000000Z",
                        "hook_ids": [],
                        "completed_hook_ids": [],
                        "phase": "quarantined",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    observed: list[Path] = []

    def record_rmtree(path: Path) -> None:
        observed.append(Path(path).resolve())

    monkeypatch.setattr(catalog_module.shutil, "rmtree", record_rmtree)
    catalog = ConversationCatalog(store)

    with pytest.raises(UnsafeConversationDeleteError, match="reconciliacion"):
        catalog.retry_pending_deletions()

    assert observed == []
    assert store.conversations_root.is_dir()
    assert store.conversation_dir(keep.conversation_id).is_dir()


def test_delete_revalidates_stale_confirmation_immediately_before_quarantine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("stale-race")
    real_validate = catalog._validated_source
    calls = 0

    def mutate_after_first_validation(
        conversation_id: str,
        *,
        expected_updated_at: str | None,
    ):
        nonlocal calls
        result = real_validate(conversation_id, expected_updated_at=expected_updated_at)
        calls += 1
        if calls == 1:
            store.update(conversation_id, lambda scope: scope.with_model_target("ollama:qwen3:8b"))
        return result

    monkeypatch.setattr(catalog, "_validated_source", mutate_after_first_validation)

    with pytest.raises(UnsafeConversationDeleteError, match="desactualizada"):
        catalog.delete("stale-race", confirmed=True, expected_updated_at=target.updated_at)

    assert store.conversation_dir("stale-race").is_dir()
    assert catalog.get("stale-race").model_target_id == "ollama:qwen3:8b"
    assert "stale-race" not in catalog._state.deletions


def test_delete_keeps_store_exclusion_from_intent_journal_through_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("intent-race")
    entered_resume = threading.Event()
    release_resume = threading.Event()
    real_resume = catalog._resume_deletion

    def pause_before_resume(*args: object, **kwargs: object) -> None:
        entered_resume.set()
        assert release_resume.wait(5)
        real_resume(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(catalog, "_resume_deletion", pause_before_resume)
    with ThreadPoolExecutor(max_workers=2) as pool:
        deletion = pool.submit(
            catalog.delete,
            target.conversation_id,
            confirmed=True,
            expected_updated_at=target.updated_at,
        )
        assert entered_resume.wait(5)
        mutation = pool.submit(
            store.update,
            target.conversation_id,
            lambda scope: scope.with_model_target("ollama:qwen3:8b"),
        )
        try:
            with pytest.raises(FileNotFoundError):
                mutation.result(timeout=2)
        finally:
            release_resume.set()
        deletion.result(timeout=5)

    assert catalog.list() == ()
    assert target.conversation_id not in catalog._state.deletions
    assert not store.conversation_dir(target.conversation_id).exists()


def test_snapshot_returns_active_and_summaries_from_one_catalog_read(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))
    catalog.create("snapshot-one")
    catalog.create("snapshot-two", activate=True)

    snapshot = catalog.snapshot()

    assert snapshot.active_conversation_id == "snapshot-two"
    assert {item.conversation_id for item in snapshot.conversations} == {
        "snapshot-one",
        "snapshot-two",
    }
    assert snapshot.to_dict()["active_conversation_id"] == "snapshot-two"


@pytest.mark.parametrize("truthy_non_bool", [1, "true", "false", [], object()])
def test_destructive_confirmations_require_exact_boolean_true(
    tmp_path: Path,
    truthy_non_bool: object,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("strict-confirmation")

    with pytest.raises(UnsafeConversationDeleteError, match="confirmacion reforzada"):
        catalog.delete(
            target.conversation_id,
            confirmed=truthy_non_bool,  # type: ignore[arg-type]
            expected_updated_at=target.updated_at,
        )
    with pytest.raises(UnsafeConversationDeleteError, match="no hay trabajo activo"):
        catalog.acknowledge_state_recovery(no_active_work=truthy_non_bool)  # type: ignore[arg-type]

    assert store.conversation_dir(target.conversation_id).is_dir()


def test_retry_holds_store_lock_across_final_validation_and_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("retry-lock")
    _seed_pending_deletion(catalog, target, phase="intent")
    entered_validation = threading.Event()
    release_validation = threading.Event()
    real_validate = catalog._validated_source

    def pause_after_validation(
        conversation_id: str,
        *,
        expected_updated_at: str | None,
    ):
        result = real_validate(conversation_id, expected_updated_at=expected_updated_at)
        entered_validation.set()
        assert release_validation.wait(5)
        return result

    def probe_store_lock() -> bool:
        acquired = store._lock.acquire(timeout=0.25)
        if acquired:
            store._lock.release()
        return acquired

    monkeypatch.setattr(catalog, "_validated_source", pause_after_validation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        retry = pool.submit(catalog.retry_pending_deletions, target.conversation_id)
        assert entered_validation.wait(5)
        try:
            assert pool.submit(probe_store_lock).result(timeout=2) is False
        finally:
            release_validation.set()
        assert retry.result(timeout=5) == (target.conversation_id,)

    assert not store.conversation_dir(target.conversation_id).exists()


def test_pending_deletion_phase_cannot_claim_quarantine_while_source_still_exists(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("phase-mismatch")
    _seed_pending_deletion(catalog, target, phase="quarantined")

    with pytest.raises(ConversationDeletionPendingError) as error:
        catalog.retry_pending_deletions(target.conversation_id)

    assert isinstance(error.value.__cause__, UnsafeConversationDeleteError)
    assert "reaparecio" in str(error.value.__cause__)
    assert store.conversation_dir(target.conversation_id).is_dir()


def test_corrupt_catalog_cannot_retry_fake_quarantined_phase_with_live_source(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("live-after-corruption")
    _seed_pending_deletion(catalog, target, phase="quarantined")
    payload = json.loads(catalog.state_file.read_text(encoding="utf-8"))
    payload["runtime"][target.conversation_id] = {"status": "invalid", "queued_position": None}
    catalog.state_file.write_text(json.dumps(payload), encoding="utf-8")

    reopened = ConversationCatalog(ConversationScopeStore(store.data_root))

    with pytest.raises(UnsafeConversationDeleteError, match="reconciliacion"):
        reopened.retry_pending_deletions(target.conversation_id)

    assert reopened.integrity_marker.exists()
    assert store.conversation_dir(target.conversation_id).is_dir()


def test_retry_rejects_scope_changed_after_original_confirmation(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("changed-before-retry")
    _seed_pending_deletion(catalog, target, phase="intent")
    changed = store.update(
        target.conversation_id,
        lambda scope: scope.with_model_target("ollama:qwen3:8b"),
    )

    with pytest.raises(ConversationDeletionPendingError) as error:
        catalog.retry_pending_deletions(target.conversation_id)

    assert isinstance(error.value.__cause__, UnsafeConversationDeleteError)
    assert "desactualizada" in str(error.value.__cause__)
    assert store.load(target.conversation_id).updated_at == changed.updated_at
    assert target.conversation_id not in catalog._state.deletions
    assert catalog.get(target.conversation_id).model_target_id == "ollama:qwen3:8b"


def test_partial_rename_recovery_validates_quarantined_scope_before_deleting(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    target = catalog.create("quarantine-mismatch")
    record = _seed_pending_deletion(catalog, target, phase="intent")
    source = store.conversation_dir(target.conversation_id)
    quarantine = store.conversations_root / record.quarantine_name
    os.replace(source, quarantine)
    payload = json.loads((quarantine / "scope.json").read_text(encoding="utf-8"))
    payload["updated_at"] = "2099-01-01T00:00:00.000000Z"
    (quarantine / "scope.json").write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ConversationDeletionPendingError) as error:
        catalog.retry_pending_deletions(target.conversation_id)

    assert isinstance(error.value.__cause__, UnsafeConversationDeleteError)
    assert "no coincide" in str(error.value.__cause__)
    assert quarantine.is_dir()


def test_catalog_create_rolls_back_scope_if_catalog_commit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    real_write = catalog_module.write_private_text

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("fallo de catalogo")

    monkeypatch.setattr(catalog_module, "write_private_text", fail_write)
    with pytest.raises(OSError, match="fallo de catalogo"):
        catalog.create("catalog-rollback", first_message="Titulo local")
    with pytest.raises(OSError, match="fallo de catalogo"):
        catalog.create("catalog-rollback-explicit", title="Titulo explicito")

    assert not store.conversation_dir("catalog-rollback").exists()
    assert not store.conversation_dir("catalog-rollback-explicit").exists()
    monkeypatch.setattr(catalog_module, "write_private_text", real_write)
    assert catalog.create("catalog-rollback").conversation_id == "catalog-rollback"


def test_archive_and_restore_reconcile_partial_cross_file_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    catalog.create("partial-lifecycle", activate=True)
    real_save = catalog._save_state
    should_fail = True

    def fail_once() -> None:
        nonlocal should_fail
        if should_fail:
            should_fail = False
            raise OSError("fallo transaccional")
        real_save()

    monkeypatch.setattr(catalog, "_save_state", fail_once)
    with pytest.raises(OSError, match="fallo transaccional"):
        catalog.archive("partial-lifecycle")
    assert store.load("partial-lifecycle").archived_at is not None

    reconciled_archive = catalog.archive("partial-lifecycle")
    assert reconciled_archive.archived_at is not None
    assert catalog.active_conversation_id is None
    assert catalog.get("partial-lifecycle").runtime_status is ConversationRuntimeStatus.IDLE

    with catalog._lock:
        catalog._refresh_state()
        catalog._state.runtime.pop("partial-lifecycle", None)
        catalog._save_state()
    should_fail = True
    with pytest.raises(OSError, match="fallo transaccional"):
        catalog.restore("partial-lifecycle")
    assert store.load("partial-lifecycle").archived_at is None

    reconciled_restore = catalog.restore("partial-lifecycle")
    assert reconciled_restore.archived_at is None
    persisted = json.loads(catalog.state_file.read_text(encoding="utf-8"))
    assert persisted["runtime"]["partial-lifecycle"] == {"status": "idle", "queued_position": None}


class _BlockingTitleGenerator:
    local_only = True

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def generate_title(self, first_message: str) -> str:
        assert first_message == "Primer mensaje"
        self.started.set()
        assert self.release.wait(5)
        return "Titulo generado tarde"


def test_title_generation_runs_outside_catalog_lock_and_uses_compare_and_swap(tmp_path: Path) -> None:
    generator = _BlockingTitleGenerator()
    catalog = ConversationCatalog(
        ConversationScopeStore(tmp_path / "data"),
        title_generator=generator,
    )
    catalog.create("title-cas")

    with ThreadPoolExecutor(max_workers=2) as pool:
        generated = pool.submit(catalog.ensure_title_from_first_message, "title-cas", "Primer mensaje")
        assert generator.started.wait(5)
        renamed = pool.submit(catalog.rename, "title-cas", "Titulo manual")
        try:
            assert renamed.result(timeout=2).title == "Titulo manual"
        finally:
            generator.release.set()
        assert generated.result(timeout=5).title == "Titulo manual"

    assert catalog.get("title-cas").title == "Titulo manual"


def test_create_title_generation_does_not_block_existing_sidebar_reads(tmp_path: Path) -> None:
    generator = _BlockingTitleGenerator()
    catalog = ConversationCatalog(
        ConversationScopeStore(tmp_path / "data"),
        title_generator=generator,
    )
    catalog.create("existing", activate=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        creating = pool.submit(
            catalog.create,
            "generated",
            first_message="Primer mensaje",
        )
        assert generator.started.wait(5)
        try:
            snapshot = catalog.snapshot()
            assert snapshot.active_conversation_id == "existing"
            assert {item.conversation_id for item in snapshot.conversations} == {"existing"}
        finally:
            generator.release.set()
        assert creating.result(timeout=5).title == "Titulo generado tarde"


def test_explicit_title_create_does_not_wait_for_another_local_generator(tmp_path: Path) -> None:
    generator = _BlockingTitleGenerator()
    catalog = ConversationCatalog(
        ConversationScopeStore(tmp_path / "data"),
        title_generator=generator,
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        generated = pool.submit(
            catalog.create,
            "generated-slow",
            first_message="Primer mensaje",
        )
        assert generator.started.wait(5)
        explicit = pool.submit(
            catalog.create,
            "explicit-fast",
            title="Titulo explicito",
        )
        try:
            assert explicit.result(timeout=2).title == "Titulo explicito"
        finally:
            generator.release.set()
        assert generated.result(timeout=5).title == "Titulo generado tarde"


def test_stale_title_generation_cannot_modify_a_recreated_conversation(tmp_path: Path) -> None:
    generator = _BlockingTitleGenerator()
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store, title_generator=generator)
    original = catalog.create("title-recreated")

    with ThreadPoolExecutor(max_workers=2) as pool:
        generated = pool.submit(
            catalog.ensure_title_from_first_message,
            original.conversation_id,
            "Primer mensaje",
        )
        assert generator.started.wait(5)
        try:
            catalog.delete(
                original.conversation_id,
                confirmed=True,
                expected_updated_at=original.updated_at,
            )
            replacement = catalog.create(original.conversation_id)
        finally:
            generator.release.set()
        assert generated.result(timeout=5).created_at == replacement.created_at

    assert catalog.get(original.conversation_id).title == DEFAULT_CONVERSATION_TITLE


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("schema", True),
        ("schema", None),
        ("schema_version", True),
        ("schema_version", "1"),
        ("schema_version", 1.0),
    ],
)
def test_catalog_schema_and_version_require_exact_json_types(
    tmp_path: Path,
    field: str,
    invalid_value: object,
) -> None:
    store = ConversationScopeStore(tmp_path / f"data-{field}-{type(invalid_value).__name__}")
    payload: dict[str, object] = {
        "schema": CATALOG_SCHEMA,
        "schema_version": CATALOG_VERSION,
        "active_conversation_id": None,
        "runtime": {},
        "deletions": {},
    }
    if invalid_value is None:
        payload.pop(field)
    else:
        payload[field] = invalid_value
    (store.data_root / "conversation_catalog.json").write_text(json.dumps(payload), encoding="utf-8")

    catalog = ConversationCatalog(store)

    assert catalog._integrity_lost is True
    assert list(store.data_root.glob("conversation_catalog.json.*.corrupt"))


@pytest.mark.parametrize(
    "invalid_case",
    [
        "missing-active",
        "missing-runtime",
        "missing-deletions",
        "empty-active",
        "whitespace-active",
        "bool-active",
        "float-active",
        "bool-runtime",
        "float-runtime",
        "bool-deletions",
        "float-deletions",
        "extra-key",
    ],
)
def test_catalog_overlay_requires_exact_keys_and_field_types(
    tmp_path: Path,
    invalid_case: str,
) -> None:
    store = ConversationScopeStore(tmp_path / invalid_case)
    payload: dict[str, object] = {
        "schema": CATALOG_SCHEMA,
        "schema_version": CATALOG_VERSION,
        "active_conversation_id": None,
        "runtime": {},
        "deletions": {},
    }
    if invalid_case.startswith("missing-"):
        field = invalid_case.removeprefix("missing-")
        payload.pop("active_conversation_id" if field == "active" else field)
    elif invalid_case == "empty-active":
        payload["active_conversation_id"] = ""
    elif invalid_case == "whitespace-active":
        payload["active_conversation_id"] = " foo "
    elif invalid_case == "bool-active":
        payload["active_conversation_id"] = True
    elif invalid_case == "float-active":
        payload["active_conversation_id"] = 1.0
    elif invalid_case == "bool-runtime":
        payload["runtime"] = True
    elif invalid_case == "float-runtime":
        payload["runtime"] = 1.0
    elif invalid_case == "bool-deletions":
        payload["deletions"] = False
    elif invalid_case == "float-deletions":
        payload["deletions"] = 1.0
    else:
        payload["unexpected"] = {}
    (store.data_root / "conversation_catalog.json").write_text(json.dumps(payload), encoding="utf-8")

    catalog = ConversationCatalog(store)

    assert catalog._integrity_lost is True
    assert list(store.data_root.glob("conversation_catalog.json.*.corrupt"))


def test_failed_runtime_recovery_does_not_mark_catalog_root_as_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConversationScopeStore(tmp_path / "recovery-data")
    store.create("running-before-restart")
    state_file = store.data_root / "conversation_catalog.json"
    state_file.write_text(
        json.dumps(
            {
                "schema": CATALOG_SCHEMA,
                "schema_version": CATALOG_VERSION,
                "active_conversation_id": None,
                "runtime": {
                    "running-before-restart": {"status": "running", "queued_position": None},
                },
                "deletions": {},
            }
        ),
        encoding="utf-8",
    )
    with catalog_module._CATALOG_LOCKS_GUARD:
        catalog_module._OPEN_CATALOG_ROOTS.discard(store.data_root)
    real_write = catalog_module.write_private_text

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("recovery write failed")

    monkeypatch.setattr(catalog_module, "write_private_text", fail_write)
    with pytest.raises(OSError, match="recovery write failed"):
        ConversationCatalog(store)
    with catalog_module._CATALOG_LOCKS_GUARD:
        assert store.data_root not in catalog_module._OPEN_CATALOG_ROOTS

    monkeypatch.setattr(catalog_module, "write_private_text", real_write)
    recovered = ConversationCatalog(store)
    assert recovered.get("running-before-restart").runtime_status is ConversationRuntimeStatus.INTERRUPTED
