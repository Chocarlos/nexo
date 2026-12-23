"""Constructores tipados de eventos del bridge (bridge -> renderer).

Centraliza la FORMA de cada evento para mantener honesto el drift test contra
``docs/contracts/desktop-bridge.md`` y ``desktop/src/shared/protocol.ts``.

Regla de redaccion (consistente con CLI/TUI):
- ``error`` y ``log`` pasan por ``redact_sensitive_text`` -> nunca filtran secretos.
- ``token`` y ``message`` NO se redactan: son contenido del propio modelo, igual
  que los formateadores locales, que no deben redactar el
  cuerpo generado por el modelo.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

import nexo.bridge.protocol as protocol
from nexo.redaction import redact_payload_tree, redact_sensitive_text
from nexo.turn_history import safe_turn_trace

_REDACT_MAX = 2000
# read_file entrega al editor del Desktop el contenido de un archivo ya
# autorizado: redactarlo lo corromperia al guardarlo despues con write_file
# (placeholders en lugar de hashes/tokens reales del propio archivo).
_VERBATIM_OUTPUT_TOOLS = frozenset({"read_file"})
# Campos de control del contrato tool.result: el renderer los devuelve tal cual
# en el segundo paso de aprobacion (approval_id/token) y no son datos de usuario.
_TOOL_RESULT_CONTROL_KEYS = frozenset(
    {"status", "requires_approval", "approval_id", "confirmation_policy", "confirm_strict", "confirmation_token"}
)
_ATTACHMENT_NAME_MAX = 255
_ATTACHMENT_SOURCES = frozenset({"picker", "drop", "clipboard"})
_MAX_SAFE_INTEGER = (1 << 53) - 1
_MIME_TYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$")
_EXTRACTION_STATUS_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CREATED_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")


def _for_conversation(conversation_id: str, event: dict[str, Any]) -> dict[str, Any]:
    # Sobrescribe siempre: un payload interno nunca puede forjar otra conversacion.
    event["conversation_id"] = protocol.validate_conversation_id(conversation_id)
    return event


def ready(capabilities: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": protocol.EVT_READY,
        "contract": protocol.CONTRACT_NAME,
        "protocol": protocol.PROTOCOL_VERSION,
        "capabilities": capabilities,
    }


def ack(
    request_id: Any = None,
    *,
    conversation_id: str | None = None,
    operation_id: str = "",
) -> dict[str, Any]:
    event: dict[str, Any] = {"type": protocol.EVT_ACK}
    if request_id is not None:
        event["id"] = request_id
    if operation_id:
        event["operation_id"] = operation_id
    return _for_conversation(conversation_id, event) if conversation_id is not None else event


def busy(request_id: Any = None, conversation_id: str = "") -> dict[str, Any]:
    event: dict[str, Any] = {"type": protocol.EVT_BUSY}
    if request_id is not None:
        event["id"] = request_id
    return _for_conversation(conversation_id, event) if conversation_id else event


def turn_start(conversation_id: str, turn_id: str) -> dict[str, Any]:
    return _for_conversation(conversation_id, {"type": protocol.EVT_TURN_START, "turn_id": turn_id})


def phase(conversation_id: str, turn_id: str, stage: str, message: str, iteration: int = 0) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_PHASE,
            "turn_id": turn_id,
            "stage": stage,
            "message": message,
            "iteration": iteration,
        },
    )


def draft_reset(conversation_id: str, turn_id: str, draft_seq: int) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_DRAFT_RESET, "turn_id": turn_id, "draft_seq": draft_seq},
    )


def token(conversation_id: str, turn_id: str, draft_seq: int, text: str) -> dict[str, Any]:
    # No se redacta: contenido del propio modelo (igual que CLI/TUI).
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_TOKEN, "turn_id": turn_id, "draft_seq": draft_seq, "text": text},
    )


def approval(
    conversation_id: str,
    turn_id: str,
    kind: str,
    *,
    confirm_strict: bool,
    confirmation_token: str = "",
    summary: str = "",
    job_id: str | None = None,
    files: Iterable[str] | None = None,
    diff: str | None = None,
    egress: dict[str, Any] | None = None,
    risk_level: str | None = None,
    risk_class: str = "",
    risk_reason: str = "",
) -> dict[str, Any]:
    """Evento de aprobacion pendiente.

    Cuando ``confirm_strict`` es True se incluye ``confirmation_token`` SOLO como
    hint de display: el humano debe RETECLEARLO en la UI (misma friccion que el
    ``ApprovalStrictModal`` de la TUI, que muestra el token y exige teclearlo).
    El bridge nunca lo auto-rellena; el request ``approve`` lleva lo que teclee
    el humano.
    """

    if kind not in protocol.APPROVAL_KINDS:
        raise ValueError("approval.kind invalido")
    event: dict[str, Any] = {
        "type": protocol.EVT_APPROVAL,
        "turn_id": turn_id,
        "kind": kind,
        "confirm_strict": bool(confirm_strict),
        "summary": summary,
    }
    if confirm_strict and confirmation_token:
        event["confirmation_token"] = confirmation_token
    if job_id:
        event["job_id"] = job_id
    if files:
        event["files"] = list(files)
    if diff:
        event["diff"] = diff
    if egress:
        event["egress"] = dict(egress)
    if risk_level in {"low", "medium", "high"}:
        event.update(risk_level=risk_level, risk_class=risk_class, risk_reason=risk_reason)
    return _for_conversation(conversation_id, event)


def message(conversation_id: str, turn_id: str, text: str) -> dict[str, Any]:
    # No se redacta: es el mensaje autoritativo del modelo (valor de retorno de
    # engine.process), consistente con CLI/TUI.
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_MESSAGE, "turn_id": turn_id, "text": text},
    )


def turn_end(conversation_id: str, turn_id: str, status: str) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_TURN_END, "turn_id": turn_id, "status": status},
    )


def turn_outcome(conversation_id: str, turn_id: str, outcome: str, recovery_actions: tuple[str, ...]) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_TURN_OUTCOME,
            "turn_id": turn_id,
            "outcome": outcome,
            "recovery_actions": list(recovery_actions),
        },
    )


def error(
    message_text: str,
    *,
    conversation_id: str | None = None,
    turn_id: str | None = None,
    request_id: Any = None,
    operation_id: str = "",
    code: str = "",
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": protocol.EVT_ERROR,
        "message": redact_sensitive_text(message_text, _REDACT_MAX),
    }
    if turn_id is not None:
        event["turn_id"] = turn_id
    if request_id is not None:
        event["id"] = request_id
    if operation_id:
        event["operation_id"] = operation_id
    if code:
        event["code"] = code
    return _for_conversation(conversation_id, event) if conversation_id is not None else event


def status_event(conversation_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    return _for_conversation(conversation_id, {"type": protocol.EVT_STATUS, "snapshot": snapshot})


def conversation_scope(conversation_id: str, scope: dict[str, Any]) -> dict[str, Any]:
    payload = dict(scope)
    payload["conversation_id"] = protocol.validate_conversation_id(conversation_id)
    return _for_conversation(conversation_id, {"type": protocol.EVT_CONVERSATION_SCOPE, "scope": payload})


def conversation_history(conversation_id: str, messages: Iterable[dict[str, Any]]) -> dict[str, Any]:
    history: list[dict[str, Any]] = []
    for message in messages:
        role = str(message.get("role", ""))
        if role not in {"user", "assistant"}:
            continue
        item: dict[str, Any] = {"role": role, "content": str(message.get("content", ""))}
        refs = _safe_history_attachment_refs(conversation_id, message.get("attachment_refs"))
        if refs:
            item["attachment_refs"] = refs
        if role == "assistant" and (trace := safe_turn_trace(message.get("turn_trace"))) is not None:
            item["turn_trace"] = trace
        history.append(item)
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_CONVERSATION_HISTORY, "messages": history},
    )


def _safe_history_attachment_refs(conversation_id: str, value: object) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        return []
    refs: list[dict[str, Any]] = []
    for raw_ref in value:
        safe = safe_attachment_ref(raw_ref, conversation_id=conversation_id)
        if safe is not None:
            refs.append(safe)
    return refs


def safe_attachment_ref(
    value: object,
    *,
    conversation_id: str,
    source: str = "",
) -> dict[str, Any] | None:
    """Proyecta ``AttachmentRef`` al wire mediante una allowlist sin rutas.

    El objeto de dominio sigue perteneciendo al Frente 3. Esta funcion solo
    define su representacion publica: campos desconocidos, metadata arbitraria,
    rutas, URI y secretos nunca cruzan la frontera NDJSON.
    """

    if isinstance(value, Mapping):
        payload = {str(key): item for key, item in value.items()}
    else:
        to_dict = getattr(value, "to_dict", None)
        try:
            converted = to_dict() if callable(to_dict) else {}
        except Exception:  # noqa: BLE001 - un ref invalido falla cerrado
            return None
        payload = {str(key): item for key, item in converted.items()} if isinstance(converted, Mapping) else {}
    try:
        parent_conversation_id = protocol.validate_conversation_id(conversation_id)
        ref_conversation_id = protocol.validate_conversation_id(payload.get("conversation_id"))
        attachment_id = protocol.validate_attachment_ids([payload.get("attachment_id")])[0]
    except (ValueError, IndexError):
        return None
    if ref_conversation_id != parent_conversation_id:
        return None
    raw_name = payload.get("display_name")
    if (
        not isinstance(raw_name, str)
        or not raw_name.strip()
        or len(raw_name.strip()) > _ATTACHMENT_NAME_MAX
        or "/" in raw_name
        or "\\" in raw_name
        or any(not char.isprintable() for char in raw_name)
    ):
        return None
    display_name = raw_name.strip()
    if redact_sensitive_text(display_name, _ATTACHMENT_NAME_MAX) != display_name:
        return None
    mime_type = payload.get("mime_type")
    if not isinstance(mime_type, str) or not _MIME_TYPE_RE.fullmatch(mime_type.strip()):
        return None
    selected_source = source or payload.get("source", "")
    if not isinstance(selected_source, str) or selected_source not in _ATTACHMENT_SOURCES:
        return None
    size_bytes = payload.get("size_bytes")
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or not 0 <= size_bytes <= _MAX_SAFE_INTEGER:
        return None
    sha256 = payload.get("sha256")
    if not isinstance(sha256, str) or not re.fullmatch(r"[A-Fa-f0-9]{64}", sha256.strip()):
        return None
    extraction_status = payload.get("extraction_status")
    if not isinstance(extraction_status, str) or not _EXTRACTION_STATUS_RE.fullmatch(extraction_status):
        return None
    created_at = payload.get("created_at")
    if not isinstance(created_at, str) or not _CREATED_AT_RE.fullmatch(created_at):
        return None
    return {
        "attachment_id": attachment_id,
        "conversation_id": parent_conversation_id,
        "display_name": display_name,
        "mime_type": mime_type.strip(),
        "size_bytes": size_bytes,
        "sha256": sha256.strip().lower(),
        "source": selected_source,
        "extraction_status": extraction_status,
        "created_at": created_at,
    }


def conversation_catalog(summaries: Iterable[dict[str, Any]], active_conversation_id: str) -> dict[str, Any]:
    return {
        "type": protocol.EVT_CONVERSATION_CATALOG,
        "conversations": [dict(summary) for summary in summaries],
        "active_conversation_id": active_conversation_id,
    }


def conversation_changed(
    conversation_id: str,
    summary: dict[str, Any],
    *,
    change: str,
) -> dict[str, Any]:
    payload = dict(summary)
    payload["conversation_id"] = protocol.validate_conversation_id(conversation_id)
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_CONVERSATION_CHANGED, "conversation": payload, "change": change},
    )


def conversation_deleted(conversation_id: str) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_CONVERSATION_DELETED, "deleted_conversation_id": conversation_id},
    )


def runtime_status(
    conversation_id: str,
    status: str,
    *,
    operation_id: str = "",
    turn_id: str = "",
    recovery: bool = False,
) -> dict[str, Any]:
    if status not in protocol.RUNTIME_STATUSES:
        raise ValueError(f"Estado runtime invalido: {status}")
    event: dict[str, Any] = {"type": protocol.EVT_RUNTIME_STATUS, "status": status}
    if operation_id:
        event["operation_id"] = operation_id
    if turn_id:
        event["turn_id"] = turn_id
    if recovery:
        event["recovery"] = True
    return _for_conversation(conversation_id, event)


def queued_position(conversation_id: str, operation_id: str, position: int) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_QUEUED_POSITION,
            "operation_id": operation_id,
            "position": int(position),
        },
    )


def permission_warning(conversation_id: str, mode: str, warning: str) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_PERMISSION_WARNING,
            "mode": mode,
            "warning": redact_sensitive_text(warning, _REDACT_MAX),
        },
    )


def permission_change(
    conversation_id: str,
    mode: str,
    status: str,
    *,
    choices: Iterable[str] = (),
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": protocol.EVT_PERMISSION_CHANGE,
        "mode": mode,
        "status": status,
    }
    if choices:
        event["choices"] = list(choices)
    return _for_conversation(conversation_id, event)


def _redact_tool_result(name: str, result: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    for key, value in result.items():
        if key in _TOOL_RESULT_CONTROL_KEYS or (
            key == "output" and name in _VERBATIM_OUTPUT_TOOLS and isinstance(value, str)
        ):
            redacted[key] = value
            continue
        tree = redact_payload_tree({key: value})
        redacted[key] = tree[key] if isinstance(tree, dict) else tree
    return redacted


def tool_result(
    conversation_id: str,
    request_id: Any,
    name: str,
    result: dict[str, Any],
    *,
    turn_id: str = "",
) -> dict[str, Any]:
    event = {
        "type": protocol.EVT_TOOL_RESULT,
        "id": request_id,
        "name": name,
        "result": result,
    }
    event["result"] = _redact_tool_result(name, result)
    if turn_id:
        event["turn_id"] = turn_id
    return _for_conversation(conversation_id, event)


def activity(conversation_id: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ACTIVITY,
            "kind": kind,
            "payload": _redact_activity_payload(payload),
        },
    )


def attachment_progress(
    conversation_id: str,
    request_id: Any,
    operation_id: str,
    progress: dict[str, Any],
) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_PROGRESS,
            "id": request_id,
            "operation_id": operation_id,
            "progress": progress,
        },
    )


def attachment_staged(
    conversation_id: str,
    request_id: Any,
    operation_id: str,
    attachments: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_STAGED,
            "id": request_id,
            "operation_id": operation_id,
            "attachments": [dict(attachment) for attachment in attachments],
        },
    )


def attachment_removed(conversation_id: str, request_id: Any, attachment_id: str) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_REMOVED,
            "id": request_id,
            "attachment_id": attachment_id,
        },
    )


def attachment_thumbnail(
    conversation_id: str,
    request_id: Any,
    attachment_id: str,
    thumbnail: dict[str, Any],
) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_THUMBNAIL,
            "id": request_id,
            "attachment_id": attachment_id,
            "thumbnail": thumbnail,
        },
    )


def attachment_opened(conversation_id: str, request_id: Any, attachment_id: str) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_OPENED,
            "id": request_id,
            "attachment_id": attachment_id,
        },
    )


def attachment_revealed(conversation_id: str, request_id: Any, attachment_id: str) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_REVEALED,
            "id": request_id,
            "attachment_id": attachment_id,
        },
    )


def attachment_extraction(
    conversation_id: str,
    request_id: Any,
    attachment_id: str,
    extraction: dict[str, Any],
) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_ATTACHMENT_EXTRACTION,
            "id": request_id,
            "attachment_id": attachment_id,
            "extraction": extraction,
        },
    )


def model_catalog(conversation_id: str, values: Iterable[dict[str, Any]]) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_MODEL_CATALOG, "models": [dict(value) for value in values]},
    )


def model_changed(conversation_id: str, result: dict[str, Any]) -> dict[str, Any]:
    return _for_conversation(conversation_id, {"type": protocol.EVT_MODEL_CHANGED, "model": result})


def effort_changed(conversation_id: str, effort: str) -> dict[str, Any]:
    return _for_conversation(conversation_id, {"type": protocol.EVT_EFFORT_CHANGED, "effort": effort})


def commands_catalog(conversation_id: str, values: Iterable[dict[str, Any]]) -> dict[str, Any]:
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_COMMANDS_CATALOG, "commands": [dict(value) for value in values]},
    )


def credentials_catalog(conversation_id: str, values: Iterable[object]) -> dict[str, Any]:
    """Publish credential metadata through an explicit allowlist.

    This is intentionally not a generic ``dict(value)`` projection: a future
    credential-store field must not accidentally make a raw secret visible to
    Electron.
    """

    credentials: list[dict[str, Any]] = []
    for value in values:
        safe = safe_credential_descriptor(value)
        if safe is not None:
            credentials.append(safe)
    return _for_conversation(
        conversation_id,
        {"type": protocol.EVT_CREDENTIALS_CATALOG, "credentials": credentials},
    )


def credential_changed(conversation_id: str, name: str, action: str) -> dict[str, Any]:
    if action not in {"saved", "deleted"}:
        raise ValueError("credential action invalida")
    return _for_conversation(
        conversation_id,
        {
            "type": protocol.EVT_CREDENTIAL_CHANGED,
            "credential_name": protocol.validate_credential_name(name),
            "action": action,
        },
    )


def safe_credential_descriptor(value: object) -> dict[str, Any] | None:
    """Project credential status without deriving any text from its value."""

    to_dict = getattr(value, "to_dict", None)
    try:
        payload = to_dict() if callable(to_dict) else value
    except Exception:  # noqa: BLE001 - malformed integration data fails closed
        return None
    if not isinstance(payload, Mapping):
        return None
    try:
        name = protocol.validate_credential_name(payload.get("name"))
    except ValueError:
        return None
    storage = payload.get("storage", "")
    source = payload.get("source", "")
    updated_at = payload.get("updated_at", "")
    profiles = payload.get("profiles", ())
    if (
        not isinstance(storage, str)
        or storage not in {"", "dpapi", "keyring", "file", "environment"}
        or source not in {"store", "environment", "missing"}
        or not isinstance(updated_at, str)
        or len(updated_at) > 64
        or not isinstance(profiles, (list, tuple))
    ):
        return None
    safe_profiles = [profile for profile in profiles if isinstance(profile, str) and 0 < len(profile) <= 120][:32]
    return {
        "name": name,
        "hint": {"store": "", "environment": "Definida por el entorno", "missing": "Sin configurar"}[source],
        "storage": storage,
        "source": source,
        "updated_at": updated_at,
        "profiles": safe_profiles,
    }


def parallelism_changed(limit: int) -> dict[str, Any]:
    return {"type": protocol.EVT_PARALLELISM_CHANGED, "parallelism": protocol.validate_parallelism(limit)}


def _redact_activity_payload(value: Any) -> Any:
    if isinstance(value, str):
        return redact_sensitive_text(value, _REDACT_MAX)
    if isinstance(value, list):
        return [_redact_activity_payload(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _redact_activity_payload(item) for key, item in value.items()}
    return value


def log(level: str, message_text: str) -> dict[str, Any]:
    return {
        "type": protocol.EVT_LOG,
        "level": level,
        "message": redact_sensitive_text(message_text, _REDACT_MAX),
    }
