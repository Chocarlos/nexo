"""Sesion versionada del bridge con turnos cancelables en workers ``threading``.

El hilo lector nunca ejecuta un turno operativo ni una herramienta bloqueante.
Cada operacion usa un unico worker serializado, un ``threading.Event`` de
cancelacion y los adaptadores de cancelacion de comandos/busquedas del engine.

Invariantes (verificados contra la TUI Textual y ``nexo/core_turns.py``):

- TODO pasa por ``engine.process`` (chat y ``/approve`` | ``/deny`` | ``/cancel``);
  el bridge nunca llama a la capa de aprobacion/seguridad directamente.
- Los tokens de ``confirm_strict`` los TECLEA el humano; el bridge los pasa
  verbatim y nunca los auto-rellena.
- El mensaje AUTORITATIVO es el valor de retorno de ``engine.process``, no la
  concatenacion de chunks: los loops ``revise``/``adversarial`` regeneran el
  borrador (por eso emitimos ``draft.reset`` y el renderer reemplaza el borrador
  por el ``message`` final).
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.approval_grants import action_payload_digest, scrub_reserved_approval_fields
from nexo.approval_tokens import matches_strict_token
from nexo.approvals_inbox import ToolApprovalSnapshot
from nexo.bridge.approval_identity import approval_fingerprint as _approval_fingerprint
from nexo.bridge.mission_conductor import MissionConductor
from nexo.bridge.mission_lifecycle import BridgeMissionLifecycleMixin
from nexo.bridge.mission_projection import MissionTracker
from nexo.bridge.payload_safety import (  # noqa: F401 - re-export estable para tests y runtime_approvals
    _approval_payload_from_egress,
    _detect_pending_approval,
    _redact_snapshot,
    _safe_egress_destination,
    _safe_egress_preview,
)
from nexo.bridge.recovery import bind_checkpoint
from nexo.bridge.restore_points import load_restore_points
from nexo.bridge.runtime_pool import ConversationRuntimePool, PoolOperation
from nexo.bridge.service_ports import RuntimeApprovalPort
from nexo.bridge.session_views import emit_history, process_turn, scope_event
from nexo.bridge.tool_approval import confirmation_token, result_payload, scope_change_path, strict_confirmation
from nexo.bridge.turn_details import TurnObserver, refresh_turn_details, snapshot_belongs, turn_details_event
from nexo.bridge.turn_outcome import turn_outcome as _turn_outcome
from nexo.bridge.turn_routing import publish_turn_routing

# DRAFT_RESET_STAGES: fuente unica del bridge en turn_stages.py (contrato
# compartido con el CLI, que las etiqueta como "Borrador"); ver docstring ahi.
from nexo.bridge.turn_stages import DRAFT_RESET_STAGES
from nexo.cancellation import OperationCancelled, cancellation_scope, current_cancel_event
from nexo.conversation_bus import (
    IntercomRuntimeBinding,
    IntercomTurnResult,
    bind_intercom_runtime,
    intercom_turn_scope,
)
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.event_bus import AgentEvent
from nexo.mission_mode import MissionMode
from nexo.model_routing_trace import capture_routing
from nexo.permission_policy import PermissionModeChange, PermissionModePolicy
from nexo.tools import ToolResult
from nexo.transcript import TranscriptStore, transcript_turn_scope

Emit = Callable[[dict[str, Any]], None]
LOGGER = logging.getLogger(__name__)
_OPERATION_TERMINAL = "terminal"
_SIDE_EFFECT_COMMITTED = "side_effect_committed"


class BridgeSession(BridgeMissionLifecycleMixin):
    """Estado concurrente de una sesion sobre un ``ChatbotEngine``."""

    def __init__(
        self,
        engine: Any,
        emit: Emit,
        *,
        conversation_id: str = "desktop-default",
        runtime_pool: ConversationRuntimePool | None = None,
        sync_engine_bindings: Callable[[Any], None] | None = None,
        on_text_chat_accepted: Callable[[str], None] | None = None,
        on_engine_closed: Callable[[], None] | None = None,
        allow_legacy_attachment_process: bool = False,
        restore_pending_approval: bool = False,
        runtime_approvals: RuntimeApprovalPort | None = None,
        mission_conductor_default: bool = False,
        intercom_binding_factory: Callable[[str], IntercomRuntimeBinding | None] | None = None,
        on_intercom_idle: Callable[[], None] | None = None,
        on_intercom_approval: Callable[[str, IntercomTurnResult], None] | None = None,
    ) -> None:
        self._engine = engine
        self._conversation_id = protocol.validate_conversation_id(conversation_id)
        self._raw_emit = emit
        self._turn_seq = 0
        self._lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self._cancel_event: threading.Event | None = None
        self._active_operation_id = ""
        self._operation_state = protocol.RUNTIME_IDLE
        self._binding_update = False
        self._bindings_idle = threading.Event()
        self._bindings_idle.set()
        self._pending_permission: tuple[PermissionMode, bool] | None = None
        self._pending_approval_turn_id = ""
        self._interrupted_offer_id = ""
        self._pending_approval_job_id = ""
        self._pending_approval_fingerprint = ""
        self._tool_approvals: dict[str, tuple[str, str, bool, str, float, str, float]] = {}
        self._requested_missions: dict[str, Any] = {}
        self._mission_close_waiter_started = False
        self._turn_patches: dict[str, Any] = load_restore_points(engine, self._conversation_id)
        self._turn_seq = max(
            (
                int(entry["turn_id"][1:])
                for entry in self._turn_patches.values()
                if re.fullmatch(r"t[0-9]{1,12}", entry["turn_id"])
            ),
            default=0,
        )
        self._mission_tracker: MissionTracker | None = None
        self._runtime_pool = runtime_pool or ConversationRuntimePool(1)
        self._owns_pool = runtime_pool is None
        self._sync_engine_bindings_callback = sync_engine_bindings
        self._on_text_chat_accepted = on_text_chat_accepted
        self._on_engine_closed = on_engine_closed
        self._allow_legacy_attachment_process = allow_legacy_attachment_process
        self._runtime_approvals = runtime_approvals
        self._intercom_binding_factory = intercom_binding_factory
        self._on_intercom_idle = on_intercom_idle
        self._on_intercom_approval = on_intercom_approval
        self._turn_waiters: dict[str, Callable[[IntercomTurnResult], None]] = {}
        self._event_bus = None
        self._closed = False
        self._process_stream: Any = None
        self._process_stream_requested: str | None = None
        self._process_stream_sequence = 0
        self._process_stream_lock = threading.RLock()
        self._engine_close_in_progress = False
        self._engine_closed = False
        self._mission_conductor: MissionConductor | None = None
        self._mission_conductor_default = mission_conductor_default
        self._mission_project_id = ""
        self._mission_runtime: Any | None = None
        self._mission_released = False
        self._sync_engine_bindings()
        if restore_pending_approval:
            self._restore_pending_approval()

    # ------------------------------------------------------------------ #
    # Despacho (corre en el hilo lector del servidor).
    # ------------------------------------------------------------------ #
    def handle(self, request: dict[str, Any]) -> bool:
        """Procesa un request. Devuelve False solo para ``shutdown`` (parar)."""

        rtype = str(request.get("type", "") or "")
        request_id = request.get("id")

        if rtype == protocol.REQ_HELLO:
            self._emit_global(events.ready(self._capabilities()))
            self._emit_interrupted_checkpoint()
            return True
        if rtype == protocol.REQ_SHUTDOWN:
            self._emit_global(events.ack(request_id))
            self.close()
            return False
        try:
            requested_conversation_id = protocol.request_conversation_id(request)
        except ValueError as exc:
            # Compatibilidad de componente para tests/callers directos 0.4. La
            # frontera publica (BridgeMultiplexer) siempre exige el campo 0.5.
            if "conversation_id" not in request and self._owns_pool:
                requested_conversation_id = self._conversation_id
            else:
                self._emit(events.error(str(exc), conversation_id=self._conversation_id))
                return True
        if requested_conversation_id != self._conversation_id:
            self._emit(
                events.error("conversation_id no pertenece a esta sesion", conversation_id=self._conversation_id)
            )
            return True
        with self._lock:
            if self._closed:
                return False
        if rtype == protocol.REQ_CHAT:
            try:
                text, attachment_ids = protocol.validate_chat_request(request)
                mission_mode = (
                    MissionMode.from_value(request["mission_mode"]).value if "mission_mode" in request else None
                )
            except (TypeError, ValueError) as exc:
                self._emit(events.error(str(exc), conversation_id=self._conversation_id))
                return True
            self._start_turn(request_id, text, attachment_ids=attachment_ids, mission_mode=mission_mode)
            return True
        if rtype == protocol.REQ_APPROVE:
            if not self._approval_matches(request):
                return True
            if not self._start_job_approval_if_needed(request_id, request, decision="approve"):
                self._start_turn(request_id, self._approve_command(request), approval_response=True)
            return True
        if rtype == protocol.REQ_REJECT:
            if not self._approval_matches(request):
                return True
            if not self._start_job_approval_if_needed(request_id, request, decision="reject"):
                self._start_turn(request_id, self._reject_command(request), approval_response=True)
            return True
        if rtype == protocol.REQ_CANCEL:
            requested_operation_id = str(request.get("turn_id", "") or "")
            if requested_operation_id:
                try:
                    requested_operation_id = protocol.validate_operation_id(requested_operation_id)
                except ValueError as exc:
                    self._emit(events.error(str(exc), conversation_id=self._conversation_id, request_id=request_id))
                    return True
            self._cancel_active(requested_operation_id, request_id=request_id)
            return True
        if rtype == protocol.REQ_STATUS:
            self._emit_status()
            return True
        if rtype == protocol.REQ_CONVERSATION_GET:
            self._emit(events.ack(request_id, conversation_id=self._conversation_id))
            self._emit(scope_event(self._engine, self._conversation_id))
            self._emit_history()
            return True
        if rtype == protocol.REQ_PERMISSION_SET:
            self._handle_permission_change(request_id, request)
            return True
        if rtype == protocol.REQ_WORKING_DIRECTORY_ADD:
            self._start_tool(request_id, "add_working_directory", request)
            return True
        if rtype == protocol.REQ_PROJECT_OPEN:
            self._start_tool(request_id, "open_as_project", request)
            return True
        if rtype == protocol.REQ_TOOL_RUN:
            self._start_tool(request_id, str(request.get("name", "") or ""), request)
            return True
        if rtype == protocol.REQ_SEARCH_CANCEL:
            self._cancel_search(request_id, str(request.get("search_id", "") or ""))
            return True

        self._emit(events.error(f"Tipo de request desconocido: {rtype}", conversation_id=self._conversation_id))
        return True

    def wait(self, timeout: float | None = None) -> None:
        with self._lock:
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            if worker.ident is not None:
                worker.join(timeout)

    @property
    def conversation_id(self) -> str:
        return self._conversation_id

    @property
    def engine(self) -> Any:
        return self._engine

    def pending_tool_approvals(self) -> tuple[ToolApprovalSnapshot, ...]:
        """Copia inmutable bajo el lock; excluye expirados sin purgarlos."""
        with self._lock:
            if self._closed:
                return ()
            now = time.monotonic()
            return tuple(
                ToolApprovalSnapshot(key, value[0], value[2], value[6])
                for key, value in self._tool_approvals.items()
                if value[4] > now
            )

    def observed_patches(self) -> tuple[tuple[str, str, dict[str, Any]], ...]:
        """Parches que esta conversacion observo (los unicos restaurables via tool.run)."""
        with self._lock:
            return tuple(
                (patch_id, str(entry.get("turn_id", "")), dict(entry.get("details", {})))
                for patch_id, entry in self._turn_patches.items()
                if isinstance(entry, dict)
            )

    def live_mission(self) -> dict[str, Any] | None:
        """Ultima proyeccion de la mision del turno en curso, si la hay."""
        with self._lock:
            tracker = self._mission_tracker
        return tracker.snapshot() if tracker is not None else None

    def is_busy(self) -> bool:
        with self._lock:
            return (
                bool(self._active_operation_id)
                or self._binding_update
                or bool(self._pending_approval_turn_id)
                or bool(self._tool_approvals)
            )

    def is_awaiting_approval(self) -> bool:
        with self._lock:
            return bool(self._pending_approval_turn_id) or bool(self._tool_approvals)

    def is_stopped(self) -> bool:
        """True solo tras el ACK de todos los ejecutores, incluidos los de misiones."""

        with self._lock:
            worker = self._worker
            if worker is not None and (worker.ident is None or worker.is_alive()):
                return False
            busy = self.is_busy()
        return not busy and self._mission_workers_stopped()

    def halt(self, timeout: float = 8.0) -> bool:
        """Detiene el trabajo de la sesion sin cerrarla y dice si ya no queda nada vivo.

        Es la via de «Detener» (cancela lo que este en cola o en curso, salvo un efecto ya confirmado) mas
        descartar lo que esperaba una aprobacion, que sin worker nadie reanudaria. La sesion sigue abierta: si
        algo no para a tiempo, la conversacion se puede seguir usando.
        """

        deadline = time.monotonic() + max(0.0, timeout)
        self._cancel_active("", emit_ack=False)
        self._cancel_engine_services()
        self._release_mission_conductor(max(0.0, deadline - time.monotonic()))
        with self._lock:
            approval_id = self._pending_approval_turn_id
            abandoned = bool(approval_id or self._tool_approvals)
            self._pending_approval_turn_id = ""
            self._pending_approval_job_id = ""
            self._pending_approval_fingerprint = ""
            self._tool_approvals.clear()
        if abandoned:
            self._emit(
                events.runtime_status(
                    self._conversation_id,
                    protocol.RUNTIME_INTERRUPTED,
                    operation_id=approval_id or "tool:approval",
                )
            )
        self.wait(max(0.0, deadline - time.monotonic()))
        self._bindings_idle.wait(max(0.0, deadline - time.monotonic()))
        return self.is_stopped()

    @property
    def mission_conductor_active(self) -> bool:
        return self._mission_conductor is not None and self._mission_conductor.active

    def sync_bindings_if_idle(self, callback: Callable[[Any], None]) -> bool:
        """Aplica bindings sin poder solaparse con el inicio de un turno."""

        with self._lock:
            if (
                self._closed
                or self._active_operation_id
                or self._binding_update
                or self._pending_approval_turn_id
                or self._tool_approvals
            ):
                return False
            self._binding_update = True
            self._bindings_idle.clear()
        try:
            callback(self._engine)
            return True
        finally:
            with self._lock:
                self._binding_update = False
                closed = self._closed
                self._bindings_idle.set()
            if closed:
                self._close_engine_once()

    def present_job_approval(self, job_id: str) -> bool:
        with self._lock:
            if self._closed or self._active_operation_id or self._binding_update or self._tool_approvals:
                raise ValueError("Conversacion ocupada")
            if self._pending_approval_turn_id and not self._pending_approval_job_id:
                raise ValueError("Resuelve primero la aprobacion de la conversacion")
            return self._restore_pending_approval(job_id=job_id)

    def _restore_pending_approval(self, *, job_id: str = "", recovery: bool = True) -> bool:
        try:
            pending = (
                _detect_pending_approval(self._engine, job_id=job_id)
                if job_id
                else _detect_pending_approval(self._engine)
            )
        except Exception:  # noqa: BLE001 - restore falla cerrado
            return False
        if pending is None:
            return False
        fingerprint = _approval_fingerprint(pending)
        origin = "recovery" if recovery else "job"
        turn_id = f"{origin}:{hashlib.sha256(fingerprint.encode('utf-8')).hexdigest()[:20]}"
        with self._lock:
            self._pending_approval_turn_id = turn_id
            self._pending_approval_job_id = str(pending.get("job_id", "") or "")
            self._pending_approval_fingerprint = fingerprint
            self._emit(events.approval(self._conversation_id, turn_id, **pending))
            self._emit(
                events.runtime_status(
                    self._conversation_id,
                    protocol.RUNTIME_AWAITING_APPROVAL,
                    operation_id=turn_id,
                    turn_id=turn_id,
                    recovery=recovery,
                )
            )
        return True

    def close(self, timeout: float = 10.0) -> None:
        """Cierra idempotentemente, cancela trabajo y sella emisiones tardias."""

        with self._lock:
            already_closed = self._closed
            self._closed = True
            operation_id = self._active_operation_id
            operation_state = self._operation_state
            cancel_event = (
                self._cancel_event if operation_state not in {_SIDE_EFFECT_COMMITTED, _OPERATION_TERMINAL} else None
            )
            if not already_closed and cancel_event is not None:
                cancel_event.set()
            if not already_closed and operation_state not in {_OPERATION_TERMINAL, _SIDE_EFFECT_COMMITTED}:
                self._runtime_pool.cancel_waiting_delegation(self._conversation_id)
            worker = self._worker
            binding_update = self._binding_update
        if already_closed:
            if worker is not None and worker.ident is not None and worker.is_alive():
                self._defer_engine_close(worker)
            elif binding_update:
                self._defer_engine_close_until_bindings()
            else:
                self._close_engine_once()
            return
        try:
            with self._process_stream_lock:
                if self._process_stream is not None:
                    self._process_stream.close()
            self._detach_event_handlers()
        except Exception:  # noqa: BLE001 - cleanup best-effort
            pass
        self._release_mission_conductor(min(1.0, max(0.0, timeout)))
        if operation_state == protocol.RUNTIME_QUEUED and operation_id:
            self._runtime_pool.cancel_queued(self._conversation_id, operation_id)
        if cancel_event is not None:
            self._cancel_engine_services()
        self._turn_waiters_resolve_all_cancelled()
        try:
            self.wait(timeout)
        finally:
            if self._owns_pool:
                self._runtime_pool.close()
            with self._lock:
                worker = self._worker
                binding_update = self._binding_update
            if worker is not None and worker.ident is not None and worker.is_alive():
                self._defer_engine_close(worker)
            elif binding_update:
                self._defer_engine_close_until_bindings()
            else:
                self._close_engine_once()

    def _defer_engine_close(self, worker: threading.Thread) -> None:
        def close_after_worker() -> None:
            worker.join()
            self._close_engine_once()

        reaper = threading.Thread(
            target=close_after_worker,
            name=f"nexo-bridge-close-{worker.name}",
            daemon=True,
        )
        try:
            reaper.start()
        except Exception:  # noqa: BLE001 - nunca cerrar engine bajo worker vivo
            # El propio worker toma el cierre pendiente desde ``_finish_worker``.
            return

    def _defer_engine_close_until_bindings(self) -> None:
        def close_after_bindings() -> None:
            self._bindings_idle.wait()
            self._close_engine_once()

        reaper = threading.Thread(
            target=close_after_bindings,
            name=f"nexo-bridge-close-bindings-{self._conversation_id}",
            daemon=True,
        )
        try:
            reaper.start()
        except Exception:  # el callback que libera bindings toma el cierre
            return

    def _close_engine_once(self) -> None:
        close_engine = getattr(self._engine, "close", None)
        if not callable(close_engine) and self._on_engine_closed is None:
            return
        if not self._mission_workers_stopped():
            self._defer_engine_close_until_missions()
            return
        with self._lock:
            if self._engine_closed or self._engine_close_in_progress:
                return
            self._engine_close_in_progress = True
        try:
            if callable(close_engine):
                close_engine()
            if self._on_engine_closed is not None:
                self._on_engine_closed()
        except Exception:  # noqa: BLE001 - un segundo close puede reintentar
            with self._lock:
                self._engine_close_in_progress = False
            return
        with self._lock:
            self._engine_close_in_progress = False
            self._engine_closed = True

    def _emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
        bound = dict(event)
        bound["conversation_id"] = self._conversation_id
        self._raw_emit(bound)

    def _emit_global(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
        self._raw_emit(dict(event))

    # ------------------------------------------------------------------ #
    # Turnos y herramientas en worker cancelable.
    # ------------------------------------------------------------------ #
    def _schedule_operation(
        self,
        request_id: Any,
        operation_id: str,
        launch: Callable[[threading.Event], None],
    ) -> bool:
        with self._lock:
            if self._closed or self._active_operation_id or self._binding_update:
                self._emit(events.busy(request_id, self._conversation_id))
                return False
            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._active_operation_id = operation_id
            self._operation_state = "reserved"

        def start() -> None:
            with self._lock:
                cancelled = self._closed or cancel_event.is_set() or self._active_operation_id != operation_id
                if not cancelled:
                    self._operation_state = protocol.RUNTIME_RUNNING
            if cancelled:
                self._runtime_pool.complete(self._conversation_id, operation_id)
                return
            self._emit(
                events.runtime_status(
                    self._conversation_id,
                    protocol.RUNTIME_RUNNING,
                    operation_id=operation_id,
                    turn_id=operation_id if operation_id.startswith("t") else "",
                )
            )
            with self._lock:
                cancelled = self._closed or cancel_event.is_set() or self._active_operation_id != operation_id
            if cancelled:
                self._runtime_pool.complete(self._conversation_id, operation_id)
                return
            try:
                launch(cancel_event)
            except Exception as exc:  # noqa: BLE001 - Thread.start no deja operacion fantasma
                with self._lock:
                    if self._active_operation_id == operation_id:
                        self._active_operation_id = ""
                        self._cancel_event = None
                        self._worker = None
                        self._operation_state = protocol.RUNTIME_FAILED
                self._runtime_pool.complete(self._conversation_id, operation_id)
                self._emit(
                    events.error(
                        f"No se pudo iniciar el worker: {type(exc).__name__}",
                        conversation_id=self._conversation_id,
                        operation_id=operation_id,
                        code="worker_start_failed",
                    )
                )
                self._emit(
                    events.runtime_status(
                        self._conversation_id,
                        protocol.RUNTIME_FAILED,
                        operation_id=operation_id,
                        turn_id=operation_id if operation_id.startswith("t") else "",
                    )
                )

        submission = self._runtime_pool.submit(
            PoolOperation(
                conversation_id=self._conversation_id,
                operation_id=operation_id,
                start=start,
            )
        )
        if not submission.accepted:
            with self._lock:
                if self._active_operation_id == operation_id:
                    self._active_operation_id = ""
                    self._cancel_event = None
                    self._operation_state = protocol.RUNTIME_IDLE
            self._emit(events.busy(request_id, self._conversation_id))
            return False
        self._emit(events.ack(request_id, conversation_id=self._conversation_id, operation_id=operation_id))
        if submission.state == protocol.RUNTIME_QUEUED:
            with self._lock:
                self._operation_state = protocol.RUNTIME_QUEUED
            self._emit(
                events.runtime_status(
                    self._conversation_id,
                    protocol.RUNTIME_QUEUED,
                    operation_id=operation_id,
                    turn_id=operation_id if operation_id.startswith("t") else "",
                )
            )
            self._emit(events.queued_position(self._conversation_id, operation_id, submission.queued_position))
        else:
            start()
        return True

    def _resolve_turn_waiter(
        self,
        operation_id: str,
        *,
        status: str,
        reply: str = "",
        error: str = "",
    ) -> None:
        if not operation_id:
            return
        with self._lock:
            waiter = self._turn_waiters.pop(operation_id, None)
        if waiter is None:
            return
        self._notify_intercom(waiter, IntercomTurnResult(status, reply, error, operation_id))

    @staticmethod
    def _notify_intercom(callback: Callable[[IntercomTurnResult], None], result: IntercomTurnResult) -> None:
        try:
            callback(result)
        except Exception as exc:  # noqa: BLE001 - fallar la proyeccion nunca impide liberar la sesion
            LOGGER.warning("No se pudo publicar el cierre de un turno intercom: %s", type(exc).__name__)

    def _turn_waiters_resolve_all_cancelled(self) -> None:
        with self._lock:
            waiters = list(self._turn_waiters.items())
            self._turn_waiters.clear()
        for _op_id, callback in waiters:
            self._notify_intercom(callback, IntercomTurnResult(protocol.TURN_CANCELLED, error="Conversacion cerrada"))

    def start_intercom_turn(
        self,
        text: str,
        *,
        intercom_binding: IntercomRuntimeBinding | None,
        on_result: Callable[[IntercomTurnResult], None],
        mission_mode: str | None = None,
    ) -> str | None:
        return self._start_turn(
            f"intercom-{uuid4().hex[:8]}",
            text,
            intercom_binding=intercom_binding,
            mission_mode=mission_mode,
            turn_waiter=on_result,
        )

    def run_intercom_turn(
        self,
        text: str,
        *,
        intercom_binding: IntercomRuntimeBinding | None = None,
        timeout_seconds: float = 30.0,
        mission_mode: str | None = None,
    ) -> IntercomTurnResult:
        """Ejecuta un turno encapsulado bajo el pool para comunicacion entre hilos."""
        done = threading.Event()
        result = IntercomTurnResult(protocol.TURN_ERROR, error="Turno intercom sin resultado")

        def complete(outcome: IntercomTurnResult) -> None:
            nonlocal result
            result = outcome
            done.set()

        turn_id = self.start_intercom_turn(
            text,
            intercom_binding=intercom_binding,
            mission_mode=mission_mode,
            on_result=complete,
        )
        if turn_id is None:
            return IntercomTurnResult("delivered_to_inbox")
        parent_cancel = current_cancel_event()
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            if done.wait(min(remaining, 0.05) if parent_cancel is not None else remaining):
                return result
            if parent_cancel is not None and parent_cancel.is_set():
                self._cancel_active(turn_id, emit_ack=False)
                return IntercomTurnResult(protocol.TURN_CANCELLED, error="El hilo padre cancelo el turno delegado.")
            if time.monotonic() >= deadline:
                self._cancel_active(turn_id, emit_ack=False)
                return IntercomTurnResult("timed_out", error="El turno delegado excedio el timeout.")

    def _start_turn(
        self,
        request_id: Any,
        command_text: str,
        *,
        attachment_ids: tuple[str, ...] = (),
        approval_response: bool = False,
        runtime_approval: dict[str, str] | None = None,
        mission_mode: str | None = None,
        intercom_binding: IntercomRuntimeBinding | None = None,
        turn_waiter: Callable[[IntercomTurnResult], None] | None = None,
    ) -> str | None:
        with self._lock:
            approval_response = approval_response or self._is_background_approval_control(command_text)
            if (self._pending_approval_turn_id or self._tool_approvals) and not approval_response:
                self._emit(events.busy(request_id, self._conversation_id))
                return None
            self._turn_seq += 1
            turn_id = f"t{self._turn_seq}"
            if turn_waiter is not None:
                self._turn_waiters[turn_id] = turn_waiter

        def launch(cancel_event: threading.Event) -> None:
            self._emit(events.turn_start(self._conversation_id, turn_id))
            worker = threading.Thread(
                target=self._run_turn,
                args=(
                    turn_id,
                    command_text,
                    cancel_event,
                    attachment_ids,
                    approval_response,
                    runtime_approval,
                    mission_mode,
                    intercom_binding,
                ),
                name=f"nexo-bridge-{self._conversation_id}-{turn_id}",
                daemon=True,
            )
            try:
                with self._lock:
                    if self._closed:
                        raise RuntimeError("La conversacion esta cerrada")
                    self._worker = worker
                    worker.start()
            except Exception:
                with self._lock:
                    self._worker = None
                self._emit(events.turn_end(self._conversation_id, turn_id, protocol.TURN_ERROR))
                self._resolve_turn_waiter(turn_id, status=protocol.TURN_ERROR, error="worker_start_failed")
                raise

        scheduled = self._schedule_operation(request_id, turn_id, launch)
        if not scheduled:
            with self._lock:
                self._turn_waiters.pop(turn_id, None)
            return None
        if command_text.strip() and not approval_response and self._on_text_chat_accepted:
            self._on_text_chat_accepted(command_text)
        return turn_id

    @capture_routing()
    def _run_turn(
        self,
        turn_id: str,
        command_text: str,
        cancel_event: threading.Event,
        attachment_ids: tuple[str, ...],
        approval_response: bool,
        runtime_approval: dict[str, str] | None,
        mission_mode: str | None = None,
        intercom_binding: IntercomRuntimeBinding | None = None,
    ) -> None:
        draft_seq = 0
        runtime_status = protocol.RUNTIME_IDLE
        status = protocol.TURN_ERROR
        response: object | None = None
        turn_error = ""
        pending: dict[str, Any] | None = None
        initial_network_access = None
        active_binding = (
            replace(intercom_binding, turn_id=turn_id)
            if intercom_binding is not None
            else self._intercom_binding_factory(turn_id)
            if self._intercom_binding_factory is not None
            else None
        )
        registry_for_binding = getattr(self._engine, "tool_registry", None)
        observer = TurnObserver(self._engine, self._conversation_id, turn_id, self._emit)
        transcript = getattr(getattr(self._engine, "session", None), "transcript", None)
        missions = MissionTracker(self._engine, self._conversation_id, turn_id, self._emit)
        with self._lock:
            self._mission_tracker = missions
            approval_origin = self._pending_approval_turn_id if approval_response else ""

        def on_progress(update: Any) -> None:
            nonlocal draft_seq
            if cancel_event.is_set():
                raise _TurnCancelled
            stage = str(getattr(update, "stage", "") or "")
            if stage in DRAFT_RESET_STAGES:
                draft_seq += 1
                self._emit(events.draft_reset(self._conversation_id, turn_id, draft_seq))
            phase_message = str(getattr(update, "message", "") or "")
            iteration = int(getattr(update, "iteration", 0) or 0)
            observer.remember_phase(stage, phase_message, iteration)
            self._emit(
                events.phase(
                    self._conversation_id,
                    turn_id,
                    stage=stage,
                    message=phase_message,
                    iteration=iteration,
                )
            )

        def on_token(chunk: str) -> None:
            if cancel_event.is_set():
                raise _TurnCancelled
            if chunk:
                self._emit(events.token(self._conversation_id, turn_id, draft_seq, chunk))

        try:
            self._sync_engine_bindings()
            initial_scope = getattr(self._engine, "conversation_scope", None)
            initial_network_access = getattr(initial_scope, "network_access", None)
            bind_intercom_runtime(registry_for_binding, active_binding)
            try:
                with (
                    cancellation_scope(cancel_event),
                    transcript_turn_scope(transcript, turn_id),
                    intercom_turn_scope(active_binding),
                ):
                    if runtime_approval is None:
                        response = self._process_turn(
                            command_text,
                            attachment_ids,
                            progress_callback=on_progress,
                            stream_callback=on_token,
                            mission_mode=mission_mode,
                        )
                    else:
                        approval_port = self._runtime_approvals
                        if approval_port is None:
                            raise RuntimeError("Servicio de aprobacion runtime no disponible")
                        current_approval = _detect_pending_approval(self._engine, job_id=runtime_approval["job_id"])
                        if (
                            current_approval is None
                            or str(current_approval.get("job_id", "") or "") != runtime_approval["job_id"]
                            or _approval_fingerprint(current_approval) != runtime_approval["fingerprint"]
                        ):
                            raise RuntimeError("La aprobacion runtime cambio antes de resolver")
                        scope = getattr(self._engine, "conversation_scope", None)
                        if not isinstance(scope, ConversationScope):
                            raise RuntimeError("ConversationScope no disponible")
                        if not self._commit_side_effect(cancel_event, turn_id):
                            raise _TurnCancelled
                        response = approval_port.resolve(
                            self._engine,
                            scope,
                            decision=runtime_approval["decision"],
                            conversation_id=self._conversation_id,
                            turn_id=runtime_approval["turn_id"],
                            job_id=runtime_approval["job_id"],
                            token=runtime_approval["token"],
                            expected_fingerprint=runtime_approval["fingerprint"],
                        )
            finally:
                bind_intercom_runtime(registry_for_binding, None)
            self._sync_engine_bindings()
            if cancel_event.is_set():
                raise _TurnCancelled
            pending = _detect_pending_approval(self._engine)
            if cancel_event.is_set():
                raise _TurnCancelled
            status = protocol.TURN_AWAITING_APPROVAL if pending is not None else protocol.TURN_OK
            runtime_status = protocol.RUNTIME_AWAITING_APPROVAL if pending is not None else protocol.RUNTIME_IDLE
        except (OperationCancelled, _TurnCancelled):
            status = protocol.TURN_CANCELLED
            runtime_status = protocol.RUNTIME_INTERRUPTED
            pending = None
        except Exception as exc:  # noqa: BLE001 - un turno nunca tumba el bridge; turn.end SIEMPRE se emite
            turn_error = f"{type(exc).__name__}: {exc}"
            self._emit(
                events.error(
                    turn_error,
                    conversation_id=self._conversation_id,
                    turn_id=turn_id,
                )
            )
            status = protocol.TURN_ERROR
            runtime_status = protocol.RUNTIME_FAILED
            try:
                pending = _detect_pending_approval(self._engine)
            except Exception:  # noqa: BLE001 - preservar cleanup aunque el runtime falle
                pending = None
            if pending is not None:
                runtime_status = protocol.RUNTIME_AWAITING_APPROVAL
        try:
            self._sync_engine_bindings()
        except Exception as exc:  # noqa: BLE001 - cleanup del pool es incondicional
            self._emit(
                events.error(
                    f"No se pudieron refrescar bindings: {type(exc).__name__}",
                    conversation_id=self._conversation_id,
                    turn_id=turn_id,
                    code="binding_sync_failed",
                )
            )
            if status in {protocol.TURN_OK, protocol.TURN_AWAITING_APPROVAL}:
                status = protocol.TURN_ERROR
                runtime_status = protocol.RUNTIME_FAILED
                pending = None
        message_event: dict[str, Any] | None = None
        approval_event: dict[str, Any] | None = None
        with self._lock:
            if cancel_event.is_set():
                status = protocol.TURN_CANCELLED
                runtime_status = protocol.RUNTIME_INTERRUPTED
                pending = None
            elif response is not None:
                message_event = events.message(self._conversation_id, turn_id, str(response))
            if pending is not None:
                fingerprint = _approval_fingerprint(pending)
                approval_turn_id = (
                    self._pending_approval_turn_id
                    if approval_response
                    and self._pending_approval_turn_id
                    and self._pending_approval_fingerprint == fingerprint
                    else turn_id
                )
                self._pending_approval_turn_id = approval_turn_id
                self._pending_approval_job_id = str(pending.get("job_id", "") or "")
                self._pending_approval_fingerprint = fingerprint
                approval_event = events.approval(self._conversation_id, approval_turn_id, **pending)
            elif approval_response and status == protocol.TURN_OK:
                self._pending_approval_turn_id = ""
                self._pending_approval_job_id = ""
                self._pending_approval_fingerprint = ""
            self._operation_state = _OPERATION_TERMINAL
            checkpoint_shutdown = self._closed and status == protocol.TURN_CANCELLED
        if checkpoint_shutdown:
            observer.checkpoint_shutdown()
        if message_event is not None:
            self._emit(message_event)
        final_scope = getattr(self._engine, "conversation_scope", None)
        if initial_network_access is not None and final_scope is not None:
            if final_scope.network_access != initial_network_access:
                self._emit(scope_event(self._engine, self._conversation_id))
        if approval_event is not None:
            self._emit(approval_event)
        with self._lock:
            if self._mission_tracker is missions:
                self._mission_tracker = None
        try:
            missions.finish()
        except Exception:  # noqa: BLE001 - la proyeccion de mision nunca impide cerrar el turno
            self._emit(events.error("No se pudo publicar la mision", conversation_id=self._conversation_id))
        publish_turn_routing(self._engine, self._conversation_id, turn_id, self._emit)
        # Preparar todos los eventos dependientes del engine con el slot propio.
        # Al publicar turn.end ya se puede aceptar el siguiente turno.
        outcome = _turn_outcome(self._engine, status, pending is not None)
        details_event = turn_details_event(observer, self._turn_patches, self._lock)
        if isinstance(transcript, TranscriptStore):
            try:
                transcript.record_turn_trace(
                    {
                        **observer.history_trace(status),
                        "outcome": outcome.outcome,
                        "recovery_actions": outcome.recovery_actions,
                        "patch_id": details_event.get("details", {}).get("patch_id"),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - optional history cannot keep the engine worker occupied
                LOGGER.warning("No se pudo guardar la traza del turno: %s", type(exc).__name__)
        reported_status = status
        if status == protocol.TURN_OK:
            product_status = str(getattr(getattr(self._engine, "last_task_state", None), "status", ""))
            if product_status in {"failed", "blocked"}:
                reported_status = product_status
            if (runtime_approval or {}).get("decision") == "deny" or command_text.strip().split(" ", 1)[
                0
            ].lower() == "/deny":
                reported_status = "denied"
        on_intercom_approval = self._on_intercom_approval
        if approval_origin and on_intercom_approval is not None:
            receipt_turn = (
                self._pending_approval_turn_id if reported_status == protocol.TURN_AWAITING_APPROVAL else turn_id
            )
            report = IntercomTurnResult(reported_status, str(response or ""), turn_error, receipt_turn)
            self._notify_intercom(lambda result: on_intercom_approval(approval_origin, result), report)
        self._finish_worker(
            runtime_status,
            turn_events=(
                events.turn_outcome(self._conversation_id, turn_id, outcome.outcome, outcome.recovery_actions),
                events.turn_end(self._conversation_id, turn_id, status),
                details_event,
            ),
            waiter_result=(reported_status, str(response or "") if message_event is not None else "", turn_error),
        )

    def _start_tool(self, request_id: Any, name: str, request: dict[str, Any]) -> None:
        if name == "restore_patch" and not snapshot_belongs(request, self._turn_patches, self._lock):
            self._emit(
                events.error(
                    "Snapshot ajeno o no observado en esta conversacion",
                    conversation_id=self._conversation_id,
                    request_id=request_id,
                )
            )
            return
        with self._lock:
            requested_approval_id = str(request.get("approval_id", "") or "").strip()
            if self._pending_approval_turn_id or (
                self._tool_approvals and requested_approval_id not in self._tool_approvals
            ):
                self._emit(events.busy(request_id, self._conversation_id))
                return
        operation_id = protocol.validate_operation_id(f"tool:{uuid4().hex}")

        def launch(cancel_event: threading.Event) -> None:
            worker = threading.Thread(
                target=self._run_tool,
                args=(request_id, name, request, cancel_event, operation_id),
                name=f"nexo-bridge-{self._conversation_id}-tool",
                daemon=True,
            )
            try:
                with self._lock:
                    if self._closed:
                        raise RuntimeError("La conversacion esta cerrada")
                    self._worker = worker
                    worker.start()
            except Exception:
                with self._lock:
                    self._worker = None
                raise

        self._schedule_operation(request_id, operation_id, launch)

    def _run_tool(
        self,
        request_id: Any,
        name: str,
        request: dict[str, Any],
        cancel_event: threading.Event,
        operation_id: str,
    ) -> None:
        runtime_status = protocol.RUNTIME_IDLE
        try:
            self._sync_engine_bindings()
            registry = getattr(self._engine, "tool_registry", None)
            if registry is None:
                raise ValueError("Registro de herramientas no disponible")
            raw_args = request.get("args", {})
            if not isinstance(raw_args, dict):
                raise ValueError("args debe ser un objeto")
            args: dict[str, object] = {str(key): value for key, value in raw_args.items()}
            if name in {"add_working_directory", "open_as_project"}:
                if request.get("approved") is True and not request.get("approval_id"):
                    raise ValueError("approved no concede autorizacion; falta approval_id")
                store = getattr(self._engine, "conversation_scope_store", None)
                path = scope_change_path(request.get("path", raw_args.get("path")), getattr(store, "data_root", None))
                args = {"path": str(path)}
                if self._consume_tool_approval(name, args, request, cancel_event, operation_id):
                    args["approved"] = True
            else:
                scrubbed = scrub_reserved_approval_fields(args)
                args = {str(key): value for key, value in scrubbed.items()} if isinstance(scrubbed, dict) else {}
                if self._consume_tool_approval(name, args, request, cancel_event, operation_id):
                    args["approved"] = True
                    # Transport tokens are consumed above, not general tool arguments.
                    # Patch handlers also require the token for their own backstop.
                    if name in {"apply_patch", "rollback_patch", "restore_patch"} and "confirmation_token" in request:
                        args["confirmation_token"] = str(request["confirmation_token"])
            if cancel_event.is_set():
                raise _TurnCancelled
            restore_scope = getattr(getattr(registry, "filesystem_scope_resolver", None), "conversation_scope", None)
            if name in {"add_working_directory", "open_as_project"} and args.get("approved") is not True:
                result = ToolResult(
                    name,
                    "blocked",
                    "Confirma el cambio de carpeta de la conversacion.",
                    {"path": args["path"], "preview": args["path"]},
                    requires_approval=True,
                    blocked_reason="working_directory_requires_approval",
                )
            elif (
                name == "restore_patch"
                and args.get("approved") is not True
                and getattr(restore_scope, "permission_mode", None) is PermissionMode.AUTOMATIC
            ):
                # Revertir desde Desktop requiere siempre un grant del servidor,
                # tambien con permisos Automaticos. args.approved ya fue eliminado.
                result = ToolResult(
                    name,
                    "blocked",
                    "Confirma la restauracion del turno.",
                    {"patch_id": args.get("patch_id"), "risk_class": "FILE_WRITE", "confirmation_policy": "confirm"},
                    requires_approval=True,
                    blocked_reason="restore_requires_approval",
                )
            else:
                result = registry.execute(name, _source="composer", **args)
            payload: dict[str, Any]
            approval_id = ""
            if cancel_event.is_set():
                status = "cancelled"
                payload = {"status": status, "blocked_reason": status}
            else:
                payload = result_payload(result)
                if result.requires_approval and args.get("approved") is not True:
                    artifacts = dict(result.artifacts or {})
                    strict = strict_confirmation(artifacts)
                    created = self._create_tool_approval(
                        name,
                        args,
                        strict,
                        artifacts,
                        operation_id,
                        cancel_event,
                    )
                    if created is not None:
                        approval_id, token = created
                        runtime_status = protocol.RUNTIME_AWAITING_APPROVAL
                        payload.update(
                            {
                                "approval_id": approval_id,
                                "confirmation_policy": "confirm_strict" if strict else "confirm",
                                "confirm_strict": strict,
                                "confirmation_token": token,
                            }
                        )
            with self._lock:
                if cancel_event.is_set():
                    if approval_id:
                        self._tool_approvals.pop(approval_id, None)
                    runtime_status = protocol.RUNTIME_INTERRUPTED
                    payload = {"status": "cancelled", "blocked_reason": "cancelled"}
                self._emit(
                    events.tool_result(
                        self._conversation_id,
                        request_id,
                        name,
                        payload,
                        turn_id=operation_id if payload.get("requires_approval") else "",
                    )
                )
                if name == "restore_patch" and payload.get("status") == "ok":
                    refresh_turn_details(
                        self._engine, self._turn_patches, args.get("patch_id"), self._conversation_id, self._emit
                    )
                self._emit(
                    events.activity(
                        self._conversation_id,
                        name,
                        {
                            "status": payload.get("status"),
                            "artifacts": payload.get("artifacts", {}),
                            "blocked_reason": payload.get("blocked_reason", ""),
                        },
                    )
                )
            if name in {"add_working_directory", "open_as_project"} and result.ok:
                self._emit(scope_event(self._engine, self._conversation_id))
        except (OperationCancelled, _TurnCancelled):
            runtime_status = protocol.RUNTIME_INTERRUPTED
            payload = {"status": "cancelled", "blocked_reason": "cancelled"}
            self._emit(events.tool_result(self._conversation_id, request_id, name, payload))
            self._emit(events.activity(self._conversation_id, name, payload))
        except Exception as exc:  # noqa: BLE001 - una tool no tumba el bridge
            runtime_status = protocol.RUNTIME_FAILED
            self._emit(
                events.error(
                    f"{type(exc).__name__}: {exc}", conversation_id=self._conversation_id, request_id=request_id
                )
            )
        finally:
            try:
                self._sync_engine_bindings()
            except Exception as exc:  # noqa: BLE001 - pool cleanup siempre ocurre
                runtime_status = protocol.RUNTIME_FAILED
                self._emit(
                    events.error(
                        f"No se pudieron refrescar bindings: {type(exc).__name__}",
                        conversation_id=self._conversation_id,
                        code="binding_sync_failed",
                    )
                )
            self._finish_worker(runtime_status)

    def _create_tool_approval(
        self,
        name: str,
        args: dict[str, object],
        strict: bool,
        artifacts: dict[str, object],
        operation_id: str,
        cancel_event: threading.Event,
    ) -> tuple[str, str] | None:
        approval_id = f"tool_approval_{uuid4().hex}"
        token = confirmation_token(name, args, artifacts, approval_id, strict)
        digest = action_payload_digest(action_type=name, args=args)
        expires_at = time.monotonic() + 600.0
        with self._lock:
            if cancel_event.is_set():
                return None
            now = time.monotonic()
            self._tool_approvals = {key: value for key, value in self._tool_approvals.items() if value[4] > now}
            self._tool_approvals[approval_id] = (name, digest, strict, token, expires_at, operation_id, time.time())
        return approval_id, token

    def _consume_tool_approval(
        self,
        name: str,
        args: dict[str, object],
        request: dict[str, Any],
        cancel_event: threading.Event,
        operation_id: str,
    ) -> bool:
        approval_id = str(request.get("approval_id", "") or "").strip()
        if not approval_id:
            return False
        digest = action_payload_digest(action_type=name, args=args)
        with self._lock:
            pending = self._tool_approvals.get(approval_id)
            if pending is None:
                return False
            expected_name, expected_digest, strict, token, expires_at, expected_operation_id, _ = pending
            if expires_at <= time.monotonic() or expected_name != name:
                self._tool_approvals.pop(approval_id, None)
                return False
            if digest != expected_digest:
                return False
            if str(request.get("turn_id", "") or "").strip() != expected_operation_id:
                return False
            if strict and not matches_strict_token(str(request.get("confirmation_token", "") or ""), token):
                return False
            if cancel_event.is_set() or self._active_operation_id != operation_id:
                raise _TurnCancelled
            self._tool_approvals.pop(approval_id, None)
            self._operation_state = _SIDE_EFFECT_COMMITTED
        return True

    def _commit_side_effect(self, cancel_event: threading.Event, operation_id: str) -> bool:
        """Lineariza cancelacion contra el inicio de un efecto irreversible."""

        with self._lock:
            if cancel_event.is_set() or self._active_operation_id != operation_id:
                return False
            self._operation_state = _SIDE_EFFECT_COMMITTED
            return True

    def _emit_interrupted_checkpoint(self) -> None:
        scope = getattr(self._engine, "conversation_scope", None)
        job_id = str(getattr(scope, "interrupted_job_id", "") or "")
        if not job_id:
            return
        digest = hashlib.sha256(f"{self._conversation_id}\0{job_id}".encode()).hexdigest()[:32]
        operation_id = protocol.validate_operation_id(f"recovery:{digest}")
        self._emit(
            events.runtime_status(
                self._conversation_id,
                protocol.RUNTIME_INTERRUPTED,
                operation_id=operation_id,
                recovery=True,
            )
        )
        self._emit(
            events.activity(
                self._conversation_id,
                "recovery",
                {"status": protocol.RUNTIME_INTERRUPTED, "job_id": job_id},
            )
        )

    def _finish_worker(
        self,
        runtime_status: str = protocol.RUNTIME_IDLE,
        *,
        turn_events: tuple[dict[str, Any], ...] = (),
        waiter_result: tuple[str, str, str] | None = None,
    ) -> None:
        with self._lock:
            if runtime_status == protocol.RUNTIME_IDLE and (self._pending_approval_turn_id or self._tool_approvals):
                runtime_status = protocol.RUNTIME_AWAITING_APPROVAL
            operation_id = self._active_operation_id
            if operation_id:
                self._active_operation_id = ""
                self._cancel_event = None
                self._operation_state = runtime_status
            pending = self._pending_permission
            self._pending_permission = None
        if operation_id:
            terminal_event = events.runtime_status(
                self._conversation_id,
                runtime_status,
                operation_id=operation_id,
                turn_id=operation_id if operation_id.startswith("t") else "",
            )
            if runtime_status != protocol.RUNTIME_IDLE:
                self._emit(terminal_event)
            self._runtime_pool.complete(self._conversation_id, operation_id)
            if runtime_status == protocol.RUNTIME_IDLE:
                self._emit(terminal_event)
            if waiter_result is not None:
                self._resolve_turn_waiter(
                    operation_id,
                    status=waiter_result[0],
                    reply=waiter_result[1],
                    error=waiter_result[2],
                )

        try:
            if pending is not None:
                self._apply_permission(*pending)
            for event in turn_events:
                self._emit(event)
        finally:
            with self._lock:
                if self._worker is threading.current_thread():
                    self._worker = None
                close_engine = self._closed and self._worker is None
            if close_engine:
                self._close_engine_once()
        if runtime_status == protocol.RUNTIME_IDLE and not self._closed and self._on_intercom_idle is not None:
            try:
                self._on_intercom_idle()
            except Exception as exc:  # noqa: BLE001 - no romper el cierre si el buzon no se puede leer
                LOGGER.warning("No se pudo despachar el buzon intercom: %s", type(exc).__name__)

    def _cancel_active(
        self,
        requested_operation_id: str,
        *,
        request_id: Any = None,
        emit_ack: bool = True,
    ) -> None:
        if emit_ack:
            self._emit(events.ack(request_id, conversation_id=self._conversation_id))
        with self._lock:
            operation_id = self._active_operation_id
            cancel_event = self._cancel_event
            operation_state = self._operation_state
            operation_committed = operation_state == _SIDE_EFFECT_COMMITTED
            if (
                cancel_event is not None
                and operation_state not in {_OPERATION_TERMINAL, _SIDE_EFFECT_COMMITTED}
                and (not requested_operation_id or requested_operation_id == operation_id)
            ):
                cancel_event.set()
            if operation_state not in {_OPERATION_TERMINAL, _SIDE_EFFECT_COMMITTED}:
                self._runtime_pool.cancel_waiting_delegation(self._conversation_id)
        if operation_committed and (not requested_operation_id or requested_operation_id == operation_id):
            self._emit(
                events.activity(
                    self._conversation_id,
                    "cancel",
                    {"status": "too_late", "operation_id": operation_id},
                )
            )
            return
        if operation_state == _OPERATION_TERMINAL:
            if self._runtime_pool.cancel_waiting_delegation(self._conversation_id):
                return
            self._emit(
                events.activity(
                    self._conversation_id,
                    "cancel",
                    {"status": "idle", "operation_id": operation_id},
                )
            )
            return
        if cancel_event is None or (requested_operation_id and requested_operation_id != operation_id):
            revoked: list[str] = []
            with self._lock:
                for approval_id, approval in tuple(self._tool_approvals.items()):
                    if not requested_operation_id or approval[5] == requested_operation_id:
                        revoked.append(approval_id)
                        self._tool_approvals.pop(approval_id, None)
            if revoked:
                self._emit(
                    events.runtime_status(
                        self._conversation_id,
                        protocol.RUNTIME_INTERRUPTED,
                        operation_id=requested_operation_id or "tool:approval",
                    )
                )
                self._emit(
                    events.activity(
                        self._conversation_id,
                        "cancel",
                        {"status": "approval_revoked", "operation_id": requested_operation_id},
                    )
                )
                return
            self._emit(
                events.activity(
                    self._conversation_id,
                    "cancel",
                    {"status": "idle", "operation_id": operation_id},
                )
            )
            return
        if operation_state == protocol.RUNTIME_QUEUED:
            if self._runtime_pool.cancel_queued(self._conversation_id, operation_id):
                # Liberar ANTES de publicar turn.end (misma razon que _run_turn:
                # la senal terminal no puede adelantar a la liberacion).
                with self._lock:
                    self._active_operation_id = ""
                    self._cancel_event = None
                    runtime_status = (
                        protocol.RUNTIME_AWAITING_APPROVAL
                        if self._pending_approval_turn_id or self._tool_approvals
                        else protocol.RUNTIME_INTERRUPTED
                    )
                    self._operation_state = runtime_status
                if operation_id.startswith("t"):
                    self._emit(
                        events.turn_end(
                            self._conversation_id,
                            operation_id,
                            protocol.TURN_CANCELLED,
                        )
                    )
                self._emit(
                    events.runtime_status(
                        self._conversation_id,
                        runtime_status,
                        operation_id=operation_id,
                        turn_id=operation_id if operation_id.startswith("t") else "",
                    )
                )
            return
        self._cancel_engine_services()
        try:
            self._checkpoint_interruption()
        except Exception:  # noqa: BLE001 - cancelacion no puede quedar sin senal
            pass
        self._emit(
            events.activity(
                self._conversation_id,
                "cancel",
                {"status": "signalled", "operation_id": operation_id},
            )
        )

    def _cancel_engine_services(self) -> None:
        registry = getattr(self._engine, "tool_registry", None)
        command_service = getattr(registry, "run_command_service", None)
        if command_service is not None:
            try:
                command_service.cancel_all()
            except Exception:  # noqa: BLE001 - un servicio no bloquea el resto del cleanup
                pass
        search_service = getattr(registry, "live_file_search_service", None)
        scope = getattr(self._engine, "conversation_scope", None)
        if search_service is not None and scope is not None:
            for search_id in scope.active_search_ids:
                try:
                    search_service.pause(search_id)
                except Exception:  # noqa: BLE001
                    continue

    def _checkpoint_interruption(self) -> None:
        runtime = getattr(self._engine, "agent_runtime", None)
        checkpoint = getattr(runtime, "checkpoint_interrupted_job", None)
        job_id = str(getattr(runtime, "active_job_id", "") or "")
        if self._active_operation_id.startswith("recovery:checkpoint:"):
            return
        if callable(checkpoint):
            job = checkpoint()
            if job is not None and self._mission_conductor_default:
                bind_checkpoint(self._engine, job)
        scope = getattr(self._engine, "conversation_scope", None)
        store = getattr(self._engine, "conversation_scope_store", None)
        if scope is not None and store is not None:
            updated = store.update(
                scope.conversation_id,
                lambda current: replace(
                    current,
                    interrupted_job_id=job_id or current.interrupted_job_id,
                ),
            )
            self._engine.conversation_scope = updated

    def _cancel_search(self, request_id: Any, search_id: str) -> None:
        self._emit(events.ack(request_id, conversation_id=self._conversation_id))
        registry = getattr(self._engine, "tool_registry", None)
        service = getattr(registry, "live_file_search_service", None)
        cancelled = bool(service is not None and search_id and service.cancel(search_id))
        payload = {"search_id": search_id, "cancelled": cancelled}
        self._emit(
            events.tool_result(
                self._conversation_id,
                request_id,
                "search.cancel",
                {"status": "ok", "artifacts": payload},
            )
        )
        self._emit(events.activity(self._conversation_id, "search.cancel", payload))

    def _on_permission_degraded(self, event: AgentEvent) -> None:
        if event.payload.get("conversation_id") != self._conversation_id:
            return
        # El resolver ya retiro la autoridad. La UI refleja ask y solo permite
        # reconocer el aviso, nunca ofrece reactivar Automatico desde el error.
        cause = event.payload.get("cause")
        detail = "scope.json ausente" if cause == "missing" else "scope.json ilegible"
        self._emit(events.permission_change(self._conversation_id, "ask", "applied"))
        self._emit(events.permission_warning(self._conversation_id, "ask", f"Permisos reducidos a ask: {detail}."))

    def _on_sensitive_file_read(self, event: AgentEvent) -> None:
        payload = {
            "category": str(event.payload.get("category", "") or ""),
            "result": str(event.payload.get("result", "") or ""),
            "path": str(event.ephemeral_payload.get("path", "") or ""),
            "created_at": event.created_at,
        }
        self._emit(events.activity(self._conversation_id, "sensitive_file_read", payload))

    def _detach_event_handlers(self) -> None:
        with self._lock:
            event_bus = self._event_bus
            self._event_bus = None
        if event_bus is not None:
            event_bus.unsubscribe("sensitive_file_read", self._on_sensitive_file_read)
            event_bus.unsubscribe("permission_degraded", self._on_permission_degraded)

    def _sync_engine_bindings(self) -> None:
        callback = self._sync_engine_bindings_callback
        if callback is not None:
            callback(self._engine)
        next_bus = getattr(self._engine, "event_bus", None)
        with self._lock:
            if self._closed or next_bus is self._event_bus:
                self._sync_mission_conductor()
                return
            previous_bus = self._event_bus
            self._event_bus = next_bus
        if previous_bus is not None:
            previous_bus.unsubscribe("sensitive_file_read", self._on_sensitive_file_read)
            previous_bus.unsubscribe("permission_degraded", self._on_permission_degraded)
        if next_bus is not None:
            next_bus.subscribe("sensitive_file_read", self._on_sensitive_file_read)
            next_bus.subscribe("permission_degraded", self._on_permission_degraded)
        self._sync_mission_conductor()

    def _handle_permission_change(self, request_id: Any, request: dict[str, Any]) -> None:
        self._emit(events.ack(request_id, conversation_id=self._conversation_id))
        try:
            mode = PermissionMode(str(request.get("mode", "") or "").strip().lower())
        except ValueError:
            self._emit(
                events.error(
                    f"PermissionMode invalido: {request.get('mode', '')}",
                    conversation_id=self._conversation_id,
                )
            )
            return
        warning_accepted = request.get("warning_accepted") is True
        scope = getattr(self._engine, "conversation_scope", None)
        if scope is None:
            self._emit(events.error("ConversationScope no disponible", conversation_id=self._conversation_id))
            return
        change = PermissionModePolicy.request_mode_change(scope, mode, warning_accepted=warning_accepted)
        if change.requires_warning_confirmation:
            self._emit(events.permission_warning(self._conversation_id, mode.value, change.warning))
            return
        with self._lock:
            if self._active_operation_id.startswith("recovery:checkpoint:"):
                self._emit(events.error("Hay una recuperacion en curso", conversation_id=self._conversation_id))
                return
            active = bool(self._active_operation_id)
        lowering = _permission_rank(mode) < _permission_rank(scope.permission_mode)
        if active and lowering:
            apply_when = str(request.get("apply", "") or "")
            if apply_when == "interrupt_now":
                self._cancel_active("", emit_ack=False)
                self._apply_permission(mode, warning_accepted)
            elif apply_when == "next_turn":
                with self._lock:
                    self._pending_permission = (mode, warning_accepted)
                self._emit(
                    events.permission_change(
                        self._conversation_id,
                        mode.value,
                        "pending_next_turn",
                    )
                )
            else:
                self._emit(
                    events.permission_change(
                        self._conversation_id,
                        mode.value,
                        "requires_decision",
                        choices=("interrupt_now", "next_turn"),
                    )
                )
            return
        self._apply_permission(mode, warning_accepted)

    def _apply_permission(self, mode: PermissionMode, warning_accepted: bool) -> None:
        scope = getattr(self._engine, "conversation_scope", None)
        store = getattr(self._engine, "conversation_scope_store", None)
        if scope is None or store is None:
            self._emit(events.error("ConversationScope no disponible", conversation_id=self._conversation_id))
            return
        decisions: list[PermissionModeChange] = []

        def transition(current: ConversationScope) -> ConversationScope:
            change = PermissionModePolicy.request_mode_change(
                current,
                mode,
                warning_accepted=warning_accepted,
            )
            decisions.append(change)
            return current if change.requires_warning_confirmation else change.scope

        updated = store.update(scope.conversation_id, transition)
        change = decisions[-1]
        if change.requires_warning_confirmation:
            self._emit(events.permission_warning(self._conversation_id, mode.value, change.warning))
            return
        self._engine.conversation_scope = updated
        registry = getattr(self._engine, "tool_registry", None)
        resolver = getattr(registry, "filesystem_scope_resolver", None)
        if resolver is not None:
            resolver.conversation_scope = updated
        self._emit(events.permission_change(self._conversation_id, mode.value, "applied"))
        self._emit(scope_event(self._engine, self._conversation_id))

    # ------------------------------------------------------------------ #
    # Status y capacidades.
    # ------------------------------------------------------------------ #
    def _emit_status(self) -> None:
        runtime = getattr(self._engine, "agent_runtime", None)
        if runtime is None:
            self._emit(events.status_event(self._conversation_id, {}))
            return
        try:
            snapshot = runtime.get_status().to_dict()
        except Exception as exc:  # noqa: BLE001 - status nunca tumba el bridge
            self._emit(
                events.error(
                    f"status: {type(exc).__name__}: {exc}",
                    conversation_id=self._conversation_id,
                )
            )
            return
        self._emit(events.status_event(self._conversation_id, _redact_snapshot(snapshot)))

    def _emit_history(self) -> None:
        emit_history(self._engine, self._conversation_id, self._emit)

    def _process_turn(
        self,
        command_text: str,
        attachment_ids: tuple[str, ...],
        *,
        progress_callback: Callable[[Any], None],
        stream_callback: Callable[[str], None],
        mission_mode: str | None = None,
    ) -> Any:
        return process_turn(
            self._engine,
            command_text,
            attachment_ids,
            conversation_id=self._conversation_id,
            emit=self._emit,
            progress_callback=progress_callback,
            stream_callback=stream_callback,
            mission_mode=mission_mode,
            allow_legacy_attachments=self._allow_legacy_attachment_process,
        )

    def _approval_matches(self, request: dict[str, Any]) -> bool:
        turn_id = str(request.get("turn_id", "") or "").strip()
        with self._lock:
            expected_turn = self._pending_approval_turn_id
            expected_job = self._pending_approval_job_id
            expected_fingerprint = self._pending_approval_fingerprint
        if not expected_turn or turn_id != expected_turn:
            self._emit(
                events.error(
                    "Aprobacion rechazada: turn_id ausente, obsoleto o forjado",
                    conversation_id=self._conversation_id,
                    request_id=request.get("id"),
                    turn_id=turn_id or None,
                )
            )
            return False
        requested_job = str(request.get("job_id", "") or "").strip()
        if requested_job != expected_job:
            self._emit(
                events.error(
                    "Aprobacion rechazada: job_id no coincide",
                    conversation_id=self._conversation_id,
                    request_id=request.get("id"),
                    turn_id=turn_id,
                )
            )
            return False
        current = (
            _detect_pending_approval(self._engine, job_id=expected_job)
            if expected_job
            else _detect_pending_approval(self._engine)
        )
        if current is None or _approval_fingerprint(current) != expected_fingerprint:
            self._emit(
                events.error(
                    "Aprobacion rechazada: la solicitud pendiente cambio",
                    conversation_id=self._conversation_id,
                    request_id=request.get("id"),
                    turn_id=turn_id,
                )
            )
            return False
        return True

    def _start_job_approval_if_needed(
        self,
        request_id: Any,
        request: dict[str, Any],
        *,
        decision: str,
    ) -> bool:
        job_id = str(request.get("job_id", "") or "").strip()
        if not job_id:
            return False
        if self._runtime_approvals is None:
            self._emit(
                events.error(
                    "Servicio de aprobacion runtime no disponible",
                    conversation_id=self._conversation_id,
                    request_id=request_id,
                    turn_id=str(request.get("turn_id", "") or "") or None,
                    code="runtime_approval_unavailable",
                )
            )
            return True
        with self._lock:
            runtime_approval = {
                "decision": decision,
                "turn_id": self._pending_approval_turn_id,
                "job_id": self._pending_approval_job_id,
                "token": str(request.get("token", "") or ""),
                "fingerprint": self._pending_approval_fingerprint,
            }
        self._start_turn(
            request_id,
            "",
            approval_response=True,
            runtime_approval=runtime_approval,
        )
        return True

    def _capabilities(self) -> dict[str, Any]:
        return {
            "streaming": True,
            "network": False,
            "processing": "threaded_cancelable",
            "core": {
                "requests": sorted(protocol.CORE_REQUEST_TYPES),
                "events": sorted(protocol.CORE_EVENT_TYPES),
            },
            "features": {
                **protocol.ANNOUNCED_FEATURES,
                **({"missions": 1} if self.mission_conductor_active else {}),
            },
        }

    @staticmethod
    def _approve_command(request: dict[str, Any]) -> str:
        # El token lo TECLEA el humano en la UI y se pasa VERBATIM.
        #
        # Aprobacion a nivel SESSION (lo unico que el bridge surfacea hoy, via
        # engine.pending_patch/pending_action): el token CRUDO hace strict_match en
        # el command handler y aplica el pending. Para que el clasificador de
        # intencion no desvie el token (puede ser un PATH que contiene "status", o
        # una palabra de control), core_turns.process() da PRIORIDAD a un token
        # confirm_strict exacto (_input_matches_strict_pending -> _process_turn ->
        # _try_handle_command -> _matches_strict_confirmation). Un "/approve <token>"
        # NO aplicaria (misrutea a _approve_job). Sin token -> "/approve" (que ahora
        # RECHAZA un patch confirm_strict: se exige el token exacto).
        # Con job_id (jobs del runtime; aun no surfaceado) -> "/approve <id> [token]".
        job_id = str(request.get("job_id", "") or "").strip()
        token = str(request.get("token", "") or "").strip()
        if job_id:
            return f"/approve {job_id} {token}".rstrip()
        if token:
            return token
        return "/approve"

    @staticmethod
    def _reject_command(request: dict[str, Any]) -> str:
        job_id = str(request.get("job_id", "") or "").strip()
        return f"/deny {job_id}" if job_id else "/deny"


class _TurnCancelled(OperationCancelled):
    pass


def _permission_rank(mode: PermissionMode) -> int:
    return {
        PermissionMode.ASK: 0,
        PermissionMode.ACCEPT_EDITS: 1,
        PermissionMode.AUTOMATIC: 2,
    }[mode]
