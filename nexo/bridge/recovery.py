"""Recovery decisions for checkpoints owned by the bridge conversation lease."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext
from nexo.bridge.session_views import scope_event
from nexo.cancellation import OperationCancelled, cancellation_scope, raise_if_cancelled
from nexo.conversation_scope import ConversationScope
from nexo.jobs import AgentJob
from nexo.runtime.interruption import has_interrupted_checkpoint, recover_interrupted_job
from nexo.storage import atomic_write_json

if TYPE_CHECKING:
    from nexo.bridge.session import BridgeSession

_OFFER_PREFIX = "recovery:checkpoint:"
_BINDING = "interrupted_recovery_binding"
_SETTLED = frozenset({"completed", "failed", "cancelled", "blocked", "awaiting_approval", "awaiting_user_decision"})
_MAX_FILES = 128
_MAX_BYTES = 64 * 1024 * 1024


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _scope_digest(scope: ConversationScope) -> str:
    payload = scope.to_dict()
    for field in ("interrupted_job_id", "updated_at"):
        payload.pop(field, None)
    return _digest(payload)


def _same_scope(current: ConversationScope, offered: ConversationScope) -> bool:
    return current.interrupted_job_id == offered.interrupted_job_id and _scope_digest(current) == _scope_digest(offered)


def _paths(job: AgentJob) -> set[str]:
    paths = set(job.affected_paths)

    def add(value: object) -> None:
        if isinstance(value, str) and value:
            paths.add(value)

    def changes(value: object) -> None:
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, dict):
                    add(item.get("path"))
                    add(item.get("new_path"))

    pending = job.pending_patch or {}
    changes(pending.get("changes"))
    files = job.artifacts.get("files")
    if isinstance(files, (list, tuple)):
        for value in files:
            add(value)
    for action in job.artifacts.get("actions", []):
        if not isinstance(action, dict) or not isinstance(args := action.get("args", {}), dict):
            raise ValueError("Accion del checkpoint invalida")
        for field in ("path", "source", "destination"):
            add(args.get(field))
        if isinstance(args.get("paths"), (list, tuple)):
            for value in args["paths"]:
                add(value)
        changes(args.get("changes"))
        if isinstance(args.get("pending_patch"), dict):
            changes(args["pending_patch"].get("changes"))
        if action.get("action_type") == "rename_path" and args.get("path") and args.get("new_name"):
            add(str(Path(args["path"]).with_name(args["new_name"])))
        if action.get("action_type") in {"apply_patch", "repair_patch", "rollback_patch"} and (
            args.get("response_text") or args.get("modifications")
        ):
            raise ValueError("El checkpoint contiene un patch sin objetivos estructurados")
    return paths


def _file_digest(engine: Any, paths: list[str]) -> str:
    resolver = engine.tool_registry.filesystem_scope_resolver
    state: list[tuple[str, str]] = []
    remaining = _MAX_BYTES
    if len(paths) > _MAX_FILES:
        raise ValueError("Demasiados archivos para verificar el checkpoint")
    for raw_path in paths:
        raise_if_cancelled()
        target = resolver.resolve(raw_path)
        if target.is_external or target.traversed_link:
            raise ValueError("Ruta del checkpoint fuera del scope seguro")
        path = target.canonical_path
        if not path.exists():
            state.append((str(path), "missing"))
            continue
        if not path.is_file() or path.stat().st_size > remaining:
            raise ValueError("Archivo del checkpoint no verificable")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            resolver.revalidate(target)
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                raise_if_cancelled()
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError("Archivos del checkpoint exceden el limite")
                digest.update(block)
        resolver.revalidate(target)
        state.append((str(path), digest.hexdigest()))
    return _digest(state)


def bind_checkpoint(engine: Any, job: object) -> None:
    """Capture a baseline once. An incomplete capture leaves a discard-only checkpoint."""

    if not isinstance(job, AgentJob):
        return
    runtime = engine.agent_runtime
    store = getattr(engine, "conversation_scope_store", None)
    if store is None:
        return
    with runtime._mutation_lock:
        current = runtime.get_job(job.job_id)
        if current != job or not has_interrupted_checkpoint(current) or _BINDING in current.artifacts:
            return
        scope = store.load(engine.conversation_scope.conversation_id)
        try:
            paths = sorted(_paths(current))
            binding = {
                "scope_digest": _scope_digest(scope),
                "paths": paths,
                "files_digest": _file_digest(engine, paths),
            }
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            return
        runtime.job_store.save(current.with_runtime_payload(artifacts={_BINDING: binding}))


def _job(engine: Any, job_id: str) -> AgentJob | None:
    try:
        job = engine.agent_runtime.get_job(job_id)
    except (FileNotFoundError, KeyError, ValueError):
        return None
    return job if isinstance(job, AgentJob) and job.job_id == job_id else None


def _has_ambiguous_effect(job: AgentJob) -> bool:
    return job.artifacts.get("interrupted_effect_ambiguous") is True or any(
        isinstance(action, dict)
        and isinstance(action.get("result"), dict)
        and action["result"].get("effect_ambiguous") is True
        for action in job.artifacts.get("actions", [])
    )


def _can_resume(engine: Any, scope: ConversationScope, job: AgentJob | None) -> bool:
    if job is None or _has_ambiguous_effect(job):
        return False
    binding = job.artifacts.get(_BINDING)
    if (
        not has_interrupted_checkpoint(job)
        or not isinstance(binding, dict)
        or binding.get("scope_digest") != _scope_digest(scope)
    ):
        return False
    paths = binding.get("paths")
    if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
        return False
    try:
        return _file_digest(engine, paths) == binding.get("files_digest")
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return False


def _offer(session: BridgeSession) -> tuple[ConversationScope, AgentJob | None, str, bool] | None:
    engine = session.engine
    store = getattr(engine, "conversation_scope_store", None)
    if store is None:
        return None
    scope = store.load(session.conversation_id)
    if not scope.interrupted_job_id:
        return None
    job = _job(engine, scope.interrupted_job_id)
    resumable = _can_resume(engine, scope, job)
    revision = _digest([_scope_digest(scope), scope.interrupted_job_id, job.to_dict() if job is not None else None])[
        :32
    ]
    mode = "choose" if resumable else "discard"
    return scope, job, f"{_OFFER_PREFIX}{mode}:{revision}", resumable


def emit_offer(session: BridgeSession) -> None:
    """Called by the in-process host after its leased session is open."""

    with session._lock:
        if session._closed or session._active_operation_id or session._binding_update:
            return
        offer = _offer(session)
        if offer is None:
            session._interrupted_offer_id = ""
            return
        scope, _, offer_id, _ = offer
        session._interrupted_offer_id = offer_id
    session._emit(
        events.runtime_status(scope.conversation_id, protocol.RUNTIME_INTERRUPTED, operation_id=offer_id, recovery=True)
    )
    session._emit(
        events.activity(
            scope.conversation_id,
            "recovery",
            {"status": protocol.RUNTIME_INTERRUPTED, "job_id": scope.interrupted_job_id},
        )
    )


def _restore_scope(engine: Any, scope: ConversationScope) -> None:
    engine.conversation_scope = scope
    resolver = getattr(engine.tool_registry, "filesystem_scope_resolver", None)
    if resolver is not None:
        resolver.conversation_scope = scope


def _clear_marker(engine: Any, scope: ConversationScope) -> None:
    def clear(current: ConversationScope) -> ConversationScope:
        if not _same_scope(current, scope):
            raise ValueError("El scope del checkpoint cambio")
        return replace(current, interrupted_job_id=None)

    updated = engine.conversation_scope_store.update(scope.conversation_id, clear)
    _restore_scope(engine, updated)


def _discard(engine: Any, scope: ConversationScope, job: AgentJob | None) -> None:
    runtime = engine.agent_runtime
    job_id = scope.interrupted_job_id
    if job is not None and job.status not in {"completed", "failed", "cancelled"}:
        runtime.cancel_job(job_id)
    store = engine.conversation_scope_store
    # Leave room for the atomic-write suffix on Windows.
    receipt = store.conversation_dir(scope.conversation_id) / f"interrupted-discard-{_digest(job_id)[:24]}.json"
    atomic_write_json(receipt, {"job_id": job_id, "decision": "discard"})
    _clear_marker(engine, scope)


def _apply_decision(
    session: BridgeSession, offer_id: str, decision: str, cancel_event: threading.Event
) -> tuple[str, str]:
    engine = session.engine
    runtime = engine.agent_runtime
    with runtime._mutation_lock, cancellation_scope(cancel_event):
        offer = _offer(session)
        if offer is None or offer[2] != offer_id:
            raise ValueError("La oferta de recuperacion ya no es valida")
        scope, job, _, resumable = offer
        job_id = scope.interrupted_job_id
        if not job_id:
            raise ValueError("No hay trabajo interrumpido")
        with session._lock:
            if session._tool_approvals or (
                session._pending_approval_turn_id and session._pending_approval_job_id != job_id
            ):
                raise ValueError("Resuelve primero la aprobacion de la conversacion")
        _restore_scope(engine, scope)
        if decision == "discard":
            if not session._commit_side_effect(cancel_event, offer_id):
                raise OperationCancelled
            _discard(engine, scope, job)
            with session._lock:
                if session._pending_approval_job_id == job_id:
                    session._pending_approval_turn_id = ""
                    session._pending_approval_job_id = ""
                    session._pending_approval_fingerprint = ""
            return "discarded", job_id
        if not resumable or job is None:
            raise ValueError("El checkpoint solo admite descarte")

        def verify_scope() -> None:
            if not _same_scope(engine.conversation_scope_store.load(scope.conversation_id), scope):
                raise ValueError("El scope del checkpoint cambio")

        state, stable = recover_interrupted_job(
            runtime, job.job_id, cancel_event=cancel_event, before_step=verify_scope, retain_checkpoint=True
        )
        raise_if_cancelled()
        current = runtime.get_job(job.job_id)
        if _has_ambiguous_effect(current):
            runtime.job_store.save(current.with_runtime_payload(artifacts={"interrupted_effect_ambiguous": True}))
            raise ValueError("El efecto ambiguo sigue bloqueado y requiere decision humana")
        if not stable or state not in _SETTLED:
            return "interrupted", job.job_id
        if not session._commit_side_effect(cancel_event, offer_id):
            raise OperationCancelled
        if state == "awaiting_approval" and not session._restore_pending_approval(job_id=job.job_id):
            raise ValueError("No se pudo restaurar la aprobacion durable del checkpoint")
        artifacts = dict(current.artifacts)
        artifacts.pop("interrupted_checkpoint", None)
        artifacts.pop(_BINDING, None)
        if artifacts != current.artifacts:
            runtime.job_store.save(replace(current, artifacts=artifacts))
        _clear_marker(engine, scope)
        return state, job.job_id


def _run_decision(
    session: BridgeSession, context: RequestContext, offer_id: str, decision: str, cancel_event: threading.Event
) -> None:
    runtime_status = protocol.RUNTIME_INTERRUPTED
    terminal_events: tuple[dict[str, Any], ...] = ()
    try:
        state, job_id = _apply_decision(session, offer_id, decision, cancel_event)
        if state != "interrupted":
            session._interrupted_offer_id = ""
            runtime_status = protocol.RUNTIME_FAILED if state == "failed" else protocol.RUNTIME_IDLE
            if state == "awaiting_approval":
                runtime_status = protocol.RUNTIME_AWAITING_APPROVAL
            terminal_events = (
                scope_event(session.engine, session.conversation_id),
                events.activity(session.conversation_id, "recovery", {"status": state, "job_id": job_id}),
            )
    except OperationCancelled:
        pass  # La solicitud de cancelacion no retira el marcador.
    except ValueError as exc:
        terminal_events = (
            events.error(
                str(exc), conversation_id=session.conversation_id, request_id=context.request_id, operation_id=offer_id
            ),
        )
    except Exception as exc:  # noqa: BLE001 - la operacion siempre libera el pool
        terminal_events = (
            events.error(
                f"Recuperacion: {type(exc).__name__}",
                conversation_id=session.conversation_id,
                request_id=context.request_id,
                operation_id=offer_id,
            ),
        )
    finally:
        session._finish_worker(runtime_status, turn_events=terminal_events)
    if runtime_status == protocol.RUNTIME_INTERRUPTED and not session._closed:
        emit_offer(session)


def handle_decision(context: RequestContext, request: Mapping[str, Any]) -> None:
    if set(request) - {"type", "id", "conversation_id", "operation_id", "decision"}:
        raise ValueError("Campos de recuperacion no admitidos")
    offer_id = request.get("operation_id")
    decision = request.get("decision")
    if not isinstance(offer_id, str) or not offer_id.startswith(_OFFER_PREFIX):
        raise ValueError("Oferta de recuperacion invalida")
    protocol.validate_operation_id(offer_id)
    if not isinstance(decision, str) or decision not in {"resume", "discard"}:
        raise ValueError("Decision de recuperacion invalida")
    session = context.session()
    if offer_id != session._interrupted_offer_id:
        raise ValueError("La conversacion no tiene esa oferta de recuperacion")

    def launch(cancel_event: threading.Event) -> None:
        worker = threading.Thread(
            target=_run_decision,
            args=(session, context, offer_id, decision, cancel_event),
            name=f"nexo-bridge-{context.conversation_id}-recovery",
            daemon=True,
        )
        with session._lock:
            if session._closed:
                raise ValueError("La conversacion esta cerrada")
            session._worker = worker
            worker.start()

    session._schedule_operation(context.request_id, offer_id, launch)
