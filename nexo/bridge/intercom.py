"""Coordinacion del bridge para malla entre conversaciones (P8 / T3.5).

Separa de ``multiplexer.py`` el ciclo de vida de hilos secundarios, el prestamo
cooperativo del pool sin deadlocks y el despacho acotado de turnos intercom.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.runtime_pool import ConversationRuntimePool
from nexo.bridge.service_ports import (
    ConversationLifecyclePort,
    ModelSettingsPort,
    payload_from_contract,
    summary_is_archived,
)
from nexo.cancellation import current_cancel_event
from nexo.context_items import (
    ContextItem,
    ContextItemStore,
    ContextKind,
    ContextOrigin,
    ExtractionStatus,
    RedactionStatus,
    TrustLevel,
)
from nexo.contracts import ReasoningEffort
from nexo.conversation_bus import (
    HANDOFF_KINDS,
    MAX_INTERCOM_HOPS,
    ConversationBusError,
    ConversationIntercomBus,
    IntercomEnvelope,
    IntercomRuntimeBinding,
    IntercomTurnResult,
    ThreadLinkMetadata,
    ThreadNotFoundError,
    ThreadProjectIsolationError,
    cap_child_permission,
    current_intercom_binding,
)
from nexo.conversation_catalog import normalize_conversation_title
from nexo.conversation_lease import ConversationLeaseBusy
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.execution_capabilities import READONLY_MODES, current_capabilities
from nexo.filesystem_scope import normalize_project_relative_parts
from nexo.mission_mode import MissionMode
from nexo.redaction import redact_keyed_payload, redact_payload_tree, redact_sensitive_text
from nexo.runtime.storage import JobStore
from nexo.workspace_locks import WorkspaceLockManager, WorkspaceLockStateError

LOGGER = logging.getLogger(__name__)


def _summary_project_id(summary: Mapping[str, object], scope: ConversationScope | None) -> str:
    if scope is not None and scope.project_id:
        return str(scope.project_id)
    raw = summary.get("project_id")
    return str(raw).strip() if raw else ""


@contextmanager
def _loan_parent_read_fences(engine: Any) -> Iterator[None]:
    """Cede lecturas mientras el padre no ejecuta y revalida antes de devolverle el control."""
    runtime = getattr(engine, "agent_runtime", None)
    locks = getattr(runtime, "workspace_locks", None)
    active_job_id = str(getattr(runtime, "active_job_id", "") or "")
    if runtime is None or not isinstance(locks, WorkspaceLockManager) or not active_job_id:
        yield
        return
    try:
        job = runtime.job_store.get(active_job_id)
        receipt = job.artifacts.get("workspace_lock_result")
        reads = locks.suspend_read_fences(active_job_id, lock_result=receipt) if receipt is not None else ()
    except (ValueError, FileNotFoundError, WorkspaceLockStateError) as exc:
        raise ConversationBusError(
            "No se pudieron verificar las cercas del padre.", code="intercom_parent_fence_lost"
        ) from exc
    try:
        yield
    finally:
        if not locks.restore_read_fences(active_job_id, reads):
            raise ConversationBusError(
                "El padre perdio su cerca de lectura durante el encargo.", code="intercom_parent_fence_lost"
            )


class BridgeIntercomCoordinator:
    """Coordina hilos secundarios sobre ``ConversationLifecyclePort`` y ``ConversationRuntimePool``."""

    def __init__(
        self,
        *,
        data_root: Path | Callable[[], Path],
        lifecycle: ConversationLifecyclePort[Any] | None,
        pool: ConversationRuntimePool,
        scope_for: Callable[[str], ConversationScope],
        session_for: Callable[[str], Any],
        emit: Callable[[dict[str, Any]], None],
        active_conversation_id: Callable[[], str],
        register_known: Callable[[str], None],
        persist_state: Callable[[], None],
        emit_catalog: Callable[[], None],
        session_if_loaded: Callable[[str], Any] | None = None,
        model_settings: ModelSettingsPort[Any] | None = None,
    ) -> None:
        self._data_root_source: Path | Callable[[], Path] = data_root
        self._bus_instance: ConversationIntercomBus | None = None
        self._bus_lock = threading.Lock()
        self._lifecycle = lifecycle
        self._pool = pool
        self._scope_for = scope_for
        self._session_for = session_for
        self._session_if_loaded = session_if_loaded or session_for
        self._emit = emit
        self._active_conversation_id = active_conversation_id
        self._register_known = register_known
        self._persist_state = persist_state
        self._emit_catalog = emit_catalog
        self._model_settings = model_settings

    @property
    def bus(self) -> ConversationIntercomBus:
        with self._bus_lock:
            if self._bus_instance is None:
                root = self._data_root_source() if callable(self._data_root_source) else self._data_root_source
                self._bus_instance = ConversationIntercomBus(Path(root) / "bridge" / "intercom")
            return self._bus_instance

    def binding_for(
        self,
        conversation_id: str,
        *,
        turn_id: str = "",
        hop_count: int = 0,
        call_chain: tuple[str, ...] = (),
        scope: ConversationScope | None = None,
    ) -> IntercomRuntimeBinding:
        resolved_scope = scope
        if resolved_scope is None and self._lifecycle is not None:
            try:
                resolved_scope = self._scope_for(conversation_id)
            except Exception:  # noqa: BLE001 - degradar a scope minimo si aun no existe
                resolved_scope = None
        project_id = str(getattr(resolved_scope, "project_id", "") or "")
        perm_mode = getattr(resolved_scope, "permission_mode", PermissionMode.ASK)
        if not isinstance(perm_mode, PermissionMode):
            perm_mode = PermissionMode.parse(perm_mode)
        return IntercomRuntimeBinding(
            conversation_id=conversation_id,
            turn_id=turn_id,
            hop_count=hop_count,
            call_chain=call_chain,
            project_id=project_id,
            permission_mode=perm_mode,
            spawn_fn=lambda **kw: self.spawn_from_binding(
                conversation_id,
                turn_id=turn_id,
                hop_count=hop_count,
                call_chain=call_chain,
                **kw,
            ),
            send_fn=lambda **kw: self.dispatch_from_binding(
                conversation_id,
                hop_count=hop_count,
                call_chain=call_chain,
                **kw,
            ),
            read_fn=lambda **kw: self.read_from_binding(conversation_id, **kw),
            list_fn=lambda **kw: self.list_from_binding(conversation_id, **kw),
            configure_fn=lambda **kw: self.configure_from_binding(conversation_id, **kw),
        )

    def spawn_background_conversation(
        self,
        parent_conversation_id: str,
        *,
        title: str = "",
        permission_mode: str | PermissionMode | None = None,
        model_target_id: str = "",
        reasoning_effort: str = "",
        mission_mode: str = "",
        turn_id: str = "",
    ) -> tuple[dict[str, Any], ThreadLinkMetadata]:
        if self._lifecycle is None:
            raise ConversationBusError("Servicio de conversaciones no disponible", code="lifecycle_unavailable")
        parent_scope = self._scope_for(parent_conversation_id)
        project_id = str(parent_scope.project_id or "").strip()
        if not project_id:
            raise ThreadProjectIsolationError("La conversacion origen no pertenece a un proyecto activo.")
        capped_mode = cap_child_permission(parent_scope.permission_mode, permission_mode)
        self.bus.assert_can_spawn(parent_conversation_id, turn_id=turn_id)
        model_id, fallback_reason = self._background_model(parent_scope, model_target_id, inherit=True)
        effort = self._parse_effort(reasoning_effort, parent_scope)
        mode = self._intercom_mode(mission_mode)

        child_summary = self._lifecycle.create(title=title, activate=False)
        child_payload = payload_from_contract(child_summary)
        child_id = protocol.validate_conversation_id(child_payload.get("conversation_id"))
        catalog_obj = getattr(self._lifecycle, "_catalog", None)
        scope_store = getattr(catalog_obj, "scope_store", None)
        if scope_store is not None:
            data_root = getattr(scope_store, "data_root", None)
            updated_scope = scope_store.update(
                child_id,
                lambda current: (
                    self._inherit_project_scope(current, parent_scope, capped_mode, data_root=data_root)
                    .with_model_target(model_id)
                    .with_reasoning_effort(effort)
                    .with_network_access(parent_scope.network_access)
                ),
            )
            child_payload["project_id"] = updated_scope.project_id
            child_payload["permission_mode"] = updated_scope.permission_mode.value
            child_payload["model_target_id"] = updated_scope.model_target_id
            child_payload["reasoning_effort"] = updated_scope.reasoning_effort.value
        link = self.bus.register_link(
            parent_conversation_id,
            child_id,
            project_id=project_id,
            parent_permission_mode=parent_scope.permission_mode,
            child_permission_mode=capped_mode,
            title=str(child_payload.get("title") or title),
            turn_id=turn_id,
            mission_mode=mode,
        )
        self._register_known(child_id)
        self._persist_state()
        self._emit(events.conversation_changed(child_id, child_payload, change="created"))
        self._emit_catalog()
        if fallback_reason:
            child_payload = {**child_payload, "model_fallback_reason": fallback_reason}
            LOGGER.info("Modelo de hilo secundario degradado: %s", fallback_reason)
        return child_payload, link

    @staticmethod
    def _parse_effort(value: str, scope: ConversationScope) -> ReasoningEffort:
        if not value:
            return scope.reasoning_effort
        effort = ReasoningEffort.from_value(value)
        if effort is None:
            raise ConversationBusError("Esfuerzo de razonamiento invalido.", code="invalid_thread_effort")
        return effort

    def _background_model(self, scope: ConversationScope, requested: str, *, inherit: bool) -> tuple[str, str]:
        model_id = requested or scope.model_target_id
        if model_id == "auto":
            return model_id, ""
        available = self._model_settings.list_models(scope) if self._model_settings is not None else ()
        targets = {item.get("target_id"): item for target in available for item in (payload_from_contract(target),)}
        target = targets.get(model_id, {})
        if target.get("scope") == "cloud":
            raise ConversationBusError(
                "El cambio de modelo remoto requiere autorizacion en el hilo destino.",
                code="thread_cloud_model_blocked",
            )
        if target.get("scope") == "local" and target.get("ready") is True:
            return model_id, ""
        if inherit and requested and requested != scope.model_target_id:
            parent_id, _ = self._background_model(scope, scope.model_target_id, inherit=False)
            return parent_id, "requested_model_unavailable"
        raise ConversationBusError("El modelo del hilo no esta disponible.", code="thread_model_unavailable")

    @staticmethod
    def _inherit_project_scope(
        current: ConversationScope,
        parent_scope: ConversationScope,
        child_mode: PermissionMode,
        *,
        data_root: Path | None = None,
    ) -> ConversationScope:
        updated = current
        if parent_scope.primary_working_directory is not None and parent_scope.primary_working_directory.is_dir():
            updated = updated.open_as_project(parent_scope.primary_working_directory, data_root=data_root)
            for extra in parent_scope.additional_working_directories:
                if extra.is_dir():
                    updated = updated.with_additional_working_directory(extra)
        if child_mode is PermissionMode.AUTOMATIC:
            updated = updated.with_permission_mode(child_mode, warning_accepted=parent_scope.automatic_warning_accepted)
        else:
            updated = updated.with_permission_mode(child_mode)
        return updated

    def spawn_from_binding(
        self,
        parent_conversation_id: str,
        *,
        title: str = "",
        permission_mode: str = "",
        model_target_id: str = "",
        reasoning_effort: str = "",
        mission_mode: str = "",
        objective: str = "",
        file_refs: Sequence[str] = (),
        context_item_ids: Sequence[str] = (),
        job_id: str = "",
        auto_start: bool = True,
        wait: bool = False,
        timeout_seconds: float = 90.0,
        turn_id: str = "",
        hop_count: int = 0,
        call_chain: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        if hop_count >= MAX_INTERCOM_HOPS:
            raise ConversationBusError("Limite de saltos entre hilos alcanzado.", code="intercom_hop_limit")
        if objective and not 5 <= timeout_seconds <= 180:
            raise ConversationBusError(
                "El timeout del hilo debe estar entre 5 y 180 segundos.", code="invalid_thread_timeout"
            )
        files = self._file_refs(file_refs)
        context = self._work_context(self._scope_for(parent_conversation_id), context_item_ids, job_id, None)
        active = current_intercom_binding()
        spawn_turn_id = (
            active.turn_id if active is not None and active.conversation_id == parent_conversation_id else turn_id
        )
        payload, link = self.spawn_background_conversation(
            parent_conversation_id,
            title=title,
            permission_mode=permission_mode or None,
            model_target_id=model_target_id,
            reasoning_effort=reasoning_effort,
            mission_mode=mission_mode or (MissionMode.EXPLORE.value if objective else ""),
            turn_id=spawn_turn_id,
        )
        result = {"conversation": payload, "link": link.to_dict()}
        if objective:
            result["dispatch"] = self.dispatch_intercom_turn(
                parent_conversation_id,
                link.thread_id,
                objective=objective,
                files_of_interest=files,
                hop_count=hop_count,
                call_chain=call_chain,
                timeout_seconds=timeout_seconds,
                wait=wait,
                trigger_turn=auto_start,
                kind="task_assignment",
                _work_context=context,
            )
        return result

    def dispatch_intercom_turn(
        self,
        source_conversation_id: str,
        target_conversation_id: str,
        *,
        objective: str,
        data: str = "",
        files_of_interest: Sequence[str] = (),
        hop_count: int = 0,
        call_chain: tuple[str, ...] = (),
        idempotency_key: str = "",
        timeout_seconds: float = 30.0,
        trace_id: str = "",
        parent_span_id: str = "",
        wait: bool = True,
        trigger_turn: bool = True,
        mission_mode: str = "",
        kind: str = "handoff",
        subject: str = "",
        context_item_ids: Sequence[str] = (),
        job_id: str = "",
        staged_patch: Mapping[str, object] | None = None,
        _work_context: dict[str, object] | None = None,
        model_target_id: str = "",
        reasoning_effort: str = "",
    ) -> dict[str, Any]:
        if self._lifecycle is None or not self._lifecycle.contains(target_conversation_id):
            raise ThreadNotFoundError(target_conversation_id)
        summaries = {
            str(payload.get("conversation_id", "")): payload
            for item in self._lifecycle.list_summaries(include_archived=True)
            for payload in (payload_from_contract(item),)
        }
        target_summary = summaries.get(target_conversation_id, {})
        source_summary = summaries.get(source_conversation_id, {})
        if summary_is_archived(target_summary) or summary_is_archived(source_summary):
            raise ThreadNotFoundError(target_conversation_id)

        source_scope = self._scope_for(source_conversation_id)
        target_scope = self._scope_for(target_conversation_id)
        src_pid = _summary_project_id(source_summary, source_scope)
        tgt_pid = _summary_project_id(target_summary, target_scope)
        if (
            not src_pid
            or src_pid != tgt_pid
            or source_scope.primary_working_directory != target_scope.primary_working_directory
        ):
            raise ThreadProjectIsolationError()
        if kind not in HANDOFF_KINDS and kind != "reply":
            raise ConversationBusError("Tipo de encargo intercom invalido.", code="invalid_envelope")
        files = self._file_refs(files_of_interest)
        context = (
            _work_context
            if _work_context is not None
            else self._work_context(source_scope, context_item_ids, job_id, staged_patch)
        )
        link = self.bus.get_link(target_conversation_id)
        if model_target_id or reasoning_effort:
            if link is None or link.parent_id != source_conversation_id:
                raise ConversationBusError(
                    "Solo el padre del hilo puede elegir su modelo o esfuerzo.", code="thread_settings_scope"
                )
            if model_target_id:
                self._background_model(target_scope, model_target_id, inherit=False)
            self._parse_effort(reasoning_effort, target_scope)
        mode = self._intercom_mode(mission_mode, default=link.mission_mode if link is not None else "")

        envelope, created_new = self.bus.send_message(
            source_thread_id=source_conversation_id,
            target_thread_id=target_conversation_id,
            kind=kind,
            objective=objective,
            data=data,
            source_title=str(source_scope.title or source_summary.get("title") or source_conversation_id),
            files_of_interest=files,
            source_project_id=src_pid,
            target_project_id=tgt_pid,
            source_permission_mode=source_scope.permission_mode,
            target_permission_mode=target_scope.permission_mode,
            hop_count=hop_count,
            call_chain=call_chain,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            parent_span_id=parent_span_id,
            trigger_turn=trigger_turn,
            wait=wait,
            mission_mode=mode,
            subject=subject,
            work_context=context,
            model_target_id=model_target_id,
            reasoning_effort=reasoning_effort,
        )
        if not created_new:
            outcome = self.bus.dispatch_result(envelope)
            return {
                **self._handoff_receipt(envelope),
                "status": str(outcome.payload.get("result_status") or "ok") if outcome else "delivered_to_inbox",
                "deduplicated": True,
                "reply": str(outcome.payload.get("text", "")) if outcome else "",
            }

        if not trigger_turn or not wait:
            if envelope.trigger_turn:
                state = self._start_background(envelope, target_scope)
            else:
                state = "delivered_to_inbox"
                self._apply_dispatch_model(envelope)
            return {**self._handoff_receipt(envelope), "status": state, "reply": ""}

        if self._pool.state_for(target_conversation_id) != protocol.RUNTIME_IDLE:
            return {**self._handoff_receipt(envelope), "status": "delivered_to_inbox", "reply": ""}
        try:
            target_session = self._session_for(target_conversation_id)
        except ConversationLeaseBusy:
            return {**self._handoff_receipt(envelope), "status": "delivered_to_inbox_external_host", "reply": ""}
        if envelope.trigger_turn and not self.bus.set_dispatch_claim(
            target_conversation_id, envelope.message_id, claimed=True
        ):
            return {**self._handoff_receipt(envelope), "status": "delivered_to_inbox", "reply": ""}

        def execute_child() -> IntercomTurnResult:
            source_session = self._session_if_loaded(source_conversation_id)
            with _loan_parent_read_fences(getattr(source_session, "engine", None)):
                handoff_text, child_binding = self._prepare_turn(envelope, target_scope)
                result: IntercomTurnResult = target_session.run_intercom_turn(
                    handoff_text,
                    intercom_binding=child_binding,
                    timeout_seconds=timeout_seconds,
                    mission_mode=mode or None,
                )
                cancel = current_cancel_event()
                if result.status == "timed_out" and cancel is not None:
                    self._pool.cancel_waiting_delegation(source_conversation_id)
                    cancel.set()
            return result

        try:
            self._apply_dispatch_model(envelope)
            result = self._pool.run_delegated_with_slot_loan(
                source_conversation_id,
                target_conversation_id,
                execute_child,
            )
        except Exception as exc:
            self._finish_dispatch(envelope, target_scope, IntercomTurnResult(protocol.TURN_ERROR, error=str(exc)))
            raise
        if result.status == "delivered_to_inbox":
            self.bus.set_dispatch_claim(target_conversation_id, envelope.message_id, claimed=False)
            return {**self._handoff_receipt(envelope), "status": result.status, "reply": ""}
        return self._finish_dispatch(envelope, target_scope, result)

    @staticmethod
    def _file_refs(paths: Sequence[str]) -> tuple[str, ...]:
        if not isinstance(paths, (list, tuple)) or not all(isinstance(path, str) for path in paths):
            raise ConversationBusError(
                "Las referencias deben ser una lista de rutas.", code="invalid_intercom_file_ref"
            )
        try:
            return tuple("/".join(normalize_project_relative_parts(path)) for path in paths[:12])
        except ValueError as exc:
            raise ConversationBusError(
                "Referencia de archivo fuera del proyecto.", code="invalid_intercom_file_ref"
            ) from exc

    def _work_context(
        self,
        source: ConversationScope,
        context_item_ids: Sequence[str],
        job_id: str,
        staged_patch: Mapping[str, object] | None,
    ) -> dict[str, object]:
        context: dict[str, object] = {}
        if not isinstance(context_item_ids, (list, tuple)) or not all(
            isinstance(item, str) for item in context_item_ids
        ):
            raise ConversationBusError("Se esperaba una lista de ContextItem.", code="invalid_intercom_context")
        if context_item_ids:
            items = {item.id: item for item in ContextItemStore(self._runtime_dir(source)).list()}
            selected = []
            for item_id in dict.fromkeys(context_item_ids[:12]):
                item = items.get(item_id)
                if (
                    item is None
                    or item.provenance.get("project_id") != source.project_id
                    or item.redaction_status not in {RedactionStatus.CLEAN.value, RedactionStatus.REDACTED.value}
                ):
                    raise ConversationBusError(
                        "Contexto sin procedencia de proyecto acreditada.", code="intercom_context_unavailable"
                    )
                selected.append({"id": item.id, "name": item.display_name, "preview": item.sanitized_preview})
            context["context_items"] = selected
        if job_id:
            try:
                job = JobStore.for_data_dir(self._runtime_dir(source)).get(job_id)
            except (ValueError, FileNotFoundError) as exc:
                raise ConversationBusError(
                    "El trabajo no pertenece al hilo origen.", code="intercom_job_unavailable"
                ) from exc
            context["job_id"] = job.job_id
        if staged_patch is not None:
            context["staged_patch"] = dict(staged_patch)
        try:
            safe = redact_payload_tree(redact_keyed_payload(context), max_list_items=12, max_chars=2000)
            if not isinstance(safe, dict) or len(json.dumps(safe, ensure_ascii=False)) > 12_000:
                raise ValueError("payload")
        except (RecursionError, TypeError, ValueError) as exc:
            raise ConversationBusError(
                "El contexto del encargo supera los limites.", code="invalid_intercom_context"
            ) from exc
        return safe

    def _runtime_dir(self, scope: ConversationScope) -> Path:
        store = getattr(getattr(self._lifecycle, "_catalog", None), "scope_store", None)
        if store is None or not scope.project_id:
            raise ThreadProjectIsolationError()
        return Path(store.conversation_dir(scope.conversation_id)) / "runtime"

    @staticmethod
    def _intercom_mode(value: str, *, default: str = "") -> str:
        read_only = current_capabilities().read_only
        value = value or (MissionMode.EXPLORE.value if read_only else default)
        if not value:
            return ""
        try:
            mode = MissionMode.from_value(value)
        except ValueError as exc:
            raise ConversationBusError("Modo de mision del hilo invalido.", code="invalid_thread_mode") from exc
        if mode is MissionMode.AUTONOMOUS:
            raise ConversationBusError("Modo de mision del hilo invalido.", code="invalid_thread_mode")
        if read_only and mode not in READONLY_MODES:
            raise ConversationBusError(
                "El turno padre solo puede encargar trabajo de lectura.", code="mission_mode_read_only"
            )
        return mode.value

    @staticmethod
    def _handoff_receipt(envelope: IntercomEnvelope) -> dict[str, Any]:
        return {
            "deduplicated": False,
            "message_id": envelope.message_id,
            "correlation_id": envelope.correlation_id,
            "trace_id": envelope.trace_id or envelope.correlation_id,
            "target_thread_id": envelope.target_thread_id,
            "hop_count": envelope.hop_count,
            "call_chain": list(envelope.call_chain),
        }

    def _prepare_turn(self, envelope: IntercomEnvelope, scope: ConversationScope) -> tuple[str, IntercomRuntimeBinding]:
        text = str(envelope.payload["rendered_message"])
        work = envelope.payload.get("work_context", {})
        items = work.get("context_items", []) if isinstance(work, dict) else []
        if items:
            store = ContextItemStore(self._runtime_dir(scope))
            existing = {item.id for item in store.list()}
            imported = []
            for index, item in enumerate(items[:12]):
                clone_id = f"{envelope.message_id}-context-{index}"
                imported.append(clone_id)
                if clone_id not in existing:
                    store.append(
                        ContextItem(
                            id=clone_id,
                            kind=ContextKind.INHERITED.value,
                            origin=ContextOrigin.SYSTEM.value,
                            display_name=str(item["name"]),
                            trust_level=TrustLevel.UNTRUSTED.value,
                            extraction_status=ExtractionStatus.TRUNCATED.value,
                            redaction_status=RedactionStatus.REDACTED.value,
                            sanitized_preview=str(item["preview"]),
                            provenance={
                                "conversation_id": envelope.source_thread_id,
                                "original_context_id": item["id"],
                            },
                        ),
                        project_id=envelope.project_id,
                    )
            text = f"{text}\nContextItem copiados en el hilo destino: {', '.join(imported)}"
        return text, self.binding_for(
            envelope.target_thread_id,
            hop_count=envelope.hop_count,
            call_chain=envelope.call_chain,
            scope=scope,
        )

    def _finish_dispatch(
        self, envelope: IntercomEnvelope, target_scope: ConversationScope, result: IntercomTurnResult
    ) -> dict[str, Any]:
        success = result.status == protocol.TURN_OK
        pending = result.status == protocol.TURN_AWAITING_APPROVAL
        kind = "reply" if success else "status" if pending else "error"
        safe_reply = (
            "El hilo destino espera una aprobacion en su bandeja."
            if pending
            else redact_sensitive_text(result.reply or result.error, 4000)
        )
        reply_env, _ = self.bus.send_message(
            source_thread_id=envelope.target_thread_id,
            target_thread_id=envelope.source_thread_id,
            kind=kind,
            objective=str(envelope.payload.get("objective", "")),
            data=safe_reply,
            source_title=str(target_scope.title or envelope.target_thread_id),
            project_id=envelope.project_id,
            hop_count=envelope.hop_count,
            call_chain=envelope.call_chain,
            idempotency_key=f"result-{envelope.message_id}-{result.turn_id}",
            reply_to_id=envelope.message_id,
            correlation_id=envelope.correlation_id,
            trace_id=envelope.trace_id or envelope.correlation_id,
            parent_span_id=envelope.parent_span_id,
            error=result.error,
            retire_input=True,
            result_status=result.status,
            result_turn_id=result.turn_id,
        )
        return {
            **self._handoff_receipt(envelope),
            "status": result.status,
            "reply_message_id": reply_env.message_id,
            "reply": safe_reply,
            "active_conversation_id": self._active_conversation_id(),
        }

    def complete_intercom_approval(self, target_id: str, origin_turn_id: str, result: IntercomTurnResult) -> None:
        if self._bus_instance is None:
            return
        scope = self._scope_for(target_id)
        envelope = self.bus.awaiting_dispatch(target_id, str(scope.project_id or ""), origin_turn_id)
        if envelope is not None:
            self._finish_dispatch(envelope, scope, result)

    def _start_background(self, envelope: IntercomEnvelope, scope: ConversationScope) -> str:
        target_id = envelope.target_thread_id
        if self._pool.state_for(target_id) != protocol.RUNTIME_IDLE:
            return "delivered_to_inbox"
        try:
            session = self._session_for(target_id)
        except ConversationLeaseBusy:
            return "delivered_to_inbox_external_host"
        if not self.bus.set_dispatch_claim(target_id, envelope.message_id, claimed=True):
            return "delivered_to_inbox"
        try:
            self._apply_dispatch_model(envelope)
        except ConversationBusError as exc:
            if exc.code in {"thread_busy", "thread_external_lease"}:
                self.bus.set_dispatch_claim(target_id, envelope.message_id, claimed=False)
                return "delivered_to_inbox"
            self._finish_dispatch(envelope, scope, IntercomTurnResult("blocked", error=str(exc)))
            return "blocked"
        try:
            text, binding = self._prepare_turn(envelope, scope)
            turn_id = session.start_intercom_turn(
                text,
                intercom_binding=binding,
                mission_mode=envelope.mission_mode or None,
                on_result=lambda result: self._finish_dispatch(envelope, scope, result),
            )
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            self._finish_dispatch(envelope, scope, IntercomTurnResult(protocol.TURN_ERROR, error=type(exc).__name__))
            return "blocked"
        if turn_id is None:
            self.bus.set_dispatch_claim(target_id, envelope.message_id, claimed=False)
            return "delivered_to_inbox"
        return "scheduled"

    def _apply_dispatch_model(self, envelope: IntercomEnvelope) -> None:
        if not envelope.model_target_id and not envelope.reasoning_effort:
            return
        self.configure_from_binding(
            envelope.source_thread_id,
            thread_id=envelope.target_thread_id,
            model_target_id=envelope.model_target_id,
            reasoning_effort=envelope.reasoning_effort,
        )

    def dispatch_next_from_inbox(self, target_id: str) -> None:
        if self._bus_instance is None or self._lifecycle is None:
            return
        for envelope in self.bus.read_inbox(target_id, limit=200):
            if not envelope.trigger_turn or envelope.dispatch_claimed:
                continue
            if not self._lifecycle.contains(envelope.source_thread_id) or not self._lifecycle.contains(target_id):
                continue
            source = self._scope_for(envelope.source_thread_id)
            target = self._scope_for(target_id)
            if source.archived_at is not None or target.archived_at is not None:
                continue
            if source.project_id != envelope.project_id or target.project_id != envelope.project_id:
                continue
            if source.primary_working_directory != target.primary_working_directory:
                continue
            try:
                cap_child_permission(source.permission_mode, target.permission_mode)
            except ConversationBusError:
                continue
            state = self._start_background(envelope, target)
            if state != "blocked":
                return

    def dispatch_from_binding(
        self,
        source_conversation_id: str,
        *,
        hop_count: int = 0,
        call_chain: tuple[str, ...] = (),
        target_thread_id: str,
        objective: str,
        data: str = "",
        files_of_interest: Sequence[str] = (),
        idempotency_key: str = "",
        timeout_seconds: float = 30.0,
        wait: bool = True,
        trigger_turn: bool = True,
        mission_mode: str = "",
        kind: str = "handoff",
        subject: str = "",
        context_item_ids: Sequence[str] = (),
        job_id: str = "",
        staged_patch: Mapping[str, object] | None = None,
        model_target_id: str = "",
        reasoning_effort: str = "",
    ) -> dict[str, Any]:
        return self.dispatch_intercom_turn(
            source_conversation_id,
            target_thread_id,
            objective=objective,
            data=data,
            files_of_interest=files_of_interest,
            hop_count=hop_count,
            call_chain=call_chain,
            idempotency_key=idempotency_key,
            timeout_seconds=timeout_seconds,
            wait=wait,
            trigger_turn=trigger_turn,
            mission_mode=mission_mode,
            kind=kind,
            subject=subject,
            context_item_ids=context_item_ids,
            job_id=job_id,
            staged_patch=staged_patch,
            model_target_id=model_target_id,
            reasoning_effort=reasoning_effort,
        )

    def read_from_binding(
        self,
        caller_conversation_id: str,
        *,
        thread_id: str = "",
        include_processed: bool = False,
        mark_delivered: bool = True,
        only_unread: bool = False,
        limit: int = 10,
    ) -> dict[str, Any]:
        target_id = thread_id.strip() or caller_conversation_id
        caller = self._scope_for(caller_conversation_id)
        if self._lifecycle is None or not self._lifecycle.contains(target_id):
            raise ThreadNotFoundError(target_id)
        target = self._scope_for(target_id)
        if (
            not caller.project_id
            or target.project_id != caller.project_id
            or target.primary_working_directory != caller.primary_working_directory
        ):
            raise ThreadProjectIsolationError("No puedes leer la bandeja de un hilo ajeno al proyecto.")
        items = self.bus.read_inbox(
            target_id,
            mark_delivered=mark_delivered,
            include_processed=include_processed,
            only_unread=only_unread,
            limit=max(1, min(limit, 25)),
            project_id=caller.project_id,
        )
        history = self.bus.thread_history(target_id, caller.project_id, limit=limit)
        return {
            "thread_id": target_id,
            "count": len(items),
            "messages": [item.to_dict() for item in items],
            "intercom_history": [
                {
                    "kind": item.kind,
                    "source_thread_id": item.source_thread_id,
                    "target_thread_id": item.target_thread_id,
                    "created_at": item.created_at,
                    "summary": redact_sensitive_text(
                        str(item.payload.get("text") or item.payload.get("objective", "")), 300
                    ),
                }
                for item in history
            ],
            "title": target.title,
            "model_target_id": target.model_target_id,
            "reasoning_effort": target.reasoning_effort.value,
            "runtime_status": self._pool.state_for(target_id),
        }

    def list_from_binding(
        self, caller_conversation_id: str, *, include_archived: bool = False, status_filter: str = ""
    ) -> dict[str, Any]:
        scope = self._scope_for(caller_conversation_id)
        pid = str(scope.project_id or "").strip()
        threads = []
        if pid and self._lifecycle is not None:
            links = {link.thread_id: link for link in self.bus.list_links(project_id=pid)}
            unread = self.bus.unread_counts(pid)
            for summary in self._lifecycle.list_summaries(include_archived=include_archived):
                row = payload_from_contract(summary)
                if str(row.get("project_id") or "") != pid:
                    continue
                cid = str(row["conversation_id"])
                runtime_status = str(row.get("runtime_status", protocol.RUNTIME_IDLE))
                if status_filter and runtime_status != status_filter:
                    continue
                link = links.get(cid)
                threads.append(
                    {
                        **(link.to_dict() if link is not None else {}),
                        "thread_id": cid,
                        "conversation_id": cid,
                        "parent_conversation_id": link.parent_id if link else "",
                        "title": row.get("title", ""),
                        "permission_mode": row.get("permission_mode", ""),
                        "model_target_id": row.get("model_target_id", "auto"),
                        "reasoning_effort": row.get("reasoning_effort", ""),
                        "runtime_status": runtime_status,
                        "updated_at": row.get("updated_at", ""),
                        "unread_inbox_count": unread.get(cid, 0),
                    }
                )
        return {
            "conversation_id": caller_conversation_id,
            "project_id": pid,
            "threads": threads,
        }

    def configure_from_binding(
        self,
        caller_conversation_id: str,
        *,
        thread_id: str,
        status: str | None = None,
        permission_mode: str | None = None,
        model_target_id: str = "",
        reasoning_effort: str = "",
        title: str = "",
    ) -> dict[str, Any]:
        parent_scope = self._scope_for(caller_conversation_id)
        link = self.bus.get_link(thread_id)
        if link is None:
            raise ThreadNotFoundError(thread_id)
        if not parent_scope.project_id or link.project_id != parent_scope.project_id:
            raise ThreadProjectIsolationError()
        if model_target_id or reasoning_effort or title:
            if link.parent_id != caller_conversation_id:
                raise ConversationBusError(
                    "Solo el padre del hilo puede elegir su modelo o esfuerzo.", code="thread_settings_scope"
                )
            if status or permission_mode:
                raise ConversationBusError(
                    "Configura el modelo y el esfuerzo en una operacion separada de permisos o estado.",
                    code="thread_settings_conflict",
                )
            return self._configure_model(thread_id, model_target_id, reasoning_effort, link, title)
        if permission_mode and permission_mode.strip():
            cap_child_permission(parent_scope.permission_mode, permission_mode)
        updated = self.bus.configure_link(
            thread_id,
            status=status,
            permission_mode=permission_mode,
            parent_permission_mode=parent_scope.permission_mode,
        )
        if permission_mode and permission_mode.strip() and self._lifecycle is not None:
            catalog_obj = getattr(self._lifecycle, "_catalog", None)
            scope_store = getattr(catalog_obj, "scope_store", None)
            if scope_store is not None:
                mode_val = PermissionMode.parse(updated.permission_mode)
                scope_store.update(
                    thread_id,
                    lambda cur: cur.with_permission_mode(
                        mode_val,
                        warning_accepted=parent_scope.automatic_warning_accepted
                        if mode_val is PermissionMode.AUTOMATIC
                        else cur.automatic_warning_accepted,
                    ),
                )
        return {"link": updated.to_dict()}

    def _configure_model(
        self, thread_id: str, model_target_id: str, reasoning_effort: str, link: ThreadLinkMetadata, title: str = ""
    ) -> dict[str, Any]:
        if self._pool.state_for(thread_id) != protocol.RUNTIME_IDLE:
            raise ConversationBusError("El hilo destino esta ocupado.", code="thread_busy")
        scope = self._scope_for(thread_id)
        if scope.project_id != link.project_id or scope.archived_at is not None:
            raise ThreadProjectIsolationError()
        model_id = self._background_model(scope, model_target_id, inherit=False)[0] if model_target_id else None
        effort = self._parse_effort(reasoning_effort, scope) if reasoning_effort else None
        normalized_title = normalize_conversation_title(title)
        if title and not normalized_title:
            raise ConversationBusError("Titulo de hilo invalido.", code="invalid_thread_title")
        store = getattr(getattr(self._lifecycle, "_catalog", None), "scope_store", None)
        if store is None:
            raise ConversationBusError("El ambito del hilo no esta disponible.", code="lifecycle_unavailable")

        def apply(current: ConversationScope) -> ConversationScope:
            if current.project_id != scope.project_id:
                raise ThreadProjectIsolationError()
            if model_id is not None:
                current = current.with_model_target(model_id)
            if normalized_title:
                current = replace(current, title=normalized_title)
            return current.with_reasoning_effort(effort) if effort is not None else current

        updated: ConversationScope | None = None

        def update(_engine: object) -> None:
            nonlocal updated
            updated = store.update(thread_id, apply)

        try:
            session = self._session_for(thread_id)
        except ConversationLeaseBusy as exc:
            raise ConversationBusError("Otro proceso controla el hilo destino.", code="thread_external_lease") from exc
        if not session.sync_bindings_if_idle(update) or updated is None:
            raise ConversationBusError("El hilo destino esta ocupado.", code="thread_busy")
        self._emit(events.conversation_scope(thread_id, updated.to_dict()))
        self._emit_catalog()
        return {
            "link": {**link.to_dict(), "title": updated.title},
            "model_target_id": updated.model_target_id,
            "reasoning_effort": updated.reasoning_effort.value,
        }
