"""Multiplexor de un solo sidecar sobre engines conversacionales aislados."""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.attachment_cancellation import AttachmentStageCancellation
from nexo.attachment_source_policy import AttachmentSourceRejected
from nexo.bridge.attachment_payload import protocol_safe_attachment_payload
from nexo.bridge.conversation_delete import ConversationDeleteMixin
from nexo.bridge.default_handlers import default_request_handlers, registered_features
from nexo.bridge.handlers import RequestContext, RequestHandler, validate_request_handlers
from nexo.bridge.intercom import BridgeIntercomCoordinator
from nexo.bridge.leased_engines import LeasedEngineFactory
from nexo.bridge.mission_conductor import mission_conductor_enabled
from nexo.bridge.recovery import emit_offer
from nexo.bridge.runtime_pool import ConversationRuntimePool, PoolOperation, PoolSnapshot
from nexo.bridge.service_ports import (
    BridgeStatePort,
    ConversationAttachmentPort,
    ConversationLifecyclePort,
    CredentialSettingsPort,
    MemoryBridgeStatePort,
    ModelSettingsPort,
    PublicCommandCatalogPort,
    RuntimeApprovalPort,
    payload_from_contract,
    payloads_from_contracts,
    summary_is_archived,
)
from nexo.bridge.session import BridgeSession
from nexo.contracts import ReasoningEffort
from nexo.conversation_lease import ConversationLeaseBusy
from nexo.conversation_scope import ConversationScope
from nexo.redaction import redact_sensitive_text
from nexo.workspace_locks import WorkspaceLockManager

Emit = Callable[[dict[str, Any]], None]
EngineFactory = Callable[[str], Any]
_MAX_SEEN_ATTACHMENT_OPERATIONS = 4096


class _AttachmentCancelled(Exception):
    pass


@dataclass
class _AttachmentStageOperation:
    conversation_id: str
    request_id: Any
    operation_id: str
    items: tuple[dict[str, object], ...]
    cancel_event: AttachmentStageCancellation
    worker: threading.Thread | None = None


class WorkspaceLockAuthorityPort(Protocol):
    def bind(self, engine: Any) -> None: ...


class SharedWorkspaceLockAuthority:
    """Comparte un WorkspaceLockManager por raiz canonica de workspace."""

    def __init__(self, data_root: Path) -> None:
        self._root = Path(data_root).expanduser().resolve() / "bridge" / "workspace-locks"
        self._root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._managers: dict[str, WorkspaceLockManager] = {}

    def bind(self, engine: Any) -> None:
        workspace = _workspace_for_engine(engine)
        key = os.path.normcase(str(workspace))
        with self._lock:
            manager = self._managers.get(key)
            if manager is None:
                digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
                manager = WorkspaceLockManager.for_data_dir(self._root / digest)
                self._managers[key] = manager
        _bind_workspace_manager(engine, manager)


class BridgeMultiplexer(ConversationDeleteMixin):
    """Despacha requests globales y conversacionales sin mezclar estado."""

    def __init__(
        self,
        engine_factory: EngineFactory,
        emit: Emit,
        *,
        initial_conversation_id: str,
        state_port: BridgeStatePort | None = None,
        lifecycle: ConversationLifecyclePort[Any] | None = None,
        attachments: ConversationAttachmentPort[Any] | None = None,
        model_settings: ModelSettingsPort[Any] | None = None,
        commands: PublicCommandCatalogPort[Any] | None = None,
        credentials: CredentialSettingsPort[Any] | None = None,
        runtime_approvals: RuntimeApprovalPort | None = None,
        workspace_authority: WorkspaceLockAuthorityPort | None = None,
        allow_legacy_lifecycle_status_port: bool = False,
        defer_engine_creation: bool = False,
        request_handlers: Mapping[str, RequestHandler] | None = None,
        mission_conductor_default: bool = False,
        drain_on_close: bool = False,
    ) -> None:
        self._engine_factory = engine_factory
        self._mission_conductor_default = mission_conductor_default
        self._drain_on_close = drain_on_close
        self._emit_target = emit
        self._state_port = state_port or MemoryBridgeStatePort()
        self._lifecycle = lifecycle
        self._attachments = attachments
        self._model_settings = model_settings
        self._commands = commands
        self._credentials = credentials
        self._runtime_approvals = runtime_approvals
        self._workspace_authority = workspace_authority
        self._defer_engine_creation = defer_engine_creation
        self._request_handlers = validate_request_handlers(
            default_request_handlers() if request_handlers is None else request_handlers
        )
        if model_settings is not None and not callable(getattr(model_settings, "sync_engine", None)):
            raise TypeError("ModelSettingsPort debe implementar sync_engine")
        required_lifecycle_methods = (
            "get_active_conversation_id",
            "ensure_title_from_first_message",
            "set_runtime_status",
        )
        missing_lifecycle_methods = [
            name
            for name in required_lifecycle_methods
            if lifecycle is not None and not callable(getattr(lifecycle, name, None))
        ]
        if missing_lifecycle_methods and not allow_legacy_lifecycle_status_port:
            raise TypeError("ConversationLifecyclePort incompleto: " + ", ".join(missing_lifecycle_methods))
        runtime_setter = getattr(lifecycle, "set_runtime_status", None)
        self._sync_lifecycle_runtime = callable(runtime_setter)
        self._lock = threading.RLock()
        self._creation = threading.Condition(self._lock)
        self._persist_lock = threading.RLock()
        self._pool_change_lock = threading.RLock()
        self._catalog_status_lock = threading.RLock()
        self._sessions: dict[str, BridgeSession] = {}
        self._creating: set[str] = set()
        self._attachment_operations: dict[str, _AttachmentStageOperation] = {}
        self._seen_attachment_operation_ids: OrderedDict[str, None] = OrderedDict()
        self._title_workers: set[threading.Thread] = set()
        self._request_workers: set[threading.Thread] = set()
        self._deferred_actions: dict[str, deque[Callable[[], object]]] = {}
        self._deferred_running: set[str] = set()
        self._title_attempted: set[str] = set()
        self._catalog_runtime: dict[str, tuple[str, int | None]] = {}
        self._catalog_status_failures: set[tuple[str, str, int | None]] = set()
        self._restored_awaiting_conversations: set[str] = set()
        self._state_error_reported = False
        self._closed = False
        self._ready_for_events = False
        restored = self._load_state()
        initial = protocol.validate_conversation_id(initial_conversation_id)
        (
            self._active_conversation_id,
            self._known_conversations,
            self._archived_conversations,
        ) = self._restore_catalog_authority(
            initial,
            restored,
        )
        restored = self._merge_catalog_recovery(restored)
        self._pool = ConversationRuntimePool(restored_state=restored, on_change=self._on_pool_change)
        self._last_queue_positions: dict[tuple[str, str], int] = {}
        initial_pool_snapshot = self._pool.snapshot()
        self._last_pool_revision = initial_pool_snapshot.revision
        self._sync_pool_snapshot(initial_pool_snapshot)
        self._persist_state()
        intercom_base = getattr(getattr(self._state_port, "path", None), "parent", None) or getattr(
            getattr(getattr(self._lifecycle, "_catalog", None), "scope_store", None), "data_root", None
        )
        self._intercom_temp_path: Path | None = None

        def _intercom_root() -> Path:
            if intercom_base is not None:
                return Path(intercom_base)
            if self._intercom_temp_path is None:
                self._intercom_temp_path = Path(tempfile.mkdtemp(prefix="nexo-intercom-"))
            return self._intercom_temp_path

        self._intercom = BridgeIntercomCoordinator(
            data_root=_intercom_root,
            lifecycle=self._lifecycle,
            pool=self._pool,
            scope_for=self._scope_for,
            session_for=self._session_for,
            session_if_loaded=lambda cid: self._sessions.get(cid),
            emit=self._emit,
            active_conversation_id=lambda: self.active_conversation_id,
            register_known=lambda cid: self._known_conversations.add(cid),
            persist_state=self._persist_state,
            emit_catalog=self._emit_catalog,
            model_settings=self._model_settings,
        )
        self._ready_for_events = True

    @property
    def pool(self) -> ConversationRuntimePool:
        return self._pool

    @property
    def intercom(self) -> BridgeIntercomCoordinator:
        return self._intercom

    def spawn_background_conversation(
        self,
        parent_conversation_id: str,
        *,
        title: str = "",
        permission_mode: str | None = None,
        model_target_id: str = "",
        reasoning_effort: str = "",
        turn_id: str = "",
    ):
        return self._intercom.spawn_background_conversation(
            parent_conversation_id,
            title=title,
            permission_mode=permission_mode,
            model_target_id=model_target_id,
            reasoning_effort=reasoning_effort,
            turn_id=turn_id,
        )

    def dispatch_intercom_turn(self, source_conversation_id: str, target_conversation_id: str, **kwargs: Any):
        return self._intercom.dispatch_intercom_turn(source_conversation_id, target_conversation_id, **kwargs)

    @property
    def active_conversation_id(self) -> str:
        with self._lock:
            return self._active_conversation_id

    def _emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
        if event.get("type") == protocol.EVT_RUNTIME_STATUS:
            conversation_id = protocol.validate_conversation_id(event.get("conversation_id"))
            status = str(event.get("status", "") or "")
            self._sync_catalog_status(conversation_id, status, None)
        elif event.get("type") == protocol.EVT_QUEUED_POSITION:
            conversation_id = protocol.validate_conversation_id(event.get("conversation_id"))
            self._sync_catalog_status(
                conversation_id,
                protocol.RUNTIME_QUEUED,
                int(event.get("position", 0) or 0),
            )
        self._emit_target(dict(event))

    def handle(self, request: dict[str, Any]) -> bool:
        rtype = str(request.get("type", "") or "")
        request_id = request.get("id")
        if rtype == protocol.REQ_HELLO:
            self._handle_hello()
            return True
        if rtype == protocol.REQ_SHUTDOWN:
            self._emit(events.ack(request_id))
            self.close()
            return False
        with self._lock:
            if self._closed:
                return False
        if rtype not in protocol.REQUEST_TYPES:
            self._emit(events.error(f"Tipo de request desconocido: {rtype}"))
            return True
        if rtype == protocol.REQ_PARALLELISM_SET:
            self._handle_parallelism(request_id, request)
            return True
        if rtype == protocol.REQ_CONVERSATION_LIST:
            self._handle_conversation_list(request_id)
            return True
        if rtype == protocol.REQ_CONVERSATION_CREATE:
            self._handle_conversation_create(request_id, request)
            return True
        try:
            conversation_id = protocol.request_conversation_id(request)
        except ValueError as exc:
            self._emit(events.error(str(exc)))
            return True
        archived_lifecycle_request = rtype in {
            protocol.REQ_CONVERSATION_RENAME,
            protocol.REQ_CONVERSATION_RESTORE,
            protocol.REQ_CONVERSATION_DELETE,
        }
        if not self._is_known(conversation_id) and not (
            archived_lifecycle_request and self._is_cataloged(conversation_id)
        ):
            self._emit(events.error("Conversacion desconocida", conversation_id=conversation_id))
            return True
        if rtype == protocol.REQ_CONVERSATION_ACTIVATE:
            self._handle_activate(request_id, conversation_id)
            return True
        if rtype in {
            protocol.REQ_CONVERSATION_RENAME,
            protocol.REQ_CONVERSATION_ARCHIVE,
            protocol.REQ_CONVERSATION_RESTORE,
            protocol.REQ_CONVERSATION_DELETE,
        }:
            try:
                guard = (
                    self._engine_factory.guard(conversation_id)
                    if isinstance(self._engine_factory, LeasedEngineFactory)
                    else nullcontext()
                )
                with guard:
                    self._handle_lifecycle(request_id, conversation_id, rtype, request)
            except (ConversationLeaseBusy, OSError) as exc:
                self._emit(events.error(str(exc), conversation_id=conversation_id, request_id=request_id))
            return True
        if rtype == protocol.REQ_ATTACHMENT_CANCEL:
            self._handle_attachment_cancel(request_id, conversation_id, request)
            return True
        if rtype in {
            protocol.REQ_ATTACHMENT_STAGE,
            protocol.REQ_ATTACHMENT_REMOVE,
            protocol.REQ_ATTACHMENT_THUMBNAIL,
            protocol.REQ_ATTACHMENT_OPEN,
            protocol.REQ_ATTACHMENT_REVEAL,
            protocol.REQ_ATTACHMENT_EXTRACTION,
        }:
            self._handle_attachment(request_id, conversation_id, rtype, request)
            return True
        if rtype in {protocol.REQ_MODEL_LIST, protocol.REQ_MODEL_SET, protocol.REQ_EFFORT_SET}:
            if self._should_defer_session_creation(conversation_id):
                self._defer_conversation_action(
                    conversation_id,
                    lambda: self._handle_model(request_id, conversation_id, rtype, request),
                )
                return True
            self._handle_model(request_id, conversation_id, rtype, request)
            return True
        if rtype == protocol.REQ_COMMANDS_LIST:
            self._handle_commands(request_id, conversation_id)
            return True
        if rtype in {
            protocol.REQ_CREDENTIALS_LIST,
            protocol.REQ_CREDENTIALS_SET,
            protocol.REQ_CREDENTIALS_DELETE,
        }:
            self._handle_credentials(request_id, conversation_id, rtype, request)
            return True
        if self._should_defer_session_creation(conversation_id):
            self._defer_conversation_action(
                conversation_id,
                lambda: self._handle_session_request(conversation_id, request),
            )
            return True
        return self._handle_session_request(conversation_id, request)

    def _handle_session_request(self, conversation_id: str, request: dict[str, Any]) -> bool:
        handler = self._request_handlers.get(str(request.get("type", "") or ""))
        if handler is not None:
            return self._run_request_handler(handler, conversation_id, request)
        try:
            session = self._session_for(conversation_id)
        except Exception as exc:  # noqa: BLE001 - la creacion de un engine no tumba el sidecar
            self._emit(
                events.error(
                    f"No se pudo abrir la conversacion: {type(exc).__name__}: {exc}",
                    conversation_id=conversation_id,
                )
            )
            return True
        return session.handle(request)

    def _run_request_handler(self, handler: RequestHandler, conversation_id: str, request: dict[str, Any]) -> bool:
        context = RequestContext(
            request_type=str(request.get("type", "") or ""),
            conversation_id=conversation_id,
            request_id=request.get("id"),
            emit=self._emit,
            scope=lambda: self._scope_for(conversation_id),
            session=lambda: self._session_for(conversation_id),
            sessions=self.open_sessions,
            attachments=lambda: self._attachments,
            defer=lambda action: self._defer_conversation_action(conversation_id, action),
        )
        try:
            handler(context, request)
        except Exception as exc:  # noqa: BLE001 - un handler registrado no tumba el reader
            message = f"{context.request_type}: {type(exc).__name__}: {exc}"
            self._emit(events.error(message, conversation_id=conversation_id, request_id=context.request_id))
        return True

    def open_sessions(self) -> tuple[BridgeSession, ...]:
        with self._lock:
            return tuple(self._sessions.values())

    def wait(self, timeout: float | None = None) -> None:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        self._wait_request_workers(deadline)
        with self._lock:
            sessions = tuple(self._sessions.values())
        for session in sessions:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            session.wait(remaining)
        self._wait_attachment_workers(deadline)
        self._wait_title_workers(deadline)

    def close(self, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._creation:
            if self._closed:
                return
            self._closed = True
            sessions = tuple(self._sessions.values())
            self._sessions.clear()
            attachment_operations = tuple(self._attachment_operations.values())
            self._creation.notify_all()
        for operation in attachment_operations:
            operation.cancel_event.request_cancel()
        # Durante shutdown no se invocan ports externos desde el callback del
        # pool: alguno puede estar bloqueado en otro worker. El ultimo snapshot
        # activo/FIFO ya durable se restaura como interrupted al reiniciar.
        self._pool.close(notify=False)
        for session in sessions:
            try:
                session.close(max(0.0, deadline - time.monotonic()))
            except Exception:  # noqa: BLE001 - cerrar una sesion no omite las demas
                continue
        self._wait_attachment_workers(deadline)
        self._wait_title_workers(deadline)
        self._wait_request_workers(deadline)
        self._pool.wait_for_idle(max(0.0, deadline - time.monotonic()))
        if self._drain_on_close:
            for session in sessions:
                session.wait()
                session.wait_missions_closed()
                session.close(timeout=0)
        if isinstance(self._engine_factory, LeasedEngineFactory):
            self._engine_factory.close_unused()
        if self._intercom_temp_path is not None:
            shutil.rmtree(self._intercom_temp_path, ignore_errors=True)
            self._intercom_temp_path = None

    def _handle_hello(self) -> None:
        # El opt-in activa el engine inicial y su worker antes de anunciar la feature.
        session = None
        if self._checkpoint_offers_enabled() or mission_conductor_enabled(self._mission_conductor_default):
            session = self._session_for(self.active_conversation_id)
        snapshot = self._pool.snapshot()
        self._emit(
            events.ready(
                {
                    "streaming": True,
                    "network": False,
                    "processing": "threaded_cancelable",
                    "core": {
                        "requests": sorted(protocol.CORE_REQUEST_TYPES),
                        "events": sorted(protocol.CORE_EVENT_TYPES),
                    },
                    "features": {
                        **protocol.ANNOUNCED_FEATURES,
                        **registered_features(self._request_handlers, self._attachments),
                        **(
                            {"missions": 1}
                            if any(session.mission_conductor_active for session in tuple(self._sessions.values()))
                            else {}
                        ),
                    },
                }
            )
        )
        self._emit(events.parallelism_changed(snapshot.parallelism))
        if self._lifecycle is not None:
            self._emit_catalog()
        for item in snapshot.recovery:
            if not self._is_cataloged(str(item["conversation_id"])):
                continue
            self._emit(
                events.runtime_status(
                    item["conversation_id"],
                    protocol.RUNTIME_INTERRUPTED,
                    operation_id=item["operation_id"],
                    recovery=True,
                )
            )
        if snapshot.recovery:
            self._pool.clear_recovery()
        if self._checkpoint_offers_enabled() and session is not None:
            emit_offer(session)

    def _checkpoint_offers_enabled(self) -> bool:
        return self._mission_conductor_default and isinstance(self._engine_factory, LeasedEngineFactory)

    def _handle_parallelism(self, request_id: Any, request: Mapping[str, Any]) -> None:
        try:
            limit = protocol.validate_parallelism(request.get("parallelism"))
            self._pool.set_parallelism(limit)
        except ValueError as exc:
            self._emit(events.error(str(exc)))
            return
        self._emit(events.ack(request_id))
        self._emit(events.parallelism_changed(limit))

    def _handle_conversation_list(self, request_id: Any) -> None:
        if self._lifecycle is None:
            self._emit(events.error("Servicio de conversaciones no disponible"))
            return
        self._emit(events.ack(request_id))
        self._emit_catalog()

    def _handle_conversation_create(self, request_id: Any, request: Mapping[str, Any]) -> None:
        if self._lifecycle is None:
            self._emit(events.error("Servicio de conversaciones no disponible"))
            return
        title = request.get("title", "")
        if not isinstance(title, str):
            self._emit(events.error("title debe ser texto"))
            return
        try:
            summary = self._lifecycle.create(title=title, activate=True)
            payload = payload_from_contract(summary)
            conversation_id = protocol.validate_conversation_id(payload.get("conversation_id"))
        except Exception as exc:  # noqa: BLE001 - el port controla su error de dominio
            self._emit(events.error(f"conversation.create: {type(exc).__name__}: {exc}"))
            return
        with self._lock:
            self._known_conversations.add(conversation_id)
            self._archived_conversations.discard(conversation_id)
            self._active_conversation_id = conversation_id
        self._persist_state()
        self._emit(events.ack(request_id))
        self._emit(events.conversation_changed(conversation_id, payload, change="created"))
        self._emit_catalog()

    def _handle_activate(self, request_id: Any, conversation_id: str) -> None:
        try:
            summary = self._lifecycle.activate(conversation_id) if self._lifecycle is not None else None
        except Exception as exc:  # noqa: BLE001
            self._emit(
                events.error(
                    f"conversation.activate: {type(exc).__name__}: {exc}",
                    conversation_id=conversation_id,
                )
            )
            return
        with self._lock:
            self._active_conversation_id = conversation_id
            session = self._sessions.get(conversation_id)
        self._persist_state()
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        if summary is not None:
            self._emit(
                events.conversation_changed(
                    conversation_id,
                    payload_from_contract(summary),
                    change="active",
                )
            )
        if self._checkpoint_offers_enabled() and session is not None:
            emit_offer(session)

    def _handle_lifecycle(
        self,
        request_id: Any,
        conversation_id: str,
        rtype: str,
        request: Mapping[str, Any],
    ) -> None:
        if rtype == protocol.REQ_CONVERSATION_DELETE:
            self._handle_delete(request_id, conversation_id, request)
            return
        lifecycle = self._lifecycle
        if lifecycle is None:
            self._emit(events.error("Servicio de conversaciones no disponible", conversation_id=conversation_id))
            return
        with self._lock:
            session = self._sessions.get(conversation_id)
            background_busy = conversation_id in self._creating or conversation_id in self._deferred_running
        if rtype == protocol.REQ_CONVERSATION_ARCHIVE and (
            background_busy or self._pool.has_operation(conversation_id) or (session is not None and session.is_busy())
        ):
            self._emit(
                events.error(
                    "No se puede archivar una conversacion con trabajo pendiente",
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            return
        try:
            if rtype == protocol.REQ_CONVERSATION_RENAME:
                title = request.get("title", "")
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("title es obligatorio")
                result = lifecycle.rename(conversation_id, title.strip())
            elif rtype == protocol.REQ_CONVERSATION_ARCHIVE:
                result = lifecycle.archive(conversation_id)
            else:
                result = lifecycle.restore(conversation_id)
        except Exception as exc:  # noqa: BLE001
            self._emit(events.error(f"{rtype}: {type(exc).__name__}: {exc}", conversation_id=conversation_id))
            return
        if rtype == protocol.REQ_CONVERSATION_ARCHIVE:
            self._retire_session(conversation_id)
        reconciled = (
            self._reconcile_active_conversation()
            if rtype in {protocol.REQ_CONVERSATION_ARCHIVE, protocol.REQ_CONVERSATION_RESTORE}
            else None
        )
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        if result is not None:
            self._emit(
                events.conversation_changed(
                    conversation_id,
                    payload_from_contract(result),
                    change=rtype.removeprefix("conversation."),
                )
            )
        self._emit_reconciled(reconciled)
        self._emit_catalog()

    def _emit_reconciled(self, reconciled: tuple[object, str] | None) -> None:
        if reconciled is None:
            return
        summary, change = reconciled
        payload = payload_from_contract(summary)
        self._emit(
            events.conversation_changed(
                protocol.validate_conversation_id(payload.get("conversation_id")),
                payload,
                change=change,
            )
        )

    def _handle_attachment(
        self,
        request_id: Any,
        conversation_id: str,
        rtype: str,
        request: Mapping[str, Any],
    ) -> None:
        if self._attachments is None:
            self._emit(events.error("Servicio de adjuntos no disponible", conversation_id=conversation_id))
            return
        if rtype == protocol.REQ_ATTACHMENT_STAGE:
            self._schedule_attachment_stage(request_id, conversation_id, request)
            return
        try:
            scope = self._scope_for(conversation_id)
            attachment_id = _validate_attachment_id(request.get("attachment_id"))
            if rtype == protocol.REQ_ATTACHMENT_REMOVE:
                self._attachments.remove(scope, attachment_id)
                result_event = events.attachment_removed(conversation_id, request_id, attachment_id)
            elif rtype == protocol.REQ_ATTACHMENT_THUMBNAIL:
                thumbnail = _bounded_thumbnail(
                    self._attachments.thumbnail(
                        scope,
                        attachment_id,
                        max_bytes=protocol.MAX_THUMBNAIL_BYTES,
                    )
                )
                result_event = events.attachment_thumbnail(
                    conversation_id,
                    request_id,
                    attachment_id,
                    thumbnail,
                )
            elif rtype == protocol.REQ_ATTACHMENT_OPEN:
                self._attachments.open(scope, attachment_id)
                result_event = events.attachment_opened(conversation_id, request_id, attachment_id)
            elif rtype == protocol.REQ_ATTACHMENT_REVEAL:
                self._attachments.reveal(scope, attachment_id)
                result_event = events.attachment_revealed(conversation_id, request_id, attachment_id)
            else:
                extraction = protocol_safe_attachment_payload(self._attachments.extraction(scope, attachment_id))
                result_event = events.attachment_extraction(
                    conversation_id,
                    request_id,
                    attachment_id,
                    extraction,
                )
        except Exception as exc:  # noqa: BLE001
            self._emit(
                events.error(
                    f"{rtype}: {type(exc).__name__}",
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            return
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        self._emit(result_event)

    def _schedule_attachment_stage(
        self,
        request_id: Any,
        conversation_id: str,
        request: Mapping[str, Any],
    ) -> None:
        # La correlacion renderer-owned nunca identifica trabajo durable. El
        # operation_id publicado y persistido lo genera exclusivamente Python.
        operation_id = _new_server_operation_id("attachment")
        with self._lock:
            session = self._sessions.get(conversation_id)
        if session is not None and session.is_awaiting_approval():
            self._emit(events.busy(request_id, conversation_id))
            return
        try:
            items = _validate_stage_items(request)
        except ValueError as exc:
            self._emit(
                events.error(
                    str(exc),
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            return
        operation = _AttachmentStageOperation(
            conversation_id=conversation_id,
            request_id=request_id,
            operation_id=operation_id,
            items=items,
            cancel_event=AttachmentStageCancellation(),
        )
        with self._lock:
            if operation_id in self._seen_attachment_operation_ids or operation_id in self._attachment_operations:
                self._emit(
                    events.error(
                        "operation_id duplicado",
                        conversation_id=conversation_id,
                        request_id=request_id,
                        operation_id=operation_id,
                    )
                )
                return
            self._attachment_operations[operation_id] = operation

        def start() -> None:
            self._emit(
                events.runtime_status(
                    conversation_id,
                    protocol.RUNTIME_RUNNING,
                    operation_id=operation_id,
                )
            )
            worker = threading.Thread(
                target=self._run_attachment_stage,
                args=(operation,),
                name=f"nexo-bridge-{conversation_id}-attachment-stage",
                daemon=True,
            )
            with self._lock:
                operation.worker = worker
            try:
                worker.start()
            except Exception as exc:  # noqa: BLE001 - fallo de Thread.start no deja fantasma
                with self._lock:
                    operation.worker = None
                    self._attachment_operations.pop(operation_id, None)
                self._pool.complete(conversation_id, operation_id)
                self._emit(
                    events.error(
                        f"attachment.stage: {type(exc).__name__}",
                        conversation_id=conversation_id,
                        request_id=request_id,
                        operation_id=operation_id,
                        code="attachment_stage_failed",
                    )
                )
                self._emit(
                    events.runtime_status(
                        conversation_id,
                        protocol.RUNTIME_FAILED,
                        operation_id=operation_id,
                    )
                )

        submission = self._pool.submit(PoolOperation(conversation_id, operation_id, start))
        if not submission.accepted:
            with self._lock:
                self._attachment_operations.pop(operation_id, None)
            self._emit(events.busy(request_id, conversation_id))
            return
        with self._lock:
            self._remember_attachment_operation_id(operation_id)
        self._emit(
            events.ack(
                request_id,
                conversation_id=conversation_id,
                operation_id=operation_id,
            )
        )
        if submission.state == protocol.RUNTIME_QUEUED:
            self._emit(
                events.runtime_status(
                    conversation_id,
                    protocol.RUNTIME_QUEUED,
                    operation_id=operation_id,
                )
            )
            self._emit(
                events.queued_position(
                    conversation_id,
                    operation_id,
                    submission.queued_position,
                )
            )
        else:
            start()

    def _run_attachment_stage(self, operation: _AttachmentStageOperation) -> None:
        status = protocol.RUNTIME_IDLE

        def progress(update: Mapping[str, object]) -> None:
            if operation.cancel_event.is_set():
                raise _AttachmentCancelled
            safe_progress = _safe_attachment_progress(update, len(operation.items))
            self._emit(
                events.attachment_progress(
                    operation.conversation_id,
                    operation.request_id,
                    operation.operation_id,
                    safe_progress,
                )
            )

        try:
            if operation.cancel_event.is_set():
                raise _AttachmentCancelled
            scope = self._scope_for(operation.conversation_id)
            results = tuple(
                self._attachments.stage(  # type: ignore[union-attr]
                    scope,
                    operation.items,
                    operation_id=operation.operation_id,
                    progress=progress,
                    cancel_event=operation.cancel_event,
                )
            )
            operation.cancel_event.begin_publication()
            if len(results) != len(operation.items):
                raise ValueError("attachment.stage devolvio una cantidad invalida")
            public_results: list[dict[str, Any]] = []
            for result, item in zip(results, operation.items, strict=True):
                public = events.safe_attachment_ref(
                    result,
                    conversation_id=operation.conversation_id,
                    source=str(item["source"]),
                )
                if public is None:
                    raise ValueError("attachment.stage devolvio AttachmentRef invalido")
                public_results.append(public)
            self._emit(
                events.attachment_staged(
                    operation.conversation_id,
                    operation.request_id,
                    operation.operation_id,
                    public_results,
                )
            )
        except Exception as exc:  # noqa: BLE001 - la copia no tumba el reader
            cancelled = operation.cancel_event.is_set() or isinstance(exc, _AttachmentCancelled)
            status = protocol.RUNTIME_INTERRUPTED if cancelled else protocol.RUNTIME_FAILED
            message = "attachment.stage cancelado" if cancelled else f"attachment.stage: {type(exc).__name__}"
            if isinstance(exc, AttachmentSourceRejected) and not cancelled:
                message = f"attachment.stage: {exc.public_reason}"
            self._emit(
                events.error(
                    message,
                    conversation_id=operation.conversation_id,
                    request_id=operation.request_id,
                    operation_id=operation.operation_id,
                    code="cancelled" if cancelled else "attachment_stage_failed",
                )
            )
        finally:
            self._pool.complete(operation.conversation_id, operation.operation_id)
            self._emit(
                events.runtime_status(
                    operation.conversation_id,
                    status,
                    operation_id=operation.operation_id,
                )
            )
            with self._lock:
                self._attachment_operations.pop(
                    operation.operation_id,
                    None,
                )

    def _handle_attachment_cancel(
        self,
        request_id: Any,
        conversation_id: str,
        request: Mapping[str, Any],
    ) -> None:
        try:
            operation_id = protocol.validate_operation_id(request.get("operation_id"))
        except ValueError as exc:
            self._emit(
                events.error(
                    str(exc),
                    conversation_id=conversation_id,
                    request_id=_safe_operation_correlation(request_id),
                )
            )
            return
        with self._lock:
            operation = self._attachment_operations.get(operation_id)
        if operation is None or operation.conversation_id != conversation_id:
            self._emit(
                events.error(
                    "Operacion de adjunto desconocida",
                    conversation_id=conversation_id,
                    request_id=request_id,
                    operation_id=operation_id,
                )
            )
            return
        if not operation.cancel_event.request_cancel():
            self._emit(
                events.error(
                    "Operacion de adjunto ya completada",
                    conversation_id=conversation_id,
                    request_id=request_id,
                    operation_id=operation_id,
                    code="already_completed",
                )
            )
            return
        queued = self._pool.cancel_queued(conversation_id, operation_id)
        self._emit(
            events.ack(
                request_id,
                conversation_id=conversation_id,
                operation_id=operation_id,
            )
        )
        if queued:
            with self._lock:
                self._attachment_operations.pop(operation_id, None)
            self._emit(
                events.error(
                    "attachment.stage cancelado",
                    conversation_id=conversation_id,
                    request_id=operation.request_id,
                    operation_id=operation_id,
                    code="cancelled",
                )
            )
            self._emit(
                events.runtime_status(
                    conversation_id,
                    protocol.RUNTIME_INTERRUPTED,
                    operation_id=operation_id,
                )
            )

    def _handle_model(
        self,
        request_id: Any,
        conversation_id: str,
        rtype: str,
        request: Mapping[str, Any],
    ) -> None:
        if self._model_settings is None:
            self._emit(events.error("Servicio de modelos no disponible", conversation_id=conversation_id))
            return
        sync_warning: Exception | None = None
        try:
            session = self._session_for(conversation_id)
            if not session.sync_bindings_if_idle(
                lambda engine: self._sync_engine_for_conversation(engine, conversation_id)
            ):
                self._emit(events.busy(request_id, conversation_id))
                return
            scope = self._scope_for(conversation_id)
            if rtype == protocol.REQ_MODEL_LIST:
                values = payloads_from_contracts(self._model_settings.list_models(scope))
                result_event = events.model_catalog(conversation_id, values)
            elif rtype == protocol.REQ_MODEL_SET:
                model_id = str(request.get("model_id", "") or "").strip()
                if not model_id:
                    raise ValueError("model_id es obligatorio")
                result_event = events.model_changed(
                    conversation_id,
                    payload_from_contract(self._model_settings.set_model(scope, model_id)),
                )
                try:
                    if not session.sync_bindings_if_idle(
                        lambda engine: self._sync_engine_for_conversation(engine, conversation_id)
                    ):
                        raise RuntimeError("La sesion inicio trabajo antes de aplicar el modelo")
                except Exception as exc:  # estado ya persistido; informar verdad autoritativa
                    sync_warning = exc
            else:
                effort = str(request.get("effort", "") or "").strip().lower()
                selected_effort = ReasoningEffort.from_value(effort)
                if selected_effort is None:
                    raise ValueError("effort invalido")
                applied_effort = self._model_settings.set_effort(scope, selected_effort)
                result_event = events.effort_changed(conversation_id, applied_effort.value)
                try:
                    if not session.sync_bindings_if_idle(
                        lambda engine: self._sync_engine_for_conversation(engine, conversation_id)
                    ):
                        raise RuntimeError("La sesion inicio trabajo antes de aplicar el esfuerzo")
                except Exception as exc:  # estado ya persistido; se aplicara pre-turno
                    sync_warning = exc
        except Exception as exc:  # noqa: BLE001
            self._emit(events.error(f"{rtype}: {type(exc).__name__}: {exc}", conversation_id=conversation_id))
            return
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        self._emit(result_event)
        if sync_warning is not None:
            self._emit(
                events.error(
                    f"Setting persistido; se aplicara en el siguiente turno: {type(sync_warning).__name__}",
                    conversation_id=conversation_id,
                    request_id=request_id,
                    code="binding_sync_pending",
                )
            )

    def _retire_session(self, conversation_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(conversation_id, None)
        if session is not None:
            session.close()

    def _should_defer_session_creation(self, conversation_id: str) -> bool:
        if not self._defer_engine_creation:
            return False
        with self._lock:
            return conversation_id not in self._sessions

    def _defer_conversation_action(
        self,
        conversation_id: str,
        action: Callable[[], object],
    ) -> None:
        with self._lock:
            if self._closed:
                return
            queue = self._deferred_actions.setdefault(conversation_id, deque())
            queue.append(action)
            if conversation_id in self._deferred_running:
                return
            self._deferred_running.add(conversation_id)

        def drain() -> None:
            clean_exit = False
            try:
                while True:
                    with self._lock:
                        pending = self._deferred_actions.get(conversation_id)
                        if self._closed or not pending:
                            self._deferred_actions.pop(conversation_id, None)
                            self._deferred_running.discard(conversation_id)
                            self._request_workers.discard(threading.current_thread())
                            clean_exit = True
                            return
                        current = pending.popleft()
                    current()
            finally:
                with self._lock:
                    self._request_workers.discard(threading.current_thread())
                    # Solo queda marcado aqui si una accion escapo con error.
                    if not clean_exit and conversation_id in self._deferred_running:
                        self._deferred_running.discard(conversation_id)
                        self._deferred_actions.pop(conversation_id, None)

        worker = threading.Thread(
            target=drain,
            name=f"nexo-bridge-create-{conversation_id}",
            daemon=True,
        )
        with self._lock:
            self._request_workers.add(worker)
        try:
            worker.start()
        except Exception as exc:  # noqa: BLE001 - reader sigue vivo
            with self._lock:
                self._request_workers.discard(worker)
                self._deferred_actions.pop(conversation_id, None)
                self._deferred_running.discard(conversation_id)
            self._emit(
                events.error(
                    f"No se pudo iniciar engine worker: {type(exc).__name__}",
                    conversation_id=conversation_id,
                    code="engine_worker_start_failed",
                )
            )

    def _handle_commands(self, request_id: Any, conversation_id: str) -> None:
        if self._commands is None:
            self._emit(events.error("Servicio de comandos no disponible", conversation_id=conversation_id))
            return
        try:
            values = payloads_from_contracts(self._commands.list_commands(self._scope_for(conversation_id)))
        except Exception as exc:  # noqa: BLE001
            self._emit(
                events.error(
                    f"commands.list: {type(exc).__name__}: {exc}",
                    conversation_id=conversation_id,
                )
            )
            return
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        self._emit(events.commands_catalog(conversation_id, values))

    def _handle_credentials(
        self,
        request_id: Any,
        conversation_id: str,
        rtype: str,
        request: Mapping[str, Any],
    ) -> None:
        """Route secret-bearing requests without turning them into chat text."""

        credentials = self._credentials
        if credentials is None:
            self._emit(events.error("Servicio de credenciales no disponible", conversation_id=conversation_id))
            return
        try:
            scope = self._scope_for(conversation_id)
            if rtype == protocol.REQ_CREDENTIALS_LIST:
                values = tuple(credentials.list_credentials(scope))
                self._emit(events.ack(request_id, conversation_id=conversation_id))
                self._emit(events.credentials_catalog(conversation_id, values))
                return
            name = protocol.validate_credential_name(request.get("credential_name"))
            if rtype == protocol.REQ_CREDENTIALS_SET:
                secret = protocol.validate_credential_secret(request.get("secret"))
                credentials.set_credential(scope, name, secret)
                action = "saved"
            elif rtype == protocol.REQ_CREDENTIALS_DELETE:
                credentials.delete_credential(scope, name)
                action = "deleted"
            else:
                raise ValueError("Tipo de request de credenciales invalido")
            values = tuple(credentials.list_credentials(scope))
        except ValueError as exc:
            # Validation errors are designed never to contain a raw key.
            self._emit(events.error(str(exc), conversation_id=conversation_id, request_id=request_id))
            return
        except Exception:  # noqa: BLE001 - no backend error can echo a credential
            self._emit(
                events.error(
                    "No se pudo actualizar la credencial de forma segura",
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            return
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        self._emit(events.credential_changed(conversation_id, name, action))
        self._emit(events.credentials_catalog(conversation_id, values))

    def _session_for(self, conversation_id: str) -> BridgeSession:
        with self._creation:
            while conversation_id in self._creating:
                if self._closed:
                    raise RuntimeError("Bridge cerrado")
                self._creation.wait()
            if self._closed:
                raise RuntimeError("Bridge cerrado")
            existing = self._sessions.get(conversation_id)
            if existing is not None:
                return existing
            self._creating.add(conversation_id)
        engine: Any | None = None
        try:
            if self._lifecycle is not None:
                self._scope_for(conversation_id)
            engine = self._engine_factory(conversation_id)
            with self._lock:
                if self._closed:
                    raise RuntimeError("Bridge cerrado")
            scope = getattr(engine, "conversation_scope", None)
            engine_conversation_id = str(getattr(scope, "conversation_id", "") or "")
            if engine_conversation_id and engine_conversation_id != conversation_id:
                raise ValueError("El engine factory devolvio otra conversacion")
            self._sync_engine_for_conversation(engine, conversation_id)
            leased_factory = self._engine_factory if isinstance(self._engine_factory, LeasedEngineFactory) else None
            session = BridgeSession(
                engine,
                self._emit,
                conversation_id=conversation_id,
                runtime_pool=self._pool,
                sync_engine_bindings=lambda current_engine: self._sync_engine_for_conversation(
                    current_engine,
                    conversation_id,
                ),
                on_text_chat_accepted=lambda text: self._ensure_title_from_first_message(
                    conversation_id,
                    text,
                ),
                on_engine_closed=(lambda: leased_factory.release(conversation_id)) if leased_factory else None,
                restore_pending_approval=True,
                runtime_approvals=self._runtime_approvals,
                mission_conductor_default=self._mission_conductor_default,
                intercom_binding_factory=lambda tid, cid=conversation_id: self._intercom.binding_for(cid, turn_id=tid),
                on_intercom_idle=lambda cid=conversation_id: self._intercom.dispatch_next_from_inbox(cid),
                on_intercom_approval=lambda origin, result: self._intercom.complete_intercom_approval(
                    conversation_id, origin, result
                ),
            )
            expected_approval_recovery = conversation_id in self._restored_awaiting_conversations
            self._restored_awaiting_conversations.discard(conversation_id)
            if expected_approval_recovery and not session.is_awaiting_approval():
                digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:24]
                self._emit(
                    events.runtime_status(
                        conversation_id,
                        protocol.RUNTIME_INTERRUPTED,
                        operation_id=f"recovery:approval:{digest}",
                        recovery=True,
                    )
                )
        except Exception:
            close = getattr(engine, "close", None)
            if callable(close):
                close()
            if engine is not None and isinstance(self._engine_factory, LeasedEngineFactory):
                self._engine_factory.release(conversation_id)
            raise
        finally:
            with self._creation:
                self._creating.discard(conversation_id)
                self._creation.notify_all()
        with self._creation:
            existing = self._sessions.get(conversation_id)
            closed = self._closed
            routable = self._lifecycle is None or conversation_id in self._known_conversations
            if existing is None and not closed and routable:
                self._sessions[conversation_id] = session
                return session
        session.close()
        if existing is not None:
            return existing
        raise RuntimeError("Bridge cerrado o conversacion no disponible")

    def _is_known(self, conversation_id: str) -> bool:
        with self._lock:
            if conversation_id in self._known_conversations:
                return True
            if conversation_id in self._archived_conversations:
                return False
        if not self._is_cataloged(conversation_id):
            return False
        with self._lock:
            return conversation_id in self._known_conversations

    def _is_cataloged(self, conversation_id: str) -> bool:
        with self._lock:
            if conversation_id in self._known_conversations or conversation_id in self._archived_conversations:
                return True
        if self._lifecycle is None:
            return False
        try:
            summaries = self._lifecycle.list_summaries(include_archived=True)
        except Exception:
            return False
        for summary in summaries:
            payload = payload_from_contract(summary)
            if payload.get("conversation_id") != conversation_id:
                continue
            archived = summary_is_archived(payload)
            with self._lock:
                (self._archived_conversations if archived else self._known_conversations).add(conversation_id)
            return True
        return False

    def _remember_attachment_operation_id(self, operation_id: str) -> None:
        self._seen_attachment_operation_ids[operation_id] = None
        self._seen_attachment_operation_ids.move_to_end(operation_id)
        while len(self._seen_attachment_operation_ids) > _MAX_SEEN_ATTACHMENT_OPERATIONS:
            self._seen_attachment_operation_ids.popitem(last=False)

    def _scope_for(self, conversation_id: str) -> ConversationScope:
        if self._lifecycle is not None:
            scope = self._lifecycle.scope_for(conversation_id)
        else:
            scope = getattr(self._session_for(conversation_id).engine, "conversation_scope", None)
        if not isinstance(scope, ConversationScope) or scope.conversation_id != conversation_id:
            raise ValueError("El servicio devolvio un ConversationScope invalido")
        return scope

    def _sync_engine_for_conversation(self, engine: Any, conversation_id: str) -> None:
        if self._lifecycle is not None:
            scope = self._scope_for(conversation_id)
            engine.conversation_scope = scope
            registry = getattr(engine, "tool_registry", None)
            resolver = getattr(registry, "filesystem_scope_resolver", None)
            if resolver is not None:
                resolver.conversation_scope = scope
            if self._model_settings is not None:
                self._model_settings.sync_engine(engine, scope)
        if self._workspace_authority is not None:
            self._workspace_authority.bind(engine)

    def _reconcile_active_conversation(self) -> tuple[object, str] | None:
        if self._lifecycle is None:
            return None
        summaries = tuple(self._lifecycle.list_summaries(include_archived=True))
        available: dict[str, object] = {}
        archived: set[str] = set()
        for summary in summaries:
            payload = payload_from_contract(summary)
            try:
                conversation_id = protocol.validate_conversation_id(payload.get("conversation_id"))
            except ValueError:
                continue
            if not summary_is_archived(payload):
                available[conversation_id] = summary
            else:
                archived.add(conversation_id)
        try:
            catalog_active = protocol.validate_conversation_id(self._lifecycle.get_active_conversation_id())
        except ValueError:
            catalog_active = ""
        change = "active"
        reconciled: object | None = None
        if catalog_active in available:
            selected = catalog_active
        elif available:
            selected = sorted(available)[0]
            reconciled = self._lifecycle.activate(selected)
        else:
            reconciled = self._lifecycle.create(title="", activate=True)
            payload = payload_from_contract(reconciled)
            selected = protocol.validate_conversation_id(payload.get("conversation_id"))
            change = "created"
        with self._lock:
            prior = self._active_conversation_id
            self._active_conversation_id = selected
            self._known_conversations = set(available) | {selected}
            self._archived_conversations = archived
        self._persist_state()
        if reconciled is not None:
            return reconciled, change
        if prior != selected:
            return available[selected], "active"
        return None

    def _emit_catalog(self) -> None:
        if self._lifecycle is None:
            return
        summaries = payloads_from_contracts(self._lifecycle.list_summaries(include_archived=True))
        known: set[str] = set()
        archived: set[str] = set()
        for summary in summaries:
            try:
                conversation_id = protocol.validate_conversation_id(summary.get("conversation_id"))
            except ValueError:
                continue
            (archived if summary_is_archived(summary) else known).add(conversation_id)
        with self._lock:
            self._known_conversations = known
            self._archived_conversations = archived
        self._emit(events.conversation_catalog(summaries, self.active_conversation_id))

    def _restore_catalog_authority(
        self,
        initial_conversation_id: str,
        restored: Mapping[str, object],
    ) -> tuple[str, set[str], set[str]]:
        if self._lifecycle is None:
            try:
                active = protocol.validate_conversation_id(restored.get("active_conversation_id"))
            except ValueError:
                active = initial_conversation_id
            return active, {initial_conversation_id, active}, set()
        summaries = payloads_from_contracts(self._lifecycle.list_summaries(include_archived=True))
        available: set[str] = set()
        archived: set[str] = set()
        for summary in summaries:
            try:
                conversation_id = protocol.validate_conversation_id(summary.get("conversation_id"))
            except ValueError:
                continue
            if not summary_is_archived(summary):
                available.add(conversation_id)
            else:
                archived.add(conversation_id)
        if not available:
            created = payload_from_contract(self._lifecycle.create(title="", activate=True))
            created_id = protocol.validate_conversation_id(created.get("conversation_id"))
            return created_id, {created_id}, archived
        try:
            active = protocol.validate_conversation_id(self._lifecycle.get_active_conversation_id())
        except ValueError:
            active = sorted(available)[0]
            self._lifecycle.activate(active)
        if active not in available:
            active = sorted(available)[0]
            self._lifecycle.activate(active)
        return active, available, archived

    def _merge_catalog_recovery(self, restored: Mapping[str, object]) -> dict[str, object]:
        merged = dict(restored)
        if self._lifecycle is None:
            return merged
        summaries = payloads_from_contracts(self._lifecycle.list_summaries(include_archived=True))
        if isinstance(self._engine_factory, LeasedEngineFactory):
            foreign = {
                str(item["conversation_id"])
                for item in summaries
                if self._engine_factory.is_foreign(str(item["conversation_id"]))
            }
            summaries = [item for item in summaries if item.get("conversation_id") not in foreign]
            for key in ("active", "queued", "recovery"):
                values = merged.get(key, ())
                if isinstance(values, (list, tuple)):
                    merged[key] = [
                        item
                        for item in values
                        if not (isinstance(item, Mapping) and item.get("conversation_id") in foreign)
                    ]
        awaiting: set[str] = set()
        for summary in summaries:
            try:
                conversation_id = protocol.validate_conversation_id(summary.get("conversation_id"))
            except ValueError:
                continue
            status = str(summary.get("runtime_status", protocol.RUNTIME_IDLE) or protocol.RUNTIME_IDLE)
            if status == protocol.RUNTIME_AWAITING_APPROVAL:
                awaiting.add(conversation_id)
                self._restored_awaiting_conversations.add(conversation_id)

        # El catalogo durable gana ante un BridgeState stale del crash-window:
        # awaiting no puede degradarse a interrupted por un active/queued viejo.
        for key in ("active", "queued", "recovery"):
            values = merged.get(key, ())
            if isinstance(values, (list, tuple)):
                merged[key] = [
                    item
                    for item in values
                    if not (isinstance(item, Mapping) and item.get("conversation_id") in awaiting)
                ]
        existing: set[str] = set()
        for key in ("active", "queued", "recovery"):
            values = merged.get(key, ())
            if not isinstance(values, (list, tuple)):
                continue
            for item in values:
                if isinstance(item, Mapping):
                    conversation_id = item.get("conversation_id")
                    if isinstance(conversation_id, str):
                        existing.add(conversation_id)
        recovery_value = merged.get("recovery", ())
        recovery = list(recovery_value) if isinstance(recovery_value, (list, tuple)) else []
        for summary in summaries:
            try:
                conversation_id = protocol.validate_conversation_id(summary.get("conversation_id"))
            except ValueError:
                continue
            status = str(summary.get("runtime_status", protocol.RUNTIME_IDLE) or protocol.RUNTIME_IDLE)
            if status == protocol.RUNTIME_AWAITING_APPROVAL:
                continue
            if conversation_id in existing or status not in {protocol.RUNTIME_RUNNING, protocol.RUNTIME_QUEUED}:
                continue
            digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:24]
            recovery.append(
                {
                    "conversation_id": conversation_id,
                    "operation_id": protocol.validate_operation_id(f"recovery:catalog:{digest}"),
                    "status": protocol.RUNTIME_INTERRUPTED,
                    "prior_status": status,
                }
            )
            existing.add(conversation_id)
        merged["recovery"] = recovery
        return merged

    def _ensure_title_from_first_message(self, conversation_id: str, text: str) -> None:
        lifecycle = self._lifecycle
        if lifecycle is None or not text.strip():
            return
        with self._lock:
            if self._closed or conversation_id in self._title_attempted:
                return
            self._title_attempted.add(conversation_id)

        def update_title() -> None:
            try:
                summary = lifecycle.ensure_title_from_first_message(conversation_id, text)
                self._emit(
                    events.conversation_changed(
                        conversation_id,
                        payload_from_contract(summary),
                        change="title",
                    )
                )
                self._emit_catalog()
            except Exception:  # noqa: BLE001 - titular nunca invalida el turno aceptado
                pass
            finally:
                with self._lock:
                    self._title_workers.discard(threading.current_thread())

        worker = threading.Thread(
            target=update_title,
            name=f"nexo-bridge-{conversation_id}-title",
            daemon=True,
        )
        with self._lock:
            self._title_workers.add(worker)
        try:
            worker.start()
        except Exception:  # noqa: BLE001 - titular no invalida el chat
            with self._lock:
                self._title_workers.discard(worker)

    def _sync_pool_snapshot(self, snapshot: PoolSnapshot) -> None:
        desired: dict[str, tuple[str, int | None]] = {}
        with self._lock:
            known = set(self._known_conversations)
            cataloged = known | set(self._archived_conversations)
        for item in snapshot.active:
            conversation_id = str(item["conversation_id"])
            if self._lifecycle is None or conversation_id in known:
                desired[conversation_id] = (protocol.RUNTIME_RUNNING, None)
        for item in snapshot.queued:
            conversation_id = str(item["conversation_id"])
            if self._lifecycle is None or conversation_id in known:
                desired[conversation_id] = (
                    protocol.RUNTIME_QUEUED,
                    int(item["position"]),
                )
        for item in snapshot.recovery:
            conversation_id = str(item["conversation_id"])
            if self._lifecycle is None or conversation_id in cataloged:
                desired[conversation_id] = (protocol.RUNTIME_INTERRUPTED, None)
        with self._lock:
            previous = dict(self._catalog_runtime)
        for conversation_id, (status, _) in previous.items():
            if conversation_id not in desired and status in {
                protocol.RUNTIME_RUNNING,
                protocol.RUNTIME_QUEUED,
            }:
                desired[conversation_id] = (protocol.RUNTIME_IDLE, None)
        for conversation_id, (status, position) in desired.items():
            self._sync_catalog_status(conversation_id, status, position)

    def _sync_catalog_status(
        self,
        conversation_id: str,
        status: str,
        queued_position: int | None,
    ) -> None:
        conversation_id = protocol.validate_conversation_id(conversation_id)
        if status not in protocol.RUNTIME_STATUSES:
            raise ValueError(f"Estado runtime invalido: {status}")
        position = queued_position if status == protocol.RUNTIME_QUEUED else None
        normalized = (status, position)
        with self._catalog_status_lock:
            with self._lock:
                if self._catalog_runtime.get(conversation_id) == normalized:
                    return
            summary: object | None = None
            if self._lifecycle is not None and self._sync_lifecycle_runtime:
                try:
                    guard = (
                        self._engine_factory.guard(conversation_id)
                        if isinstance(self._engine_factory, LeasedEngineFactory)
                        else nullcontext()
                    )
                    with guard:
                        summary = self._lifecycle.set_runtime_status(
                            conversation_id,
                            runtime_status=status,
                            queued_position=position,
                        )
                except ConversationLeaseBusy:
                    return  # No proyectar nuestro checkpoint sobre el runtime de otro host vivo.
                except Exception as exc:  # noqa: BLE001 - el pool sigue siendo autoridad en memoria
                    failure_key = (conversation_id, status, position)
                    with self._lock:
                        should_report = self._ready_for_events and failure_key not in self._catalog_status_failures
                        if should_report:
                            self._catalog_status_failures.add(failure_key)
                    if should_report:
                        self._emit(
                            events.error(
                                f"No se pudo persistir runtime: {type(exc).__name__}",
                                conversation_id=conversation_id,
                                code="runtime_persistence_failed",
                            )
                        )
                    return
            with self._lock:
                self._catalog_runtime[conversation_id] = normalized
                self._catalog_status_failures = {
                    item for item in self._catalog_status_failures if item[0] != conversation_id
                }
            if summary is not None and self._ready_for_events:
                self._emit(
                    events.conversation_changed(
                        conversation_id,
                        payload_from_contract(summary),
                        change="runtime",
                    )
                )

    def _wait_attachment_workers(self, deadline: float | None) -> None:
        while True:
            with self._lock:
                workers = tuple(
                    operation.worker
                    for operation in self._attachment_operations.values()
                    if operation.worker is not None
                )
            if not workers:
                return
            for worker in workers:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if worker.ident is not None:
                    worker.join(remaining)
            if deadline is not None and time.monotonic() >= deadline:
                return

    def _wait_title_workers(self, deadline: float | None) -> None:
        while True:
            with self._lock:
                workers = tuple(self._title_workers)
            if not workers:
                return
            for worker in workers:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if worker.ident is not None:
                    worker.join(remaining)
            if deadline is not None and time.monotonic() >= deadline:
                return

    def _wait_request_workers(self, deadline: float | None) -> None:
        while True:
            with self._lock:
                workers = tuple(self._request_workers)
            if not workers:
                return
            for worker in workers:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if worker.ident is not None:
                    worker.join(remaining)
            if deadline is not None and time.monotonic() >= deadline:
                return

    def _load_state(self) -> dict[str, object]:
        """Carga recovery sin convertir corrupcion en un estado nuevo."""

        state = self._state_port.load()
        if not isinstance(state, Mapping):
            raise ValueError("BridgeStatePort devolvio estado invalido")
        return dict(state)

    def _on_pool_change(self, snapshot: PoolSnapshot) -> None:
        with self._pool_change_lock:
            if snapshot.revision <= self._last_pool_revision:
                return
            self._last_pool_revision = snapshot.revision
            with self._lock:
                if self._closed:
                    return
            self._sync_pool_snapshot(snapshot)
            self._persist_state()
            current = {
                (str(item["conversation_id"]), str(item["operation_id"])): int(item["position"])
                for item in snapshot.queued
            }
            with self._lock:
                self._last_queue_positions = current
            for (conversation_id, operation_id), position in current.items():
                self._emit(events.queued_position(conversation_id, operation_id, position))

    def _persist_state(self) -> None:
        with self._persist_lock:
            snapshot = self._pool.snapshot().to_dict()
            with self._lock:
                snapshot["active_conversation_id"] = self._active_conversation_id
            try:
                self._state_port.save(snapshot)
            except Exception:
                with self._lock:
                    should_report = self._ready_for_events and not self._closed and not self._state_error_reported
                    if should_report:
                        self._state_error_reported = True
                if should_report:
                    self._emit(events.error("No se pudo persistir el estado del bridge"))


def _workspace_for_engine(engine: Any) -> Path:
    scope = getattr(engine, "conversation_scope", None)
    primary = getattr(scope, "primary_working_directory", None)
    if primary is not None:
        return Path(primary).expanduser().resolve()
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    root = getattr(profile, "root_path", None)
    if root is None:
        raise ValueError("El engine no expone workspace canonico")
    return Path(root).expanduser().resolve()


def _safe_operation_correlation(value: object) -> str | None:
    try:
        return protocol.validate_operation_id(value)
    except ValueError:
        return None


def _new_server_operation_id(kind: str) -> str:
    return protocol.validate_operation_id(f"{kind}:{uuid.uuid4().hex}")


def _bind_workspace_manager(engine: Any, manager: WorkspaceLockManager) -> None:
    runtime = getattr(engine, "agent_runtime", None)
    if runtime is not None:
        runtime.workspace_locks = manager
        conflict_resolution = getattr(runtime, "conflict_resolution", None)
        if conflict_resolution is not None:
            conflict_resolution.workspace_locks = manager
        scheduler_conflicts = getattr(getattr(runtime, "scheduler", None), "conflict_resolution", None)
        if scheduler_conflicts is not None:
            scheduler_conflicts.workspace_locks = manager
        action_executor = getattr(getattr(runtime, "executor", None), "action_executor", None)
        if action_executor is not None:
            action_executor.workspace_locks = manager
            action_patcher = getattr(action_executor, "patcher", None)
            if action_patcher is not None:
                action_patcher.workspace_locks = manager
    patcher = getattr(engine, "patcher", None)
    if patcher is not None:
        patcher.workspace_locks = manager
    tool_registry = getattr(engine, "tool_registry", None)
    tool_patcher = getattr(tool_registry, "patcher", None)
    if tool_patcher is not None:
        tool_patcher.workspace_locks = manager
    # A02: las mutaciones de FileMutationService (MCP/composer/runtime) deben ver
    # los mismos locks que el runtime; si no, comprueban un fichero de locks vacio.
    if tool_registry is not None and hasattr(tool_registry, "workspace_locks"):
        tool_registry.workspace_locks = manager
    file_mutation = getattr(tool_registry, "file_mutation_service", None)
    if file_mutation is not None and hasattr(file_mutation, "workspace_locks"):
        file_mutation.workspace_locks = manager


def _validate_attachment_id(value: object) -> str:
    try:
        return protocol.validate_attachment_ids([value])[0]
    except (ValueError, IndexError) as exc:
        raise ValueError("attachment_id invalido") from exc


def _validate_stage_items(request: Mapping[str, Any]) -> tuple[dict[str, object], ...]:
    forbidden = sorted(key for key in ("path", "paths", "attachments") if key in request)
    if forbidden:
        raise ValueError(f"Campos legacy no permitidos en attachment.stage: {', '.join(forbidden)}")
    raw_items = request.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("attachment.stage requiere items[]")
    if len(raw_items) > protocol.MAX_ATTACHMENT_STAGE_ITEMS:
        raise ValueError(f"attachment.stage excede el limite de {protocol.MAX_ATTACHMENT_STAGE_ITEMS} items")
    unique: dict[str, dict[str, object]] = {}
    for raw_item in raw_items:
        if not isinstance(raw_item, Mapping) or set(raw_item) != {"source_path", "source"}:
            raise ValueError("cada item de attachment.stage requiere source_path y source")
        source_path = raw_item.get("source_path")
        source = raw_item.get("source")
        if not isinstance(source_path, str) or not source_path.strip():
            raise ValueError("source_path invalido")
        source_path = source_path.strip()
        if "\x00" in source_path or source_path.casefold().startswith("file://"):
            raise ValueError("source_path invalido")
        if not Path(source_path).is_absolute():
            raise ValueError("source_path debe ser absoluto")
        if source not in {"picker", "drop", "clipboard"}:
            raise ValueError("source debe ser picker, drop o clipboard")
        dedup_key = os.path.normcase(os.path.normpath(source_path))
        unique.setdefault(dedup_key, {"source_path": source_path, "source": source})
    return tuple(unique.values())


def _safe_attachment_progress(
    update: Mapping[str, object],
    item_count: int,
) -> dict[str, object]:
    raw_index = update.get("item_index")
    if isinstance(raw_index, bool) or not isinstance(raw_index, int) or not 0 <= raw_index < item_count:
        raise ValueError("attachment.progress item_index invalido")
    result: dict[str, object] = {"item_index": raw_index, "item_count": item_count}
    raw_name = str(update.get("name", "") or "")
    if raw_name:
        basename = re.split(r"[\\/]", raw_name)[-1]
        result["name"] = redact_sensitive_text(basename, 255)
    for key in ("completed_bytes", "total_bytes"):
        raw = update.get(key)
        if raw is not None:
            if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
                raise ValueError(f"attachment.progress {key} invalido")
            result[key] = raw
    status = str(update.get("status", "") or "")
    if status:
        if status not in {"copying", "extracting", "completed", "rolling_back"}:
            raise ValueError("attachment.progress status invalido")
        result["status"] = status
    return result


def _bounded_thumbnail(value: Mapping[str, object]) -> dict[str, object]:
    allowed = {"mime_type", "data_base64", "width", "height"}
    payload = {str(key): item for key, item in value.items()}
    if set(payload) - allowed:
        raise ValueError("thumbnail contiene campos no permitidos")
    mime_type = payload.get("mime_type")
    encoded = payload.get("data_base64")
    if not isinstance(mime_type, str) or not mime_type.startswith("image/"):
        raise ValueError("thumbnail mime_type invalido")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("thumbnail data_base64 invalido")
    try:
        decoded = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise ValueError("thumbnail data_base64 invalido") from exc
    if len(decoded) > protocol.MAX_THUMBNAIL_BYTES:
        raise ValueError("thumbnail excede el limite")
    result: dict[str, object] = {"mime_type": mime_type, "data_base64": encoded}
    for dimension in ("width", "height"):
        raw = payload.get(dimension)
        if raw is not None:
            if isinstance(raw, bool) or not isinstance(raw, int) or not 0 < raw <= 16384:
                raise ValueError(f"thumbnail {dimension} invalido")
            result[dimension] = raw
    return result
