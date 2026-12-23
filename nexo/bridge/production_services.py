"""Adaptadores de produccion para componer el bridge Desktop con Nexo.

La frontera conserva los contratos de dominio. No expone rutas privadas de
adjuntos, no muta configuracion global de modelos y no interpreta prompts de
aprobacion.
"""

from __future__ import annotations

import base64
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Protocol, cast

import nexo.bridge.protocol as protocol
from nexo.attachment_semantics import AttachmentSemanticAnalyzer
from nexo.attachment_thumbnails import AttachmentThumbnailService
from nexo.attachment_turn_context import AttachmentTurnContextBuilder
from nexo.command_catalog import PUBLIC_COMMAND_CATALOG, PublicCommandDescriptor
from nexo.contracts import ReasoningEffort
from nexo.conversation_attachments import (
    AttachmentNotFoundError,
    AttachmentRef,
    AttachmentSource,
    AttachmentStageItem,
    AttachmentStageProgress,
    ConversationAttachmentStore,
)
from nexo.conversation_catalog import (
    ConversationCatalog,
    ConversationNotFoundError,
    ConversationRuntimeStatus,
    ConversationSummary,
)
from nexo.conversation_scope import ConversationScope, ConversationScopeStore
from nexo.credentials import CredentialInfo, CredentialStore, default_credential_store
from nexo.model_inventory import ModelInventoryService
from nexo.model_targets import (
    ConversationModelSettingsService,
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
    TurnModelSettingsSnapshot,
)

VerifiedStreamConsumer = Callable[[BinaryIO], None]


class _MutableEngineSettings(Protocol):
    conversation_scope: ConversationScope
    conversation_scope_store: ConversationScopeStore
    reasoning_effort_override: str
    conversation_model_turn_snapshot: TurnModelSettingsSnapshot
    model_target_binding: ModelTargetBinding | None
    model_target_allow_runtime_switching: bool


class ConversationCatalogLifecycleAdapter:
    """Expone ``ConversationCatalog`` mediante ``ConversationLifecyclePort``."""

    def __init__(self, catalog: ConversationCatalog) -> None:
        self._catalog = catalog

    def list_summaries(self, *, include_archived: bool = True) -> Iterable[ConversationSummary]:
        return self._catalog.list(include_archived=include_archived)

    def get_active_conversation_id(self) -> str | None:
        return self._catalog.active_conversation_id

    def contains(self, conversation_id: str) -> bool:
        try:
            self._catalog.get(conversation_id)
        except (ConversationNotFoundError, FileNotFoundError):
            return False
        return True

    def scope_for(self, conversation_id: str) -> ConversationScope:
        summary = self._catalog.get(conversation_id)
        return self._catalog.scope_store.load(summary.conversation_id)

    def create(self, *, title: str = "", activate: bool = True) -> ConversationSummary:
        return self._catalog.create(title=title or None, activate=activate)

    def activate(self, conversation_id: str) -> ConversationSummary:
        return self._catalog.activate(conversation_id)

    def rename(self, conversation_id: str, title: str) -> ConversationSummary:
        return self._catalog.rename(conversation_id, title)

    def archive(self, conversation_id: str) -> ConversationSummary:
        return self._catalog.archive(conversation_id)

    def restore(self, conversation_id: str) -> ConversationSummary:
        return self._catalog.restore(conversation_id)

    def set_runtime_status(
        self,
        conversation_id: str,
        *,
        runtime_status: str,
        queued_position: int | None,
    ) -> ConversationSummary:
        return self._catalog.set_runtime_status(
            conversation_id,
            ConversationRuntimeStatus.parse(runtime_status),
            queued_position=queued_position,
        )

    def ensure_title_from_first_message(self, conversation_id: str, text: str) -> ConversationSummary:
        return self._catalog.ensure_title_from_first_message(conversation_id, text)

    def delete(
        self,
        conversation_id: str,
        *,
        confirmed: bool,
        expected_updated_at: str,
    ) -> None:
        self._catalog.delete(
            conversation_id,
            confirmed=confirmed,
            expected_updated_at=expected_updated_at,
        )


class ConversationAttachmentServiceAdapter:
    """Adapta el store F3 sin entregar pathnames fuera del backend confiable."""

    def __init__(
        self,
        scope_store: ConversationScopeStore,
        *,
        restrict_attachment_sources: bool = False,
        open_consumer: VerifiedStreamConsumer | None = None,
        reveal_consumer: VerifiedStreamConsumer | None = None,
        extraction_max_tokens: int = 32_768,
        extraction_max_preview_chars: int = 128 * 1024,
        semantic_analyzer: AttachmentSemanticAnalyzer | None = None,
    ) -> None:
        if extraction_max_tokens <= 0 or extraction_max_preview_chars <= 0:
            raise ValueError("Los limites de extraccion deben ser positivos")
        self._scope_store = scope_store
        self._restrict_attachment_sources = restrict_attachment_sources
        self._open_consumer = open_consumer
        self._reveal_consumer = reveal_consumer
        self._extraction_max_tokens = extraction_max_tokens
        self._extraction_max_preview_chars = extraction_max_preview_chars
        self._semantic_analyzer = semantic_analyzer

    def stage(
        self,
        scope: ConversationScope,
        items: tuple[Mapping[str, object], ...],
        *,
        operation_id: str,
        progress: Callable[[Mapping[str, object]], None],
        cancel_event: threading.Event,
    ) -> Iterable[AttachmentRef]:
        store = self._store_for(scope)
        if not items or len(items) > protocol.MAX_ATTACHMENT_STAGE_ITEMS:
            raise ValueError("Cantidad de adjuntos fuera del limite del bridge")
        stage_items = tuple(self._stage_item(item) for item in items)

        def report(update: AttachmentStageProgress) -> None:
            progress(
                {
                    "item_index": update.item_index,
                    "item_count": update.item_count,
                    "name": update.display_name,
                    "completed_bytes": update.bytes_copied,
                    "total_bytes": update.total_bytes,
                    "status": "copying",
                }
            )

        result = store.stage_many(
            stage_items,
            operation_id=operation_id,
            progress_callback=report,
            cancellation=cancel_event,
            source_roots=scope.active_working_directories if self._restrict_attachment_sources else None,
        )
        return result.refs

    def remove(self, scope: ConversationScope, attachment_id: str) -> AttachmentRef:
        store = self._store_for(scope)
        ref = store.metadata(attachment_id, conversation_id=scope.conversation_id)
        if not store.delete(attachment_id, conversation_id=scope.conversation_id):
            raise FileNotFoundError("El adjunto desaparecio antes de completar su eliminacion")
        return ref

    def thumbnail(
        self,
        scope: ConversationScope,
        attachment_id: str,
        *,
        max_bytes: int,
    ) -> Mapping[str, object]:
        # Unica ruta de miniaturas: AttachmentThumbnailService (IDs validados, EXIF
        # descartado al re-renderizar, presupuesto de pixeles/bytes). Se genera bajo
        # demanda la primera vez; sin Pillow o sin imagen falla explicito.
        service = AttachmentThumbnailService(self._store_for(scope))
        try:
            payload = service.read(attachment_id, conversation_id=scope.conversation_id, max_bytes=max_bytes)
        except AttachmentNotFoundError:
            created = service.create(attachment_id, conversation_id=scope.conversation_id, max_bytes=max_bytes)
            return {
                "mime_type": created.mime_type,
                "data_base64": base64.b64encode(created.payload).decode("ascii"),
                "width": created.width,
                "height": created.height,
            }
        return {
            "mime_type": "image/png",
            "data_base64": base64.b64encode(payload).decode("ascii"),
        }

    def open(self, scope: ConversationScope, attachment_id: str) -> None:
        self._invoke_consumer(scope, attachment_id, self._open_consumer, operation="abrir")

    def reveal(self, scope: ConversationScope, attachment_id: str) -> None:
        self._invoke_consumer(scope, attachment_id, self._reveal_consumer, operation="revelar")

    def extraction(self, scope: ConversationScope, attachment_id: str) -> Mapping[str, object]:
        store = self._store_for(scope)
        context = AttachmentTurnContextBuilder(
            store,
            max_tokens=self._extraction_max_tokens,
            max_preview_chars=self._extraction_max_preview_chars,
            semantic_analyzer=self._semantic_analyzer,
        ).build(
            conversation_id=scope.conversation_id,
            attachment_ids=(attachment_id,),
            user_input="",
        )
        item = context.context_bundle.items[0]
        metadata = item.metadata
        payload: dict[str, object] = {
            "status": item.extraction_status,
            "text": item.sanitized_preview,
            "display_name": item.display_name,
            "mime_type": item.mime_type,
            "size_bytes": item.size_bytes,
            "extractor": str(metadata.get("extractor", "metadata")),
            "degraded": metadata.get("degraded") is True,
            "degraded_reason": str(metadata.get("degraded_reason", "")),
            "warnings": [str(value) for value in metadata.get("warnings", [])]
            if isinstance(metadata.get("warnings"), list)
            else [],
        }
        # Registro derivado completo (revision, preview integro <=100k, fase/profundidad): lo que el editor
        # necesita para corregir con comparacion de revision. Aditivo: el resto del mapa no cambia.
        record = store.load_artifact_record(attachment_id, conversation_id=scope.conversation_id)
        if record is not None:
            payload["artifact"] = record.to_public_dict()
        return payload

    def correct_extraction(
        self,
        scope: ConversationScope,
        attachment_id: str,
        *,
        preview: str,
        expected_revision: int,
    ) -> Mapping[str, object]:
        """Guarda la correccion del usuario como nueva revision del artefacto (CAS) y devuelve la extraccion."""
        store = self._store_for(scope)
        current = store.load_artifact_record(attachment_id, conversation_id=scope.conversation_id)
        if current is None:
            # Nunca se abrio la extraccion: se materializa el registro derivado y se compara contra el.
            self.extraction(scope, attachment_id)
            current = store.load_artifact_record(attachment_id, conversation_id=scope.conversation_id)
        if current is None:
            raise AttachmentNotFoundError("El adjunto no tiene artefacto de extraccion")
        updated = current.corrected(preview, expected_revision=expected_revision)
        store.save_artifact_record(updated, expected_revision=expected_revision)
        return self.extraction(scope, attachment_id)

    def _store_for(self, scope: ConversationScope) -> ConversationAttachmentStore:
        if not isinstance(scope, ConversationScope):
            raise TypeError("Se requiere un ConversationScope")
        current = self._scope_store.load(scope.conversation_id)
        if current.scratch_directory != scope.scratch_directory:
            raise PermissionError("El scope no pertenece al owner persistido")
        return ConversationAttachmentStore.for_existing_scope(
            self._scope_store,
            current.conversation_id,
        )

    @staticmethod
    def _stage_item(payload: Mapping[str, object]) -> AttachmentStageItem:
        if set(payload) != {"source_path", "source"}:
            raise ValueError("Cada adjunto requiere exactamente source_path y source")
        source_path = payload.get("source_path")
        source = payload.get("source")
        if not isinstance(source_path, str) or not source_path.strip():
            raise ValueError("source_path invalido")
        if "\x00" in source_path or source_path.casefold().startswith("file://"):
            raise ValueError("source_path invalido")
        normalized_path = Path(source_path)
        if not normalized_path.is_absolute():
            raise ValueError("source_path debe ser absoluto")
        if not isinstance(source, str):
            raise ValueError("source invalido")
        normalized_source = AttachmentSource(source)
        return AttachmentStageItem(source_path=normalized_path, source=normalized_source)

    def _invoke_consumer(
        self,
        scope: ConversationScope,
        attachment_id: str,
        consumer: VerifiedStreamConsumer | None,
        *,
        operation: str,
    ) -> None:
        if consumer is None:
            raise RuntimeError(f"Backend autorizado para {operation} adjuntos no configurado")
        self._store_for(scope).invoke_authorized_opener(
            consumer,
            attachment_id=attachment_id,
            conversation_id=scope.conversation_id,
        )


class ConversationModelSettingsAdapter:
    """Persiste settings por conversacion y prepara el snapshot del engine."""

    def __init__(
        self,
        inventory: ModelInventoryService,
        settings_service: ConversationModelSettingsService,
        scope_store: ConversationScopeStore,
    ) -> None:
        self._inventory = inventory
        self._settings_service = settings_service
        self._scope_store = scope_store

    def list_models(self, scope: ConversationScope) -> Iterable[ModelTarget]:
        self._load_owner(scope)
        options = self._inventory.selector_options()
        from nexo.cloud_license_gate import CLOUD_LICENSE_BLOCKER, cloud_profiles_block_reason

        if not cloud_profiles_block_reason():
            return options
        # Sin licencia cloud_profiles model.set los rechaza: el selector los marca no disponibles.
        return tuple(
            replace(target, ready=False, blocker=CLOUD_LICENSE_BLOCKER)
            if target.scope is ModelTargetScope.CLOUD
            else target
            for target in options
        )

    def set_model(self, scope: ConversationScope, model_id: str) -> ModelTarget:
        current = self._load_owner(scope)
        self._require_cloud_license(model_id)
        change = self._settings_service.change(current, model_target_id=model_id)
        updated = self._scope_store.update(
            current.conversation_id,
            lambda persisted: persisted.with_model_target(change.settings.model_target_id),
        )
        return self._inventory.resolve_target(updated.model_target_id).target

    def _require_cloud_license(self, model_id: str) -> None:
        if self._inventory.resolve_target(model_id).target.scope is not ModelTargetScope.CLOUD:
            return
        from nexo.cloud_license_gate import cloud_profiles_block_reason

        reason = cloud_profiles_block_reason()
        if reason:
            raise PermissionError(f"cloud_profiles: {reason}")

    def set_effort(self, scope: ConversationScope, effort: ReasoningEffort) -> ReasoningEffort:
        current = self._load_owner(scope)
        change = self._settings_service.change(current, reasoning_effort=effort)
        updated = self._scope_store.update(
            current.conversation_id,
            lambda persisted: persisted.with_reasoning_effort(change.settings.reasoning_effort),
        )
        return updated.reasoning_effort

    def sync_engine(self, engine: object, scope: ConversationScope) -> None:
        current = self._load_owner(scope)
        snapshot = self._settings_service.begin_turn(current)
        binding = self._inventory.resolve_target(snapshot.settings.model_target_id)
        registry = getattr(engine, "model_registry", None)
        selection = getattr(registry, "selection", None)
        allow_runtime_switching = bool(getattr(selection, "allow_runtime_switching", False))
        if binding.target.target_id == "auto" and getattr(selection, "mode", "") == "auto":
            local = tuple(
                target
                for target in self._inventory.selector_options()
                if target.target_id != "auto" and target.ready and target.scope is ModelTargetScope.LOCAL
            )
            # Default aliases can reference an uninstalled model on first run.
            # Keep healthy configured routing; otherwise use verified local discovery.
            if local and not any(target.origin is ModelTargetOrigin.CONFIGURED for target in local):
                binding = self._inventory.resolve_target(local[0].target_id)

        target_engine = cast(_MutableEngineSettings, engine)
        target_engine.conversation_scope = current
        target_engine.conversation_scope_store = self._scope_store
        resolver = getattr(getattr(engine, "tool_registry", None), "filesystem_scope_resolver", None)
        if resolver is not None:
            resolver.conversation_scope = current
        target_engine.reasoning_effort_override = snapshot.settings.reasoning_effort.value
        target_engine.conversation_model_turn_snapshot = snapshot
        target_engine.model_target_binding = None if binding.target.target_id == "auto" else binding
        target_engine.model_target_allow_runtime_switching = allow_runtime_switching
        response_cycle = getattr(engine, "response_cycle", None)
        if response_cycle is not None:
            response_cycle.conversation_model_turn_snapshot = snapshot
            response_cycle.model_target_binding = target_engine.model_target_binding
            response_cycle.model_target_allow_runtime_switching = allow_runtime_switching

    def _load_owner(self, scope: ConversationScope) -> ConversationScope:
        if not isinstance(scope, ConversationScope):
            raise TypeError("Se requiere un ConversationScope")
        current = self._scope_store.load(scope.conversation_id)
        if current.scratch_directory != scope.scratch_directory:
            raise PermissionError("El scope no pertenece al owner persistido")
        return current


class PublicCommandCatalogAdapter:
    """Publica el catalogo canonico sin mantener una copia mutable."""

    def list_commands(self, scope: ConversationScope) -> Iterable[PublicCommandDescriptor]:
        if not isinstance(scope, ConversationScope):
            raise TypeError("Se requiere un ConversationScope")
        return PUBLIC_COMMAND_CATALOG


@dataclass(frozen=True)
class CredentialDescriptor:
    """Metadata which is safe to render in Desktop; it never contains a key."""

    name: str
    hint: str
    storage: str
    source: str
    updated_at: str
    profiles: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "hint": self.hint,
            "storage": self.storage,
            "source": self.source,
            "updated_at": self.updated_at,
            "profiles": list(self.profiles),
        }


class DesktopCredentialSettingsAdapter:
    """Expose the existing secure ``CredentialStore`` without text commands.

    ``models.yaml`` remains the source for provider endpoints/models. Desktop
    manages the matching ``api_key_env`` aliases and shows their status without
    exposing either environment values or stored values.
    """

    def __init__(self, model_registry: object, store: CredentialStore | None = None) -> None:
        self._model_registry = model_registry
        self._store = store if store is not None else default_credential_store()

    def list_credentials(self, scope: ConversationScope) -> Iterable[CredentialDescriptor]:
        self._assert_scope(scope)
        profiles = self._profiles_by_credential()
        infos = {str(info.name): info for info in self._store.describe()}
        names = set(infos) | set(profiles)
        for default_name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            if os.getenv(default_name, "").strip():
                names.add(default_name)
        descriptors: list[CredentialDescriptor] = []
        for name in sorted(names):
            info = infos.get(name)
            env_active = bool(os.getenv(name, "").strip())
            if env_active:
                source, hint, storage = "environment", "Definida por el entorno", "environment"
            elif info is not None:
                source, hint, storage = "store", "", str(info.storage)
            else:
                source, hint, storage = "missing", "Sin configurar", ""
            descriptors.append(
                CredentialDescriptor(
                    name=name,
                    hint=hint,
                    storage=storage,
                    source=source,
                    updated_at="" if info is None else str(info.updated_at),
                    profiles=tuple(profiles.get(name, ())),
                )
            )
        return tuple(descriptors)

    def set_credential(self, scope: ConversationScope, name: str, secret: str) -> CredentialDescriptor:
        self._assert_scope(scope)
        info = self._store.set(name, secret)
        return self._descriptor_for(str(info.name), info)

    def delete_credential(self, scope: ConversationScope, name: str) -> bool:
        self._assert_scope(scope)
        return bool(self._store.delete(name))

    def _descriptor_for(self, name: str, info: CredentialInfo | None) -> CredentialDescriptor:
        env_active = bool(os.getenv(name, "").strip())
        return CredentialDescriptor(
            name=name,
            hint="Definida por el entorno" if env_active else ("" if info is not None else "Sin configurar"),
            storage="environment" if env_active else str(getattr(info, "storage", "")),
            source="environment" if env_active else "store",
            updated_at="" if info is None else str(getattr(info, "updated_at", "")),
            profiles=tuple(self._profiles_by_credential().get(name, ())),
        )

    def _profiles_by_credential(self) -> dict[str, tuple[str, ...]]:
        iter_profiles = getattr(self._model_registry, "iter_profiles", None)
        if not callable(iter_profiles):
            return {}
        raw_profiles = iter_profiles()
        if not isinstance(raw_profiles, Iterable):
            return {}
        profiles = cast(Iterable[object], raw_profiles)
        grouped: dict[str, list[str]] = {}
        for profile in profiles:
            name = str(getattr(profile, "api_key_env", "") or "").strip()
            if not name:
                continue
            label = str(getattr(profile, "alias", "") or getattr(profile, "provider", "") or name).strip()
            if label:
                grouped.setdefault(name, []).append(label)
        return {name: tuple(dict.fromkeys(values)) for name, values in grouped.items()}

    @staticmethod
    def _assert_scope(scope: ConversationScope) -> None:
        if not isinstance(scope, ConversationScope):
            raise TypeError("Se requiere un ConversationScope")
