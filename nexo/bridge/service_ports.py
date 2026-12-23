"""Ports estrechos para integrar el bridge con los otros frentes Desktop.

Este modulo no define copias de ConversationSummary, AttachmentRef,
ModelTarget ni PublicCommandDescriptor. Los ports conservan esas instancias y
solo serializan mediante ``to_dict`` en la frontera NDJSON.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

import nexo.bridge.protocol as protocol
from nexo.contracts import ReasoningEffort
from nexo.conversation_scope import ConversationScope
from nexo.storage import harden_directory, write_private_text

JsonObject = dict[str, Any]


class SupportsWireDict(Protocol):
    def to_dict(self) -> Mapping[str, object]: ...


SummaryT_co = TypeVar("SummaryT_co", bound=SupportsWireDict, covariant=True)
AttachmentRefT_co = TypeVar("AttachmentRefT_co", bound=SupportsWireDict, covariant=True)
ModelTargetT_co = TypeVar("ModelTargetT_co", bound=SupportsWireDict, covariant=True)
CommandT_co = TypeVar("CommandT_co", bound=SupportsWireDict, covariant=True)
CredentialT_co = TypeVar("CredentialT_co", bound=SupportsWireDict, covariant=True)


@runtime_checkable
class ConversationLifecyclePort(Protocol[SummaryT_co]):
    """Adapter del ConversationCatalog entregado por el Frente 1."""

    def list_summaries(self, *, include_archived: bool = True) -> Iterable[SummaryT_co]: ...

    def get_active_conversation_id(self) -> str | None: ...

    def contains(self, conversation_id: str) -> bool: ...

    def scope_for(self, conversation_id: str) -> ConversationScope: ...

    def create(self, *, title: str = "", activate: bool = True) -> SummaryT_co: ...

    def activate(self, conversation_id: str) -> SummaryT_co: ...

    def rename(self, conversation_id: str, title: str) -> SummaryT_co: ...

    def archive(self, conversation_id: str) -> SummaryT_co: ...

    def restore(self, conversation_id: str) -> SummaryT_co: ...

    def set_runtime_status(
        self,
        conversation_id: str,
        *,
        runtime_status: str,
        queued_position: int | None,
    ) -> SummaryT_co: ...

    def ensure_title_from_first_message(
        self,
        conversation_id: str,
        text: str,
    ) -> SummaryT_co: ...

    def delete(
        self,
        conversation_id: str,
        *,
        confirmed: bool,
        expected_updated_at: str,
    ) -> None: ...


@runtime_checkable
class ConversationAttachmentPort(Protocol[AttachmentRefT_co]):
    """Adapter del ConversationAttachmentService entregado por el Frente 3.

    ``stage`` debe observar ``cancel_event`` durante toda copia, informar
    progreso mediante ``progress`` y borrar cualquier parcial antes de retornar
    o propagar una cancelacion. Un retorno exitoso declara que todo el batch ya
    fue comprometido atomicamente; una senal tardia no revierte ni oculta esas
    refs. Cada AttachmentRef debe exponer el DTO publico de nueve campos y su
    ``conversation_id`` debe coincidir con ``scope``. El bridge ejecuta este
    metodo fuera del reader.
    """

    def stage(
        self,
        scope: ConversationScope,
        items: tuple[Mapping[str, object], ...],
        *,
        operation_id: str,
        progress: Callable[[Mapping[str, object]], None],
        cancel_event: threading.Event,
    ) -> Iterable[AttachmentRefT_co]: ...

    def remove(self, scope: ConversationScope, attachment_id: str) -> AttachmentRefT_co: ...

    def thumbnail(
        self,
        scope: ConversationScope,
        attachment_id: str,
        *,
        max_bytes: int,
    ) -> Mapping[str, object]: ...

    def open(self, scope: ConversationScope, attachment_id: str) -> None: ...

    def reveal(self, scope: ConversationScope, attachment_id: str) -> None: ...

    def extraction(self, scope: ConversationScope, attachment_id: str) -> Mapping[str, object]: ...


@runtime_checkable
class AttachmentExtractionCorrectionPort(Protocol):
    """Capacidad OPCIONAL de ``ConversationAttachmentPort``: corregir el preview extraido de un adjunto.

    Es un puerto aparte para no romper a los adapters antiguos: el bridge solo anuncia la feature
    ``attachment_extraction_edit`` si el puerto real lo implementa. ``expected_revision`` es una
    comparacion-y-guardado: si el artefacto cambio, el adapter lanza ``AttachmentArtifactConflictError``.
    Devuelve el mismo mapa que ``extraction`` (ya con el campo ``artifact`` actualizado).
    """

    def correct_extraction(
        self,
        scope: ConversationScope,
        attachment_id: str,
        *,
        preview: str,
        expected_revision: int,
    ) -> Mapping[str, object]: ...


@runtime_checkable
class ModelSettingsPort(Protocol[ModelTargetT_co]):
    """Adapter de inventario/model settings entregado por el Frente 4."""

    def list_models(self, scope: ConversationScope) -> Iterable[ModelTargetT_co]: ...

    def set_model(self, scope: ConversationScope, model_id: str) -> ModelTargetT_co: ...

    def set_effort(self, scope: ConversationScope, effort: ReasoningEffort) -> ReasoningEffort: ...

    def sync_engine(self, engine: object, scope: ConversationScope) -> None: ...


@runtime_checkable
class PublicCommandCatalogPort(Protocol[CommandT_co]):
    """Adapter del catalogo publico de comandos entregado por el Frente 6."""

    def list_commands(self, scope: ConversationScope) -> Iterable[CommandT_co]: ...


@runtime_checkable
class CredentialSettingsPort(Protocol[CredentialT_co]):
    """Secure credential operations for the Desktop bridge.

    The only value-bearing argument is ``secret`` in ``set_credential``. Ports
    must never return it, log it, or put it into an exception message. Every
    returned DTO is display-safe metadata only.
    """

    def list_credentials(self, scope: ConversationScope) -> Iterable[CredentialT_co]: ...

    def set_credential(self, scope: ConversationScope, name: str, secret: str) -> CredentialT_co: ...

    def delete_credential(self, scope: ConversationScope, name: str) -> bool: ...


@runtime_checkable
class RuntimeApprovalPort(Protocol):
    """Reanuda/rechaza el intento durable de un job, nunca un prompt textual.

    El adapter composition-root debe registrar el grant ligado al fingerprint y
    continuar el mismo snapshot/attempt server-owned. No puede reconstruir el
    turno desde ``job.input_query`` ni persistir ``/approve`` como mensaje.
    Debe releer job/artifact, comparar ``expected_fingerprint`` justo antes del
    grant y fallar cerrado ante cualquier TOCTOU. El bridge lineariza cancel
    antes de entrar a ``resolve``: una vez iniciada esta llamada, el intento se
    considera comprometido y una cancelacion tardia no puede falsear su salida.
    """

    def resolve(
        self,
        engine: object,
        scope: ConversationScope,
        *,
        decision: str,
        conversation_id: str,
        turn_id: str,
        job_id: str,
        token: str,
        expected_fingerprint: str,
    ) -> object: ...


@runtime_checkable
class BridgeStatePort(Protocol):
    """Persistencia atomica del estado bridge-owned (pool/seleccion)."""

    def load(self) -> Mapping[str, object]: ...

    def save(self, state: Mapping[str, object]) -> None: ...


class MemoryBridgeStatePort:
    """Fake/adaptador del checkpoint; util en pruebas sin persistencia real."""

    def __init__(self, initial: Mapping[str, object] | None = None) -> None:
        self._lock = threading.RLock()
        self._state: JsonObject = dict(initial or {})

    def load(self) -> Mapping[str, object]:
        with self._lock:
            return _json_copy(self._state)

    def save(self, state: Mapping[str, object]) -> None:
        with self._lock:
            self._state = _json_copy(dict(state))


class FileBridgeStatePort:
    """Adapter durable bridge-owned hasta que el catalogo provea su port.

    No persiste modelos de otros frentes: solo IDs, limite y estados de
    operaciones. Las escrituras son privadas y reemplazadas atomicamente por la
    utilidad de storage existente.
    """

    SCHEMA = "nexo.desktop_bridge.runtime"
    VERSION = 1

    def __init__(self, data_root: Path) -> None:
        root = Path(data_root).expanduser().resolve() / "bridge"
        root.mkdir(parents=True, exist_ok=True)
        harden_directory(root)
        self._path = root / "runtime-state.json"
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> Mapping[str, object]:
        with self._lock:
            try:
                payload = json.loads(self._path.read_text(encoding="utf-8", errors="strict"))
            except FileNotFoundError:
                return {}
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("Estado durable del bridge ilegible") from exc
        if not isinstance(payload, dict):
            raise ValueError("Estado durable del bridge no es un objeto")
        if payload.get("schema") != self.SCHEMA or payload.get("version") != self.VERSION:
            raise ValueError("Schema/version del estado durable del bridge invalido")
        state = payload.get("state")
        if not isinstance(state, dict):
            raise ValueError("Payload del estado durable del bridge invalido")
        copied = _json_copy_strict(state)
        _validate_persisted_state(copied)
        return copied

    def save(self, state: Mapping[str, object]) -> None:
        payload = {
            "schema": self.SCHEMA,
            "version": self.VERSION,
            "state": _json_copy_strict(dict(state)),
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        with self._lock:
            write_private_text(self._path, rendered, retries=3)


def payload_from_contract(value: object) -> JsonObject:
    """Convierte una instancia de dominio sin conocer ni copiar su taxonomia."""

    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        payload = to_dict()
        if isinstance(payload, Mapping):
            return {str(key): item for key, item in payload.items()}
    raise TypeError(f"El servicio devolvio un contrato no serializable: {type(value).__name__}")


def payloads_from_contracts(values: Iterable[object]) -> list[JsonObject]:
    return [payload_from_contract(value) for value in values]


def summary_is_archived(summary: Mapping[str, object]) -> bool:
    """Un resumen de conversacion ya serializado esta archivado (``archived`` o ``archived_at``)."""

    if summary.get("archived") is True:
        return True
    archived_at = summary.get("archived_at")
    return isinstance(archived_at, str) and bool(archived_at.strip())


def _json_copy(value: JsonObject) -> JsonObject:
    try:
        copied = json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        return {}
    return dict(copied) if isinstance(copied, dict) else {}


def _json_copy_strict(value: JsonObject) -> JsonObject:
    try:
        copied = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("Estado durable del bridge no es JSON seguro") from exc
    if not isinstance(copied, dict):
        raise ValueError("Estado durable del bridge no es un objeto")
    return dict(copied)


def _validate_persisted_state(state: JsonObject) -> None:
    if "parallelism" in state:
        protocol.validate_parallelism(state["parallelism"])
    revision = state.get("revision", 0)
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise ValueError("revision durable del bridge invalida")
    active_conversation_id = state.get("active_conversation_id")
    if active_conversation_id is not None:
        protocol.validate_conversation_id(active_conversation_id)

    seen_pairs: set[tuple[str, str]] = set()
    seen_live_conversations: set[str] = set()
    for collection in ("active", "queued", "recovery"):
        raw_items = state.get(collection, [])
        if not isinstance(raw_items, list):
            raise ValueError(f"Coleccion durable {collection} invalida")
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError(f"Item durable {collection} invalido")
            conversation_id = protocol.validate_conversation_id(item.get("conversation_id"))
            operation_id = protocol.validate_operation_id(item.get("operation_id"))
            pair = (conversation_id, operation_id)
            if pair in seen_pairs:
                raise ValueError("Operacion durable duplicada")
            seen_pairs.add(pair)
            if collection in {"active", "queued"}:
                if conversation_id in seen_live_conversations:
                    raise ValueError("Conversacion durable tiene operaciones simultaneas")
                seen_live_conversations.add(conversation_id)
            if collection == "queued":
                position = item.get("position")
                if isinstance(position, bool) or not isinstance(position, int) or position < 1:
                    raise ValueError("Posicion durable de cola invalida")
            if collection == "recovery":
                if item.get("status") != protocol.RUNTIME_INTERRUPTED:
                    raise ValueError("Estado durable de recovery invalido")
                if item.get("prior_status") not in {protocol.RUNTIME_RUNNING, protocol.RUNTIME_QUEUED}:
                    raise ValueError("Estado previo durable invalido")
