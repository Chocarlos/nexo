"""Protocolo NDJSON del bridge de escritorio de Nexo (cara app premium).



Contrato ``nexo.desktop_bridge``: un objeto JSON por linea, en ambas

direcciones, sobre stdio (sin red, sin token, sin URL). El frontend premium

(Electron) lanza este sidecar como proceso hijo y consume los eventos.



Este modulo es la fuente de verdad de ``desktop/src/shared/protocol.ts`` y del

drift test ``tests/test_bridge_contract_drift.py``. Espeja el framing NDJSON de

``nexo/mcp_server.py`` (misma familia: strip de BOM + una linea por mensaje),

pero el bridge es *streaming*: un request ``chat`` produce MUCHOS eventos

(``token``/``phase``/``message``) emitidos desde un worker thread, no una sola

respuesta sincrona.

"""

from __future__ import annotations

import json
import re
from typing import Any

CONTRACT_NAME = "nexo.desktop_bridge"

PROTOCOL_VERSION = "0.7.0"

APPROVAL_CONTROL_REQUEST_TYPES = frozenset({"approval.action"})

APPROVAL_CONTROL_EVENT_TYPES = frozenset({"approval.action.result"})


REQ_RECOVERY_DECIDE = "recovery.decide"

MISSION_CONTROL_REQUEST_TYPES = frozenset({"mission.resume", "mission.cancel"})

MISSION_CONTROL_EVENT_TYPES = frozenset({"mission.resume.result", "mission.cancel.result"})

MEMORY_ACTION_REQUEST_TYPES = frozenset({"memory.action"})

MEMORY_ACTION_EVENT_TYPES = frozenset({"memory.action.result"})

MODEL_ACTION_REQUEST_TYPES = frozenset({"model.action"})

MODEL_ACTION_EVENT_TYPES = frozenset({"model.action.result"})

# Feature negociada ``release_channel``: comprobacion y descarga explicitas de un instalador de GitHub Releases.

RELEASE_CHANNEL_REQUEST_TYPES = frozenset({"release.channel"})

RELEASE_CHANNEL_EVENT_TYPES = frozenset({"release.channel.result"})

GRAPH_REQUEST_TYPES = frozenset({"graph.get", "graph.rebuild", "graph.impact", "graph.subgraph", "graph.ask"})

MODE_REQUEST_TYPES = frozenset({"mode.get", "mode.set"})

MODE_EVENT_TYPES = frozenset({"mode.changed"})

CLOUD_POLICY_REQUEST_TYPES = frozenset({"cloud.policy.get", "cloud.policy.set"})

CLOUD_POLICY_EVENT_TYPES = frozenset({"cloud.policy.changed"})

# Feature negociada ``isolation_settings``: preferencias de aislamiento de ejecucion del usuario.

ISOLATION_REQUEST_TYPES = frozenset({"isolation.get", "isolation.set"})

ISOLATION_EVENT_TYPES = frozenset({"isolation.changed"})

# Feature negociada: Revision (worktrees, conflictos, git y puntos de restauracion de la conversacion).

REVIEW_REQUEST_TYPES = frozenset({"review.get", "review.worktree.remove"})

REVIEW_EVENT_TYPES = frozenset({"review.snapshot", "review.worktree.result"})

# Feature negociada: proyeccion visual de la mision autonoma de la conversacion (``missions_view``).

MISSION_VIEW_REQUEST_TYPES = frozenset({"mission.get", "mission.list", "mission.report.get"})

MISSION_VIEW_EVENT_TYPES = frozenset({"mission.snapshot", "mission.catalog", "mission.report"})

MISSION_EXTRAS_REQUEST_TYPES = frozenset({"mission.subagents.get", "proc.list", "patch.list"})

MISSION_EXTRAS_EVENT_TYPES = frozenset({"mission.extras.snapshot"})

PROCESS_OUTPUT_REQUEST_TYPES = frozenset({"proc.subscribe", "proc.unsubscribe"})

PROCESS_OUTPUT_EVENT_TYPES = frozenset({"proc.output", "proc.stream.status"})

# Features negociadas de solo lectura: memoria (``memory_view``) y observabilidad (``observability_view``).

MEMORY_VIEW_REQUEST_TYPES = frozenset({"memory.get"})

MEMORY_VIEW_EVENT_TYPES = frozenset({"memory.snapshot"})

HISTORY_VIEW_REQUEST_TYPES = frozenset({"conversation.history.get"})

HISTORY_VIEW_EVENT_TYPES = frozenset({"conversation.history.page"})

OBSERVABILITY_VIEW_REQUEST_TYPES = frozenset({"observability.get"})

OBSERVABILITY_VIEW_EVENT_TYPES = frozenset({"observability.snapshot"})

# Biblioteca (``library_view``) y Diagnostico (``diagnostics_view``).

LIBRARY_VIEW_REQUEST_TYPES = frozenset({"library.get", "library.skill.set"})

LIBRARY_VIEW_EVENT_TYPES = frozenset({"library.snapshot"})

DIAGNOSTICS_VIEW_REQUEST_TYPES = frozenset({"diagnostics.get", "diagnostics.run"})

DIAGNOSTICS_VIEW_EVENT_TYPES = frozenset({"diagnostics.snapshot", "diagnostics.progress", "diagnostics.report"})

DIAGNOSTICS_ACTION_REQUEST_TYPES = frozenset({"diagnostics.action"})

DIAGNOSTICS_ACTION_EVENT_TYPES = frozenset({"diagnostics.action.result"})

# Biblioteca (``library_actions``): instalar/retirar paquetes locales con aprobacion de un uso.

LIBRARY_ACTION_REQUEST_TYPES = frozenset({"library.action.prepare", "library.action.commit"})

LIBRARY_ACTION_EVENT_TYPES = frozenset({"library.action.result"})

# Feature negociada (no core): correccion persistente del preview extraido de un adjunto. El resultado

# reutiliza el evento attachment.extraction.result, que gana el campo opcional ``artifact``.

ATTACHMENT_EXTRACTION_EDIT_REQUEST_TYPES = frozenset({"attachment.extraction.update"})

ROUTING_EVENT_TYPES = frozenset({"turn.routing"})

GRAPH_EVENT_TYPES = frozenset(
    {"graph.snapshot", "graph.progress", "graph.impact.result", "graph.subgraph.result", "graph.answer"}
)


# --- Tipos de request (renderer -> bridge) ---

REQ_APPROVAL_LIST = "approval.list"

REQ_APPROVAL_GET = "approval.get"

REQ_HELLO = "hello"

REQ_CHAT = "chat"

REQ_APPROVE = "approve"

REQ_REJECT = "reject"

REQ_CANCEL = "cancel"

REQ_STATUS = "status"

REQ_CONVERSATION_GET = "conversation.get"

REQ_CONVERSATION_LIST = "conversation.list"

REQ_CONVERSATION_CREATE = "conversation.create"

REQ_CONVERSATION_ACTIVATE = "conversation.activate"

REQ_CONVERSATION_RENAME = "conversation.rename"

REQ_CONVERSATION_ARCHIVE = "conversation.archive"

REQ_CONVERSATION_RESTORE = "conversation.restore"

REQ_CONVERSATION_DELETE = "conversation.delete"

REQ_ATTACHMENT_STAGE = "attachment.stage"

REQ_ATTACHMENT_REMOVE = "attachment.remove"

REQ_ATTACHMENT_CANCEL = "attachment.cancel"

REQ_ATTACHMENT_THUMBNAIL = "attachment.thumbnail"

REQ_ATTACHMENT_OPEN = "attachment.open"

REQ_ATTACHMENT_REVEAL = "attachment.reveal"

REQ_ATTACHMENT_EXTRACTION = "attachment.extraction"

REQ_MODEL_LIST = "model.list"

REQ_MODEL_SET = "model.set"

REQ_EFFORT_SET = "effort.set"

REQ_COMMANDS_LIST = "commands.list"

REQ_CREDENTIALS_LIST = "credentials.list"

REQ_CREDENTIALS_SET = "credentials.set"

REQ_CREDENTIALS_DELETE = "credentials.delete"

REQ_PARALLELISM_SET = "parallelism.set"

REQ_PERMISSION_SET = "permission.set"

REQ_WORKING_DIRECTORY_ADD = "working_directory.add"

REQ_PROJECT_OPEN = "project.open"

REQ_TOOL_RUN = "tool.run"

REQ_SEARCH_CANCEL = "search.cancel"

REQ_SHUTDOWN = "shutdown"


REQUEST_TYPES: frozenset[str] = frozenset(
    {
        REQ_APPROVAL_LIST,
        REQ_APPROVAL_GET,
        REQ_HELLO,
        REQ_CHAT,
        REQ_APPROVE,
        REQ_REJECT,
        REQ_CANCEL,
        REQ_STATUS,
        REQ_CONVERSATION_GET,
        REQ_CONVERSATION_LIST,
        REQ_CONVERSATION_CREATE,
        REQ_CONVERSATION_ACTIVATE,
        REQ_CONVERSATION_RENAME,
        REQ_CONVERSATION_ARCHIVE,
        REQ_CONVERSATION_RESTORE,
        REQ_CONVERSATION_DELETE,
        REQ_ATTACHMENT_STAGE,
        REQ_ATTACHMENT_REMOVE,
        REQ_ATTACHMENT_CANCEL,
        REQ_ATTACHMENT_THUMBNAIL,
        REQ_ATTACHMENT_OPEN,
        REQ_ATTACHMENT_REVEAL,
        REQ_ATTACHMENT_EXTRACTION,
        REQ_MODEL_LIST,
        REQ_MODEL_SET,
        REQ_EFFORT_SET,
        REQ_COMMANDS_LIST,
        REQ_CREDENTIALS_LIST,
        REQ_CREDENTIALS_SET,
        REQ_CREDENTIALS_DELETE,
        REQ_PARALLELISM_SET,
        REQ_PERMISSION_SET,
        REQ_WORKING_DIRECTORY_ADD,
        REQ_PROJECT_OPEN,
        REQ_TOOL_RUN,
        REQ_SEARCH_CANCEL,
        REQ_SHUTDOWN,
    }
)


REQUEST_TYPES = (
    REQUEST_TYPES
    | APPROVAL_CONTROL_REQUEST_TYPES
    | MISSION_CONTROL_REQUEST_TYPES
    | {REQ_RECOVERY_DECIDE}
    | MEMORY_ACTION_REQUEST_TYPES
    | MODEL_ACTION_REQUEST_TYPES
    | RELEASE_CHANNEL_REQUEST_TYPES
    | GRAPH_REQUEST_TYPES
    | MODE_REQUEST_TYPES
    | CLOUD_POLICY_REQUEST_TYPES
    | ISOLATION_REQUEST_TYPES
    | ATTACHMENT_EXTRACTION_EDIT_REQUEST_TYPES
    | REVIEW_REQUEST_TYPES
    | MISSION_VIEW_REQUEST_TYPES
    | MISSION_EXTRAS_REQUEST_TYPES
    | PROCESS_OUTPUT_REQUEST_TYPES
    | MEMORY_VIEW_REQUEST_TYPES
    | HISTORY_VIEW_REQUEST_TYPES
    | OBSERVABILITY_VIEW_REQUEST_TYPES
    | LIBRARY_VIEW_REQUEST_TYPES
    | DIAGNOSTICS_VIEW_REQUEST_TYPES
    | DIAGNOSTICS_ACTION_REQUEST_TYPES
    | LIBRARY_ACTION_REQUEST_TYPES
)

CORE_REQUEST_TYPES: frozenset[str] = (
    REQUEST_TYPES
    - {REQ_APPROVAL_LIST, REQ_APPROVAL_GET}
    - APPROVAL_CONTROL_REQUEST_TYPES
    - MISSION_CONTROL_REQUEST_TYPES
    - {REQ_RECOVERY_DECIDE}
    - MEMORY_ACTION_REQUEST_TYPES
    - MODEL_ACTION_REQUEST_TYPES
    - RELEASE_CHANNEL_REQUEST_TYPES
    - GRAPH_REQUEST_TYPES
    - MODE_REQUEST_TYPES
    - CLOUD_POLICY_REQUEST_TYPES
    - ISOLATION_REQUEST_TYPES
    - ATTACHMENT_EXTRACTION_EDIT_REQUEST_TYPES
    - REVIEW_REQUEST_TYPES
    - MISSION_VIEW_REQUEST_TYPES
    - MISSION_EXTRAS_REQUEST_TYPES
    - PROCESS_OUTPUT_REQUEST_TYPES
    - MEMORY_VIEW_REQUEST_TYPES
    - HISTORY_VIEW_REQUEST_TYPES
    - OBSERVABILITY_VIEW_REQUEST_TYPES
    - LIBRARY_VIEW_REQUEST_TYPES
    - DIAGNOSTICS_VIEW_REQUEST_TYPES
    - DIAGNOSTICS_ACTION_REQUEST_TYPES
    - LIBRARY_ACTION_REQUEST_TYPES
)


# Requests que no operan sobre una conversacion ya existente. Todos los demas

# requieren ``conversation_id`` valido en el multiplexor y en BridgeSession.

GLOBAL_REQUEST_TYPES: frozenset[str] = frozenset(
    {
        REQ_HELLO,
        REQ_SHUTDOWN,
        REQ_CONVERSATION_LIST,
        REQ_CONVERSATION_CREATE,
        REQ_PARALLELISM_SET,
    }
)

CONVERSATION_REQUEST_TYPES: frozenset[str] = REQUEST_TYPES - GLOBAL_REQUEST_TYPES


# --- Tipos de evento (bridge -> renderer) ---

EVT_APPROVAL_LIST = "approval.list.result"

EVT_APPROVAL_GET = "approval.get.result"

EVT_READY = "ready"

EVT_ACK = "ack"

EVT_BUSY = "busy"

EVT_TURN_START = "turn.start"

EVT_PHASE = "phase"

EVT_DRAFT_RESET = "draft.reset"

EVT_TOKEN = "token"

EVT_APPROVAL = "approval"

EVT_MESSAGE = "message"

EVT_TURN_END = "turn.end"

EVT_TURN_OUTCOME = "turn.outcome"

EVT_TURN_DETAILS = "turn.details"

EVT_ERROR = "error"

EVT_STATUS = "status"

EVT_CONVERSATION_SCOPE = "conversation.scope"

EVT_CONVERSATION_HISTORY = "conversation.history"

EVT_CONVERSATION_CATALOG = "conversation.catalog"

EVT_CONVERSATION_CHANGED = "conversation.changed"

EVT_CONVERSATION_DELETED = "conversation.deleted"

EVT_RUNTIME_STATUS = "runtime.status"

EVT_QUEUED_POSITION = "queued_position"

EVT_ATTACHMENT_PROGRESS = "attachment.progress"

EVT_ATTACHMENT_STAGED = "attachment.staged"

EVT_ATTACHMENT_REMOVED = "attachment.removed"

EVT_ATTACHMENT_THUMBNAIL = "attachment.thumbnail.result"

EVT_ATTACHMENT_OPENED = "attachment.opened"

EVT_ATTACHMENT_REVEALED = "attachment.revealed"

EVT_ATTACHMENT_EXTRACTION = "attachment.extraction.result"

EVT_MODEL_CATALOG = "model.catalog"

EVT_MODEL_CHANGED = "model.changed"

EVT_EFFORT_CHANGED = "effort.changed"

EVT_COMMANDS_CATALOG = "commands.catalog"

EVT_CREDENTIALS_CATALOG = "credentials.catalog"

EVT_CREDENTIAL_CHANGED = "credential.changed"

EVT_PARALLELISM_CHANGED = "parallelism.changed"

EVT_PERMISSION_WARNING = "permission.warning"

EVT_PERMISSION_CHANGE = "permission.change"

EVT_TOOL_RESULT = "tool.result"

EVT_ACTIVITY = "activity"

EVT_LOG = "log"


EVENT_TYPES: frozenset[str] = frozenset(
    {
        EVT_APPROVAL_LIST,
        EVT_APPROVAL_GET,
        EVT_READY,
        EVT_ACK,
        EVT_BUSY,
        EVT_TURN_START,
        EVT_PHASE,
        EVT_DRAFT_RESET,
        EVT_TOKEN,
        EVT_APPROVAL,
        EVT_MESSAGE,
        EVT_TURN_END,
        EVT_TURN_OUTCOME,
        EVT_TURN_DETAILS,
        EVT_ERROR,
        EVT_STATUS,
        EVT_CONVERSATION_SCOPE,
        EVT_CONVERSATION_HISTORY,
        EVT_CONVERSATION_CATALOG,
        EVT_CONVERSATION_CHANGED,
        EVT_CONVERSATION_DELETED,
        EVT_RUNTIME_STATUS,
        EVT_QUEUED_POSITION,
        EVT_ATTACHMENT_PROGRESS,
        EVT_ATTACHMENT_STAGED,
        EVT_ATTACHMENT_REMOVED,
        EVT_ATTACHMENT_THUMBNAIL,
        EVT_ATTACHMENT_OPENED,
        EVT_ATTACHMENT_REVEALED,
        EVT_ATTACHMENT_EXTRACTION,
        EVT_MODEL_CATALOG,
        EVT_MODEL_CHANGED,
        EVT_EFFORT_CHANGED,
        EVT_COMMANDS_CATALOG,
        EVT_CREDENTIALS_CATALOG,
        EVT_CREDENTIAL_CHANGED,
        EVT_PARALLELISM_CHANGED,
        EVT_PERMISSION_WARNING,
        EVT_PERMISSION_CHANGE,
        EVT_TOOL_RESULT,
        EVT_ACTIVITY,
        EVT_LOG,
    }
)


# Eventos de feature no forman parte del conjunto exacto del core 0.7.0.

EVENT_TYPES = (
    EVENT_TYPES
    | APPROVAL_CONTROL_EVENT_TYPES
    | MISSION_CONTROL_EVENT_TYPES
    | MEMORY_ACTION_EVENT_TYPES
    | MODEL_ACTION_EVENT_TYPES
    | RELEASE_CHANNEL_EVENT_TYPES
    | GRAPH_EVENT_TYPES
    | MODE_EVENT_TYPES
    | CLOUD_POLICY_EVENT_TYPES
    | ISOLATION_EVENT_TYPES
    | ROUTING_EVENT_TYPES
    | REVIEW_EVENT_TYPES
    | MISSION_VIEW_EVENT_TYPES
    | MISSION_EXTRAS_EVENT_TYPES
    | PROCESS_OUTPUT_EVENT_TYPES
    | MEMORY_VIEW_EVENT_TYPES
    | HISTORY_VIEW_EVENT_TYPES
    | OBSERVABILITY_VIEW_EVENT_TYPES
    | LIBRARY_VIEW_EVENT_TYPES
    | DIAGNOSTICS_VIEW_EVENT_TYPES
    | DIAGNOSTICS_ACTION_EVENT_TYPES
    | LIBRARY_ACTION_EVENT_TYPES
)

CORE_EVENT_TYPES: frozenset[str] = (
    (
        EVENT_TYPES
        - {
            EVT_TURN_OUTCOME,
            EVT_TURN_DETAILS,
            EVT_APPROVAL_LIST,
            EVT_APPROVAL_GET,
        }
    )
    - APPROVAL_CONTROL_EVENT_TYPES
    - MISSION_CONTROL_EVENT_TYPES
    - MEMORY_ACTION_EVENT_TYPES
    - MODEL_ACTION_EVENT_TYPES
    - RELEASE_CHANNEL_EVENT_TYPES
    - GRAPH_EVENT_TYPES
    - MODE_EVENT_TYPES
    - CLOUD_POLICY_EVENT_TYPES
    - ISOLATION_EVENT_TYPES
    - ROUTING_EVENT_TYPES
    - REVIEW_EVENT_TYPES
    - MISSION_VIEW_EVENT_TYPES
    - MISSION_EXTRAS_EVENT_TYPES
    - PROCESS_OUTPUT_EVENT_TYPES
    - MEMORY_VIEW_EVENT_TYPES
    - HISTORY_VIEW_EVENT_TYPES
    - OBSERVABILITY_VIEW_EVENT_TYPES
    - LIBRARY_VIEW_EVENT_TYPES
    - DIAGNOSTICS_VIEW_EVENT_TYPES
    - DIAGNOSTICS_ACTION_EVENT_TYPES
    - LIBRARY_ACTION_EVENT_TYPES
)


# Estados terminales de un TURNO del bridge (no confundir con JobStatus del

# runtime). Un turno del bridge = una invocacion de engine.process.

TURN_OK = "ok"

TURN_ERROR = "error"

TURN_AWAITING_APPROVAL = "awaiting_approval"

TURN_CANCELLED = "cancelled"


# Features que ``ready`` anuncia siempre (version positiva). Fuente unica: el

# multiplexer y la sesion las publican desde aqui y el contrato JSON las exporta.

ANNOUNCED_FEATURES: dict[str, int] = {
    "turn_outcome": 1,
    "turn_details": 1,
    "mission_mode": 1,
    "mission_mode_limits": 1,
    "turn_routing": 1,
}


# Codes estables de los textos fijos de capa (``turn.details``). Fuente unica: el contrato JSON los

# exporta, el espejo TS los deriva de ahi y un test de drift comprueba que turn_details.py no emita otros.

TURN_LAYER_CODES: tuple[str, ...] = ("plan", "instructions", "applied", "used", "tool_results")


APPROVAL_KINDS: frozenset[str] = frozenset({"patch", "action", "plan", "cloud_fallback", "provider_egress"})


RUNTIME_IDLE = "idle"

RUNTIME_QUEUED = "queued"

RUNTIME_RUNNING = "running"

RUNTIME_AWAITING_APPROVAL = "awaiting_approval"

RUNTIME_FAILED = "failed"

RUNTIME_INTERRUPTED = "interrupted"

RUNTIME_STATUSES: frozenset[str] = frozenset(
    {
        RUNTIME_IDLE,
        RUNTIME_QUEUED,
        RUNTIME_RUNNING,
        RUNTIME_AWAITING_APPROVAL,
        RUNTIME_FAILED,
        RUNTIME_INTERRUPTED,
    }
)


MIN_PARALLELISM = 1

MAX_PARALLELISM = 8

DEFAULT_PARALLELISM = 2


_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

_CREDENTIAL_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")

_MAX_ATTACHMENT_IDS = 64

_MAX_ATTACHMENT_ID_CHARS = 256

MAX_THUMBNAIL_BYTES = 256 * 1024

MAX_ATTACHMENT_STAGE_ITEMS = 64


# Un BOM al frente de una linea NDJSON rompe json.loads; se limpia igual que en

# nexo/mcp_server.py (algunos clientes Windows/PowerShell lo anteponen).

_JSON_BOM_PREFIXES = ("﻿", "\xef\xbb\xbf")


def strip_json_bom(raw: str) -> str:

    for prefix in _JSON_BOM_PREFIXES:
        if raw.startswith(prefix):
            return raw[len(prefix) :]

    return raw


def decode_request(raw: str) -> dict[str, Any]:
    """Parsea una linea NDJSON a un dict de request.



    Lanza ``ValueError`` si el JSON es invalido o no es un objeto JSON. El

    servidor convierte eso en un evento ``error`` sin caerse (fail-soft).

    """

    text = strip_json_bom(raw.strip())

    try:
        message = json.loads(text)

    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON invalido: {exc.msg}") from exc

    if not isinstance(message, dict):
        raise ValueError("La solicitud del bridge debe ser un objeto JSON")

    return message


def validate_conversation_id(value: object) -> str:
    """Valida el identificador sin crear scopes como efecto lateral."""

    if not isinstance(value, str):
        raise ValueError("conversation_id es obligatorio y debe ser texto")

    normalized = value.strip()

    if not _CONVERSATION_ID_RE.fullmatch(normalized):
        raise ValueError("conversation_id invalido")

    return normalized


def request_conversation_id(request: dict[str, Any]) -> str:

    return validate_conversation_id(request.get("conversation_id"))


def validate_operation_id(value: object) -> str:

    if not isinstance(value, str) or not _OPERATION_ID_RE.fullmatch(value):
        raise ValueError("operation_id invalido")

    return value


def validate_attachment_ids(value: object) -> tuple[str, ...]:

    if value is None:
        return ()

    if not isinstance(value, list):
        raise ValueError("attachment_ids debe ser una lista de textos")

    if len(value) > _MAX_ATTACHMENT_IDS:
        raise ValueError(f"attachment_ids excede el limite de {_MAX_ATTACHMENT_IDS}")

    attachment_ids: list[str] = []

    for item in value:
        if not isinstance(item, str):
            raise ValueError("cada attachment_id debe ser texto")

        normalized = item.strip()

        if not normalized or len(normalized) > _MAX_ATTACHMENT_ID_CHARS:
            raise ValueError("attachment_id invalido")

        if any(ord(char) < 32 for char in normalized) or "/" in normalized or "\\" in normalized:
            raise ValueError("attachment_id invalido")

        attachment_ids.append(normalized)

    return tuple(dict.fromkeys(attachment_ids))


def validate_chat_request(request: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    """Valida el payload 0.5 sin convertir rutas legacy en prompt."""

    forbidden = sorted(key for key in ("attachments", "paths", "attachment_paths") if key in request)

    if forbidden:
        raise ValueError(f"Campos legacy no permitidos: {', '.join(forbidden)}")

    text = request.get("text", "")

    if not isinstance(text, str):
        raise ValueError("text debe ser texto")

    attachment_ids = validate_attachment_ids(request.get("attachment_ids"))

    if not text.strip() and not attachment_ids:
        raise ValueError("chat requiere text o attachment_ids")

    return text, attachment_ids


def validate_parallelism(value: object) -> int:

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("parallelism debe ser un entero entre 1 y 8")

    if not MIN_PARALLELISM <= value <= MAX_PARALLELISM:
        raise ValueError("parallelism debe estar entre 1 y 8")

    return value


def validate_credential_name(value: object) -> str:
    """Validate the public credential alias without ever handling its value."""

    if not isinstance(value, str):
        raise ValueError("credential_name debe ser texto")

    name = value.strip()

    if not _CREDENTIAL_NAME_RE.fullmatch(name):
        raise ValueError("credential_name invalido")

    return name


def validate_credential_secret(value: object) -> str:
    """Bound a secret at the wire boundary without echoing it in errors."""

    if not isinstance(value, str):
        raise ValueError("secret debe ser texto")

    if not value or len(value) > 512:
        raise ValueError("secret invalido")

    return value


def encode_event(event: dict[str, Any]) -> str:
    """Serializa un evento a una linea NDJSON (sin el salto de linea final)."""

    return json.dumps(event, ensure_ascii=False)
