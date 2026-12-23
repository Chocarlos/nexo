"""Aprobacion duradera de una herramienta nativa bloqueada por ``ask`` en un turno chat (NEXO-sv7.1).

Antes, el bucle nativo fallaba cerrado ante una herramienta con efectos bloqueada por permisos,
pero no dejaba un pendiente aprobable: ni ``/approve``, ni el evento ``approval``, ni
``approval.list``. Ahora el turno registra la llamada bloqueada como una ``AgentAction`` del
``turn_job`` con su ``pending_action`` y el job queda en ``awaiting_approval``. Aprobar usa la
maquinaria existente (``ApprovalGate`` -> ``ApprovalGrant`` -> ``ActionExecutor``): se ejecuta
EXACTAMENTE la accion registrada, UNA vez, y el job termina sin invocar el decider generico.

Invariantes (fallar cerrado):

- Identidad: conversacion, job, accion, nombre, digest canonico de los argumentos saneados, huella
  del scope (modo de permisos y carpetas de trabajo) y del contenido de los archivos objetivo.
- Antes de cualquier efecto (``verify_before_execute``) se recomprueba la identidad: si cambio el
  scope, un archivo o la estructura del job, la solicitud se invalida y hace falta una decision
  humana nueva (el modelo debe volver a pedirla).
- Consumo unico: el ``ApprovalGrant`` y el marcador ``executing`` se persisten con la intencion
  ANTES del efecto; un corte ambiguo invalida el intento, incluso ante ``/resume``.
- Un reinicio no ejecuta nada: el pendiente sigue en ``job.artifacts`` y solo se ejecuta tras aprobar.
- Cero autoaprobacion: el job del turno no es autonomo, asi que ``can_auto_approve_action`` es falso.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

from nexo.agent_action_filesystem import REGISTRY_RUNTIME_ACTIONS, server_risk_for_action
from nexo.agent_action_filesystem import _confirmation_token as registry_confirmation_token
from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.approval_grants import (
    action_payload_digest,
    scrub_reserved_approval_fields,
    utc_now,
    validate_approval_grant,
)
from nexo.cancellation import OperationCancelled
from nexo.contracts import TaskRuntimeState
from nexo.execution_capabilities import current_capabilities
from nexo.jobs import AgentJob, JobStatus
from nexo.native_tool_state import BlockedNativeCall, capture_skill_snapshots
from nexo.redaction import redact_sensitive_text
from nexo.runtime.execution_approvals import approval_grant_for_action, consume_approval_grant
from nexo.runtime.execution_reconcile import persist_checkpoint
from nexo.runtime.license_slots import FOREGROUND_TURN_ARTIFACT
from nexo.skills.execution import enforcement_mode, scope_for_job
from nexo.skills.state import SkillStateStore

LOGGER = logging.getLogger(__name__)

NATIVE_APPROVAL_KEY = "native_tool_approval"
SCHEMA_VERSION = 1

_READ_ONLY = frozenset({"list_roots", "search_files", "read_file", "read_many_files", "list_dir"})
# Herramientas del registro con efectos: las unicas que pueden quedar pendientes de aprobacion.
MUTATING_NATIVE_ACTIONS = REGISTRY_RUNTIME_ACTIONS - _READ_ONLY


def supports(name: str) -> bool:
    return name in MUTATING_NATIVE_ACTIONS


def is_native_job(job: AgentJob) -> bool:
    return isinstance(job.artifacts.get(NATIVE_APPROVAL_KEY), dict)


def background_candidates(jobs: tuple[AgentJob, ...], job_id: str | None) -> list[AgentJob]:
    """El conductor no posee los turnos de primer plano; el host los selecciona por ID."""
    return (
        [job for job in jobs if job.job_id == job_id]
        if job_id is not None
        else [job for job in jobs if not job.artifacts.get(FOREGROUND_TURN_ARTIFACT)]
    )


# -- huellas -------------------------------------------------------------------------------------


def scope_digest(registry: Any) -> str:
    """Huella del scope de la conversacion: modo de permisos, carpetas de trabajo y red."""

    resolver = getattr(registry, "filesystem_scope_resolver", None)
    scope = getattr(resolver, "conversation_scope", None)
    if scope is None:
        return ""
    payload = {
        "conversation_id": str(scope.conversation_id),
        "permission_mode": str(getattr(scope.permission_mode, "value", scope.permission_mode)),
        "primary": str(scope.primary_working_directory or ""),
        "additional": sorted(str(item) for item in scope.additional_working_directories),
        "network": str(scope.network_access),
        "skill_policy": enforcement_mode(),
        "active_skill_id": str(getattr(registry, "active_skill_id", "") or ""),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _target_paths(action: AgentAction) -> tuple[str, ...]:
    args = action.args
    kind = action.action_type
    if kind in {
        "write_file",
        "apply_file_diff",
        "multi_edit_file",
        "delete_path",
        "add_working_directory",
        "open_as_project",
    }:
        return (str(args.get("path", "") or ""),)
    if kind == "move_path":
        return (str(args.get("source", "") or ""), str(args.get("destination", "") or ""))
    if kind == "rename_path":
        source = str(args.get("path", "") or "")
        new_name = str(args.get("new_name", "") or "")
        return (source, str(Path(source).with_name(new_name)) if source and new_name else "")
    return ()


def file_state(registry: Any, action: AgentAction) -> dict[str, str]:
    """Estado (contenido) de cada archivo objetivo; vacio si la accion no toca archivos."""

    resolver = getattr(registry, "filesystem_scope_resolver", None)
    state: dict[str, str] = {}
    for raw in _target_paths(action):
        if not raw:
            continue
        if resolver is None:
            state[raw] = "unresolved"
            continue
        try:
            path = Path(resolver.resolve(raw).canonical_path)
        except Exception:  # noqa: BLE001 - fuera de scope o ilegible: se registra como tal y se compara igual
            state[raw] = "unresolved"
            continue
        try:
            if path.is_file():
                state[str(path)] = "file:" + _sha256_file(path)
            elif path.is_dir():
                state[str(path)] = "dir"
            else:
                state[str(path)] = "missing"
        except OSError:
            state[str(path)] = "unreadable"
    return state


# -- registro del pendiente --------------------------------------------------------------------------


def _summary(action: AgentAction) -> str:
    args = action.args
    kind = action.action_type
    if kind == "apply_file_diff":
        text = f"Aplicar diff a {args.get('path', '')}"
    elif kind == "multi_edit_file":
        text = f"Aplicar edicion multiple a {args.get('path', '')}"
    elif kind == "write_file":
        text = f"Escribir {args.get('path', '')}"
    elif kind == "delete_path":
        text = f"Borrar {args.get('path', '')}"
    elif kind == "move_path":
        text = f"Mover {args.get('source', '')} a {args.get('destination', '')}"
    elif kind == "rename_path":
        text = f"Renombrar {args.get('path', '')} a {args.get('new_name', '')}"
    elif kind == "run_command":
        text = f"Ejecutar: {args.get('command', '')}"
    elif kind == "add_working_directory":
        text = f"Anadir carpeta de trabajo {args.get('path', '')}"
    elif kind == "open_as_project":
        text = f"Abrir como proyecto {args.get('path', '')}"
    else:
        text = f"Ejecutar {kind}"
    return redact_sensitive_text(text.strip(), 300)


def build_pending(
    call: BlockedNativeCall, registry: Any, *, conversation_id: str
) -> tuple[AgentAction, dict[str, Any]]:
    """Accion + artefactos del job para una llamada bloqueada; ``ValueError`` si no es aprobable."""

    if not supports(call.name):
        raise ValueError(f"La herramienta {call.name} no admite aprobacion diferida")
    capabilities = current_capabilities()
    if capabilities.read_only or call.read_only:
        # Un turno de solo lectura ni siquiera llega a pedir aprobacion: el registro lo deniega antes.
        raise ValueError("El turno es de solo lectura: la herramienta no puede aprobarse")
    scrubbed = scrub_reserved_approval_fields(call.arguments)
    args = {str(key): value for key, value in scrubbed.items()} if isinstance(scrubbed, dict) else {}
    action = AgentAction(
        action_type=call.name,
        args=args,
        requires_confirmation=True,
        status="awaiting_approval",
    )
    policy = "confirm_strict" if call.strict else "confirm"
    token = registry_confirmation_token(action) if call.strict else ""
    risk_class = server_risk_for_action(call.name) or action.risk_class
    summary = _summary(action)
    pending_action = {
        "action_id": action.action_id,
        "action_type": action.action_type,
        "summary": summary,
        "description": summary,
        "argv": [action.action_type],
        "requires_confirmation": True,
        "risk_class": risk_class,
        "confirmation_policy": policy,
        "confirmation_token": token,
        "no_auto_approval_reason": "herramienta nativa bloqueada por permisos: requiere decision humana",
    }
    capability_mode = call.capability_mode or capabilities.mode or "BUILD"
    marker = {
        "schema": SCHEMA_VERSION,
        "status": "pending",
        "action_id": action.action_id,
        "call_id": call.call_id,
        "tool": call.name,
        "args_digest": action_payload_digest(action_type=action.action_type, args=action.args),
        "scope_digest": scope_digest(registry),
        # El nombre termina en _hashes: el almacen de jobs conserva los digests de los campos estructurales.
        "file_hashes": file_state(registry, action),
        "conversation_id": conversation_id,
        "capability_mode": capability_mode,
        "confirmation_policy": policy,
        "skill_snapshots": [json.loads(raw) for raw in (call.skill_snapshots or capture_skill_snapshots())],
        "created_at": utc_now(),
    }
    # El job del turno hereda un perfil de mision inferido del objetivo (p. ej. EXPLORE), pero el bucle
    # nativo ejecuto la herramienta con las capacidades REALES del turno (escritura permitida). Se replica
    # esa capacidad para que el executor pueda ejecutar la accion aprobada; un turno de solo lectura no llega aqui.
    artifacts: dict[str, Any] = {
        "actions": [action.to_dict()],
        "pending_action": pending_action,
        NATIVE_APPROVAL_KEY: marker,
        "files": [value for value in _target_paths(action) if value],
        "mission_mode": capability_mode,
        "execution_read_only": False,
        "file_changes_enabled": True,
    }
    preview = redact_sensitive_text(call.preview, 20_000) if call.preview else ""
    if preview:
        artifacts["preview"] = preview
    return action, artifacts


def register_blocked_call(
    turn: Any,
    *,
    turn_job: Any,
    call: BlockedNativeCall,
    interpretation: Any,
    model_alias: str,
    message: str,
) -> str | None:
    """Deja la llamada bloqueada como pendiente aprobable del job del turno.

    Devuelve el texto de respuesta, o ``None`` si no se pudo registrar (la llamada se queda
    bloqueada como antes: falla cerrado y el caller conserva el aviso honesto).
    """

    runtime = getattr(turn, "agent_runtime", None)
    registry = getattr(turn, "tool_registry", None)
    if runtime is None or registry is None or not supports(call.name):
        return None
    conversation_id = str(
        getattr(
            getattr(getattr(registry, "filesystem_scope_resolver", None), "conversation_scope", None),
            "conversation_id",
            "",
        )
        or ""
    )
    try:
        action, extra = build_pending(call, registry, conversation_id=conversation_id)
    except ValueError:
        return None
    marker = extra[NATIVE_APPROVAL_KEY]
    marker["job_id"] = turn_job.job_id
    marker["identity_digest"] = _identity_digest(marker)
    summary = _summary(action)
    response = (
        f"Una herramienta requiere tu aprobacion antes de ejecutarse.\n\n{summary}\n\n"
        f"Usa /approve {turn_job.job_id} para ejecutarla una sola vez o /deny para descartarla."
    )
    task_state = TaskRuntimeState(
        status="blocked",
        current_step="tool_approval",
        loop_iteration=0,
        completed_steps=("interpret", "plan", "gather"),
        dynamic_context=(
            "El ciclo de herramientas quedo esperando tu aprobacion.",
            f"Perfil seleccionado: {model_alias}",
            f"Herramienta: {action.action_type}",
        ),
    )
    turn.last_task_state = task_state
    turn.last_model_alias_used = model_alias
    turn.model_notice = response
    # El job del turno retiene un lock de LECTURA (creado con el perfil inferido): no sirve de fence para la
    # escritura aprobada y bloquearia a otros jobs mientras espera. Se libera; la escritura se protege con la
    # huella del contenido y con la comprobacion de write-locks ajenos del propio servicio de mutacion.
    try:
        runtime._release_workspace_locks(runtime.job_store.get(turn_job.job_id))
    except Exception:  # noqa: BLE001 - si no se libera, la ejecucion posterior falla cerrada por falta de fence
        LOGGER.warning("No se pudo liberar el lock de lectura del job %s", turn_job.job_id, exc_info=True)
    artifacts = {
        "workspace_lock_result": None,
        "waiting_for_lock": False,
        "workflow_nodes": ["router", "interpret", "plan", "gather", "tool_approval"],
        "model_alias": model_alias,
        # Se conservan los marcadores del bloqueo anterior: los consumidores (nexo exec) los leen.
        "tool_loop_error": message,
        "tool_loop_error_type": "NativeToolApprovalRequired",
        "pipeline_kind": getattr(interpretation, "kind", ""),
        "validation_status": "BLOCKED",
        "validation_issues": [message],
        **extra,
    }
    runtime.attach_cycle_result(
        turn_job.job_id,
        plan=None,
        pending_patch=None,
        task_state=task_state.to_dict(),
        artifacts=artifacts,
        # Sin affected_paths: el turno nunca tomo un fence de workspace (igual que la llamada original) y el
        # executor exigiria uno para el job (workspace_lock_fence_required). Los archivos van en artifacts["files"].
        affected_paths=(),
        final_result=response[:1200],
        awaiting_approval=True,
        blocked=False,
        failed=False,
    )
    turn.session.save()
    return response


# -- ejecucion y cierre ------------------------------------------------------------------------------


def _identity_digest(marker: dict[str, Any]) -> str:
    fields = (
        "job_id",
        "conversation_id",
        "call_id",
        "action_id",
        "tool",
        "args_digest",
        "scope_digest",
        "file_hashes",
        "capability_mode",
        "confirmation_policy",
        "skill_snapshots",
    )
    return hashlib.sha256(json.dumps({key: marker.get(key) for key in fields}, sort_keys=True).encode()).hexdigest()


def _skill_error(job: AgentJob, registry: Any, marker: dict[str, Any], name: str) -> str:
    root = registry.project_context.profile.root_path
    try:
        scopes = tuple(scope_for_job(replace(job, artifacts=raw), registry, root) for raw in marker["skill_snapshots"])
        if any(scope.invalid_reason for scope in scopes):
            return "Una Skill cambio desde la solicitud"
        if any(
            not SkillStateStore(scope.root).enabled(record.manifest.skill_id, source=record.source)
            for scope in scopes
            for record in scope.records
        ):
            return "Una Skill fue desactivada desde la solicitud"
        return ""
    except (KeyError, TypeError, ValueError, OSError):
        return "El snapshot de Skills no es valido"


def verify_before_execute(job: AgentJob, action: AgentAction, registry: Any) -> str:
    """Motivo del rechazo si la solicitud ya no es la aprobada; ``""`` si todo coincide o no aplica."""

    marker = job.artifacts.get(NATIVE_APPROVAL_KEY)
    if not isinstance(marker, dict):
        return ""
    raw_actions = job.artifacts.get("actions")
    if not isinstance(raw_actions, list) or len(raw_actions) != 1:
        return "La estructura de la solicitud nativa cambio"
    if marker.get("schema") != SCHEMA_VERSION or marker.get("job_id") != job.job_id or not marker.get("call_id"):
        return "La identidad del intento nativo cambio"
    if marker.get("identity_digest") != _identity_digest(marker):
        return "La identidad del intento nativo cambio"
    if marker.get("status") != "pending":
        return f"La solicitud nativa ya no esta pendiente (estado: {marker.get('status')})"
    if action.action_id != marker.get("action_id") or action.action_type != marker.get("tool"):
        return "La accion a ejecutar no es la aprobada"
    if action_payload_digest(action_type=action.action_type, args=action.args) != marker.get("args_digest"):
        return "Los argumentos de la solicitud cambiaron"
    if scope_digest(registry) != marker.get("scope_digest"):
        return "El scope o el modo de permisos cambio desde la solicitud"
    if file_state(registry, action) != marker.get("file_hashes"):
        return "Un archivo objetivo cambio desde la solicitud"
    capabilities = current_capabilities()
    if capabilities.read_only or capabilities.mode != marker.get("capability_mode"):
        return "Las capacidades del intento nativo cambiaron"
    skill_error = _skill_error(job, registry, marker, action.action_type)
    if skill_error:
        return skill_error
    valid, reason = validate_approval_grant(
        approval_grant_for_action(job, action),
        job_id=job.job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class=server_risk_for_action(action.action_type) or action.risk_class,
        confirmation_policy=str(marker.get("confirmation_policy", "confirm")),
        confirmation_token=registry_confirmation_token(action)
        if marker.get("confirmation_policy") == "confirm_strict"
        else "",
    )
    if not valid:
        return f"La aprobacion nativa no es valida: {reason}"
    return ""


def invalidate(job: AgentJob, reason: str) -> AgentJob:
    """Invalida la solicitud: la accion queda bloqueada y se retiran sus grants y el pendiente."""

    artifacts = dict(job.artifacts)
    marker = dict(artifacts.get(NATIVE_APPROVAL_KEY) or {})
    action_id = str(marker.get("action_id", ""))
    marker.update(status="invalidated", reason=reason[:300], invalidated_at=utc_now())
    artifacts[NATIVE_APPROVAL_KEY] = marker
    raw_actions = artifacts.get("actions")
    if isinstance(raw_actions, list):
        artifacts["actions"] = [
            {
                **item,
                "status": "blocked",
                "result": {
                    **(dict(item["result"]) if isinstance(item.get("result"), dict) else {}),
                    "error": "native_tool_approval_invalidated",
                    "reason": reason[:300],
                },
            }
            if isinstance(item, dict) and item.get("action_id") == action_id
            else item
            for item in raw_actions
        ]
    raw_grants = artifacts.get("approval_grants")
    if isinstance(raw_grants, list):
        artifacts["approval_grants"] = [
            item for item in raw_grants if not (isinstance(item, dict) and item.get("action_id") == action_id)
        ]
    artifacts.pop("pending_action", None)
    return job.with_runtime_payload(artifacts=artifacts, final_result=f"Solicitud invalidada: {reason}"[:1200])


def execution_intent(job: AgentJob, action: AgentAction) -> AgentJob:
    """Reserva durable del intento; el grant local solo sirve a la invocacion en curso."""
    if not is_native_job(job):
        return job
    job = consume_approval_grant(job, action)
    artifacts = dict(job.artifacts)
    marker = dict(artifacts[NATIVE_APPROVAL_KEY])
    marker.update(status="executing", started_at=utc_now())
    artifacts[NATIVE_APPROVAL_KEY] = marker
    return job.with_runtime_payload(artifacts=artifacts)


def invalidate_ambiguous(job: AgentJob, reason: str) -> AgentJob:
    """La recuperacion nativa puede reconciliar, pero nunca repetir un efecto ambiguo."""
    return invalidate(job, reason) if is_native_job(job) else job


def finish_result(executor: Any, job: AgentJob, result: Any) -> AgentJob:
    """Cierra tanto el exito como el fallo nativo sin pasar por el decider generico."""
    if result.action.status in {"blocked", "failed"} or (result.blocked_reason and not result.completed):
        return executor._block_or_fail_action_result(invalidate(job, result.message), result)
    if not persist_checkpoint(executor.checkpoint_sink, job):
        raise OperationCancelled
    return finish(job, result)


def finish_checkpoint(executor: Any, job: AgentJob, memory: Any) -> AgentJob:
    """Un outcome nativo durable se cierra sin abrir una continuacion generica."""
    if not is_native_job(job):
        return executor._decide_or_evaluate(job, memory)
    raw = job.artifacts.get("actions")
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict) and raw[0].get("status") == "completed":
        action = AgentAction.from_dict(raw[0])
        return finish(job, ActionExecutionResult(action, "Herramienta reconciliada desde el outcome durable."))
    return executor._transition(
        invalidate(job, "El intento nativo no tiene una accion pendiente valida"),
        JobStatus.BLOCKED.value,
        "native_tool_attempt_invalid",
    )


def require_fresh_attempt(job: AgentJob) -> None:
    """Una reanudacion generica no puede reabrir una decision nativa ya utilizada."""
    marker = job.artifacts.get(NATIVE_APPROVAL_KEY)
    if isinstance(marker, dict) and marker.get("status") != "pending":
        raise ValueError("El intento nativo ya fue utilizado o invalidado; crea una nueva solicitud y apruebala.")


def mark_rejected(artifacts: dict[str, Any], reason: str) -> None:
    """Rechazo humano: la solicitud no vuelve a poder ejecutarse."""

    marker = artifacts.get(NATIVE_APPROVAL_KEY)
    if not isinstance(marker, dict):
        return
    artifacts[NATIVE_APPROVAL_KEY] = {**marker, "status": "rejected", "reason": reason[:300], "rejected_at": utc_now()}
    action_id = str(marker.get("action_id", ""))
    raw_actions = artifacts.get("actions")
    if isinstance(raw_actions, list):
        artifacts["actions"] = [
            {**item, "status": "blocked", "result": {"error": "native_tool_approval_rejected"}}
            if isinstance(item, dict) and item.get("action_id") == action_id
            else item
            for item in raw_actions
        ]
    raw_grants = artifacts.get("approval_grants")
    if isinstance(raw_grants, list):
        artifacts["approval_grants"] = [
            item for item in raw_grants if not (isinstance(item, dict) and item.get("action_id") == action_id)
        ]


def finish(job: AgentJob, result: Any) -> AgentJob:
    """Cierra el job tras ejecutar la unica accion aprobada, sin invocar al decider generico."""

    artifacts = dict(job.artifacts)
    marker = dict(artifacts.get(NATIVE_APPROVAL_KEY) or {})
    marker.update(status="consumed", outcome="ok", consumed_at=utc_now())
    artifacts[NATIVE_APPROVAL_KEY] = marker
    text = redact_sensitive_text(str(getattr(result, "message", "") or "Herramienta ejecutada."), 1200)
    current = job.with_runtime_payload(artifacts=artifacts, final_result=text)
    if current.status == JobStatus.RUNNING.value:
        current = current.transition_to(JobStatus.VALIDATING.value, reason="herramienta nativa aprobada ejecutada")
    return current.transition_to(JobStatus.COMPLETED.value, reason="herramienta nativa aprobada ejecutada")


def run_after_approval(runtime: Any, job: AgentJob) -> AgentJob:
    """Tras aprobar, ejecuta el unico paso pendiente: el host decide cuando, no el modelo."""

    marker = job.artifacts.get(NATIVE_APPROVAL_KEY)
    if not isinstance(marker, dict) or marker.get("status") != "pending" or job.status != JobStatus.RUNNING.value:
        return job
    executed = runtime.run_next(job_id=job.job_id)
    return executed or runtime.job_store.get(job.job_id)
