from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import nexo.bridge.protocol as protocol
from nexo.bridge.production_services import (
    ConversationAttachmentServiceAdapter,
    ConversationCatalogLifecycleAdapter,
    ConversationModelSettingsAdapter,
    PublicCommandCatalogAdapter,
)
from nexo.bridge.service_ports import (
    ConversationAttachmentPort,
    ConversationLifecyclePort,
    ModelSettingsPort,
    PublicCommandCatalogPort,
)
from nexo.command_catalog import PUBLIC_COMMAND_CATALOG, PublicCommandDescriptor
from nexo.contracts import ReasoningEffort
from nexo.conversation_attachments import (
    AttachmentRef,
    AttachmentStageCancelled,
    ConversationAttachmentStore,
)
from nexo.conversation_catalog import ConversationCatalog, ConversationSummary
from nexo.conversation_scope import ConversationScope, ConversationScopeStore
from nexo.model_inventory import ModelInventoryService
from nexo.model_targets import (
    AUTO_MODEL_TARGET,
    ConversationModelSettingsService,
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
)


class _Inventory:
    def __init__(self) -> None:
        self.manual = ModelTarget(
            target_id="ollama:qwen3:8b",
            provider="ollama",
            model="qwen3:8b",
            display_name="Qwen 3 8B",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=ModelTargetScope.LOCAL,
            ready=True,
        )

    def selector_options(self, *, force: bool = False) -> tuple[ModelTarget, ...]:
        del force
        return AUTO_MODEL_TARGET, self.manual

    def resolve_target(self, target_id: str) -> ModelTargetBinding:
        if target_id == "auto":
            return ModelTargetBinding(AUTO_MODEL_TARGET)
        if target_id == self.manual.target_id:
            return ModelTargetBinding(self.manual, "local_default")
        raise ValueError("target desconocido")

    def local_fallbacks(self, *, exclude_target_id: str = "") -> tuple[ModelTarget, ...]:
        return () if exclude_target_id == self.manual.target_id else (self.manual,)


def _scope_store(tmp_path: Path) -> ConversationScopeStore:
    return ConversationScopeStore(tmp_path / "nexo-data")


def test_catalog_lifecycle_adapter_preserves_catalog_transitions(tmp_path: Path) -> None:
    store = _scope_store(tmp_path)
    adapter = ConversationCatalogLifecycleAdapter(ConversationCatalog(store))

    created = adapter.create(title="Primera", activate=True)
    assert adapter.contains(created.conversation_id)
    assert adapter.get_active_conversation_id() == created.conversation_id
    assert adapter.scope_for(created.conversation_id).title == "Primera"

    renamed = adapter.rename(created.conversation_id, "Renombrada")
    running = adapter.set_runtime_status(
        created.conversation_id,
        runtime_status="running",
        queued_position=None,
    )
    assert renamed.title == "Renombrada"
    assert running.runtime_status.value == "running"

    adapter.set_runtime_status(created.conversation_id, runtime_status="idle", queued_position=None)
    archived = adapter.archive(created.conversation_id)
    assert archived.archived_at is not None
    assert adapter.restore(created.conversation_id).archived_at is None
    assert not adapter.contains("missing-conversation")


def test_attachment_adapter_stages_extracts_and_uses_verified_consumers(tmp_path: Path) -> None:
    store = _scope_store(tmp_path)
    scope = store.create("attachments-a")
    source = (tmp_path / "entrada.txt").resolve()
    source.write_text("contenido local seguro", encoding="utf-8")
    opened: list[bytes] = []
    revealed: list[bytes] = []
    progress: list[dict[str, object]] = []
    adapter = ConversationAttachmentServiceAdapter(
        store,
        open_consumer=lambda stream: opened.append(stream.read()),
        reveal_consumer=lambda stream: revealed.append(stream.read()),
    )

    refs = tuple(
        adapter.stage(
            scope,
            ({"source_path": str(source), "source": "picker"},),
            operation_id="stage:production-1",
            progress=lambda value: progress.append(dict(value)),
            cancel_event=threading.Event(),
        )
    )
    assert len(refs) == 1
    assert refs[0].conversation_id == scope.conversation_id
    assert progress and progress[-1]["status"] == "copying"

    adapter.open(scope, refs[0].attachment_id)
    adapter.reveal(scope, refs[0].attachment_id)
    assert opened == [b"contenido local seguro"]
    assert revealed == opened

    extraction = dict(adapter.extraction(scope, refs[0].attachment_id))
    assert extraction["status"] == "extracted"
    assert extraction["text"] == "contenido local seguro"
    assert not any("path" in key.casefold() or "uri" in key.casefold() for key in extraction)


def test_attachment_adapter_thumbnail_and_fail_closed_backends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("attachments-b")
    source = (tmp_path / "imagen.txt").resolve()
    source.write_text("x", encoding="utf-8")
    adapter = ConversationAttachmentServiceAdapter(scope_store)
    ref = tuple(
        adapter.stage(
            scope,
            ({"source_path": str(source), "source": "drop"},),
            operation_id="stage:production-2",
            progress=lambda _value: None,
            cancel_event=threading.Event(),
        )
    )[0]
    monkeypatch.setattr(ConversationAttachmentStore, "read_thumbnail", lambda *_args, **_kwargs: b"png")

    assert adapter.thumbnail(scope, ref.attachment_id, max_bytes=16) == {
        "mime_type": "image/png",
        "data_base64": "cG5n",
    }
    with pytest.raises(RuntimeError, match="no configurado"):
        adapter.open(scope, ref.attachment_id)
    with pytest.raises(RuntimeError, match="no configurado"):
        adapter.reveal(scope, ref.attachment_id)


def test_attachment_adapter_cancellation_and_scope_forgery_fail_closed(tmp_path: Path) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("attachments-c")
    source = (tmp_path / "cancel.txt").resolve()
    source.write_text("cancelar", encoding="utf-8")
    adapter = ConversationAttachmentServiceAdapter(scope_store)
    cancelled = threading.Event()
    cancelled.set()

    with pytest.raises(AttachmentStageCancelled):
        tuple(
            adapter.stage(
                scope,
                ({"source_path": str(source), "source": "clipboard"},),
                operation_id="stage:production-3",
                progress=lambda _value: None,
                cancel_event=cancelled,
            )
        )
    forged = replace(scope, scratch_directory=(tmp_path / "otro-owner").resolve())
    with pytest.raises(PermissionError, match="owner"):
        adapter.extraction(forged, "a" * 32)


def test_model_settings_adapter_persists_and_freezes_engine_snapshot(tmp_path: Path) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("models-a")
    inventory_fake = _Inventory()
    inventory = cast(ModelInventoryService, inventory_fake)
    settings = ConversationModelSettingsService(inventory_fake)
    adapter = ConversationModelSettingsAdapter(inventory, settings, scope_store)

    assert tuple(adapter.list_models(scope)) == (AUTO_MODEL_TARGET, inventory_fake.manual)
    selected = adapter.set_model(scope, inventory_fake.manual.target_id)
    assert selected == inventory_fake.manual
    assert adapter.set_effort(scope, ReasoningEffort.XHIGH) is ReasoningEffort.XHIGH

    resolver = SimpleNamespace(conversation_scope=None)
    engine = SimpleNamespace(
        model_registry=SimpleNamespace(selection=SimpleNamespace(allow_runtime_switching=True)),
        tool_registry=SimpleNamespace(filesystem_scope_resolver=resolver),
        response_cycle=SimpleNamespace(),
    )
    adapter.sync_engine(engine, scope)

    persisted = scope_store.load(scope.conversation_id)
    assert persisted.model_target_id == inventory_fake.manual.target_id
    assert persisted.reasoning_effort is ReasoningEffort.XHIGH
    assert engine.conversation_scope == persisted
    assert resolver.conversation_scope == persisted
    assert engine.reasoning_effort_override == "xhigh"
    assert engine.conversation_model_turn_snapshot.settings.model_target_id == inventory_fake.manual.target_id
    assert engine.model_target_binding == ModelTargetBinding(inventory_fake.manual, "local_default")
    assert engine.model_target_allow_runtime_switching is True
    assert engine.response_cycle.conversation_model_turn_snapshot == engine.conversation_model_turn_snapshot
    assert engine.response_cycle.model_target_binding == engine.model_target_binding
    assert engine.response_cycle.model_target_allow_runtime_switching is True


def test_public_command_adapter_returns_the_canonical_catalog(tmp_path: Path) -> None:
    scope = _scope_store(tmp_path).create("commands-a")
    assert tuple(PublicCommandCatalogAdapter().list_commands(scope)) is PUBLIC_COMMAND_CATALOG


def test_adapters_satisfy_the_bridge_ports(tmp_path: Path) -> None:
    scope_store = _scope_store(tmp_path)
    inventory_fake = _Inventory()
    lifecycle: ConversationLifecyclePort[ConversationSummary] = ConversationCatalogLifecycleAdapter(
        ConversationCatalog(scope_store)
    )
    attachments: ConversationAttachmentPort[AttachmentRef] = ConversationAttachmentServiceAdapter(scope_store)
    models: ModelSettingsPort[ModelTarget] = ConversationModelSettingsAdapter(
        cast(ModelInventoryService, inventory_fake),
        ConversationModelSettingsService(inventory_fake),
        scope_store,
    )
    commands: PublicCommandCatalogPort[PublicCommandDescriptor] = PublicCommandCatalogAdapter()

    assert isinstance(lifecycle, ConversationLifecyclePort)
    assert isinstance(attachments, ConversationAttachmentPort)
    assert isinstance(models, ModelSettingsPort)
    assert isinstance(commands, PublicCommandCatalogPort)


def test_catalog_adapter_exposes_complete_lifecycle_and_confirmed_delete(tmp_path: Path) -> None:
    adapter = ConversationCatalogLifecycleAdapter(ConversationCatalog(_scope_store(tmp_path)))
    created = adapter.create(title="", activate=False)
    assert adapter.get_active_conversation_id() is None
    assert tuple(adapter.list_summaries(include_archived=False)) == (created,)
    assert adapter.activate(created.conversation_id).conversation_id == created.conversation_id
    titled = adapter.ensure_title_from_first_message(created.conversation_id, "Diagnostica la carrera de adjuntos")
    assert titled.title.startswith("Diagnostica")
    adapter.create(title="Activa", activate=True)
    adapter.delete(
        created.conversation_id,
        confirmed=True,
        expected_updated_at=titled.updated_at,
    )
    assert not adapter.contains(created.conversation_id)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"source_path": "x"},
        {"source_path": "x", "source": "picker", "extra": True},
        {"source_path": 1, "source": "picker"},
        {"source_path": "\x00bad", "source": "picker"},
        {"source_path": "file://secret", "source": "picker"},
        {"source_path": "relative.txt", "source": "picker"},
        {"source_path": str(Path.cwd()), "source": 1},
        {"source_path": str(Path.cwd()), "source": "unknown"},
    ],
)
def test_attachment_adapter_rejects_noncanonical_stage_inputs(tmp_path: Path, payload) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("invalid-stage")
    adapter = ConversationAttachmentServiceAdapter(scope_store)

    with pytest.raises((ValueError, TypeError)):
        tuple(
            adapter.stage(
                scope,
                (payload,),
                operation_id="stage:invalid",
                progress=lambda _value: None,
                cancel_event=threading.Event(),
            )
        )


@pytest.mark.parametrize("count", [0, protocol.MAX_ATTACHMENT_STAGE_ITEMS + 1])
def test_attachment_adapter_enforces_bridge_batch_limit(tmp_path: Path, count: int) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("batch-limit")
    adapter = ConversationAttachmentServiceAdapter(scope_store)
    items = tuple({"source_path": str(tmp_path), "source": "picker"} for _ in range(count))
    with pytest.raises(ValueError, match="Cantidad"):
        tuple(
            adapter.stage(
                scope,
                items,
                operation_id="stage:limit",
                progress=lambda _value: None,
                cancel_event=threading.Event(),
            )
        )


def test_attachment_adapter_rejects_bad_limits_scope_type_and_disappearing_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope_store = _scope_store(tmp_path)
    with pytest.raises(ValueError, match="limites"):
        ConversationAttachmentServiceAdapter(scope_store, extraction_max_tokens=0)
    with pytest.raises(ValueError, match="limites"):
        ConversationAttachmentServiceAdapter(scope_store, extraction_max_preview_chars=0)

    adapter = ConversationAttachmentServiceAdapter(scope_store)
    with pytest.raises(TypeError, match="ConversationScope"):
        adapter.extraction(cast(ConversationScope, object()), "a" * 32)

    scope = scope_store.create("delete-race")
    source = tmp_path / "delete.txt"
    source.write_text("delete", encoding="utf-8")
    ref = tuple(
        adapter.stage(
            scope,
            ({"source_path": str(source.resolve()), "source": "picker"},),
            operation_id="stage:delete-race",
            progress=lambda _value: None,
            cancel_event=threading.Event(),
        )
    )[0]
    monkeypatch.setattr(ConversationAttachmentStore, "delete", lambda *_args, **_kwargs: False)
    with pytest.raises(FileNotFoundError, match="desaparecio"):
        adapter.remove(scope, ref.attachment_id)


def test_model_adapter_auto_binding_and_optional_engine_consumers(tmp_path: Path) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("models-auto")
    inventory_fake = _Inventory()
    adapter = ConversationModelSettingsAdapter(
        cast(ModelInventoryService, inventory_fake),
        ConversationModelSettingsService(inventory_fake),
        scope_store,
    )
    engine = SimpleNamespace(model_registry=None, tool_registry=None, response_cycle=None)

    adapter.sync_engine(engine, scope)

    assert engine.model_target_binding is None
    assert engine.model_target_allow_runtime_switching is False
    assert engine.reasoning_effort_override == scope.reasoning_effort.value


def test_model_and_command_adapters_reject_forged_or_untyped_scopes(tmp_path: Path) -> None:
    scope_store = _scope_store(tmp_path)
    scope = scope_store.create("models-owner")
    inventory_fake = _Inventory()
    models = ConversationModelSettingsAdapter(
        cast(ModelInventoryService, inventory_fake),
        ConversationModelSettingsService(inventory_fake),
        scope_store,
    )
    forged = replace(scope, scratch_directory=(tmp_path / "forged").resolve())
    with pytest.raises(PermissionError, match="owner"):
        tuple(models.list_models(forged))
    with pytest.raises(TypeError, match="ConversationScope"):
        models.set_effort(cast(ConversationScope, object()), ReasoningEffort.HIGH)
    with pytest.raises(TypeError, match="ConversationScope"):
        tuple(PublicCommandCatalogAdapter().list_commands(cast(ConversationScope, object())))


@pytest.mark.parametrize("mode", ["auto", "manual"])
@pytest.mark.parametrize(
    "origin, ready",
    [(ModelTargetOrigin.DISCOVERED, True), (ModelTargetOrigin.CONFIGURED, True), (ModelTargetOrigin.DISCOVERED, False)],
)
def test_auto_uses_verified_discovered_local_when_configured_default_is_missing(tmp_path, mode, origin, ready):
    scopes = _scope_store(tmp_path)
    scope = scopes.create("auto-discovery")
    inventory = _Inventory()
    inventory.manual = replace(inventory.manual, origin=origin, ready=ready)
    adapter = ConversationModelSettingsAdapter(
        cast(ModelInventoryService, inventory), ConversationModelSettingsService(inventory), scopes
    )
    engine = SimpleNamespace(
        model_registry=SimpleNamespace(selection=SimpleNamespace(mode=mode, allow_runtime_switching=True)),
        response_cycle=SimpleNamespace(),
    )
    adapter.sync_engine(engine, scope)
    if mode == "auto" and origin is ModelTargetOrigin.DISCOVERED and ready:
        assert engine.model_target_binding == ModelTargetBinding(inventory.manual, "local_default")
        assert engine.response_cycle.model_target_binding == engine.model_target_binding
    else:
        assert engine.model_target_binding is None
    assert scopes.load(scope.conversation_id).model_target_id == "auto"
