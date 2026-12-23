"""Aprobaciones de la TUI por el bridge (bloque A2a, ADR-0004).

Logica pura, sin Textual: la UI pinta ``PendingApproval`` y delega aqui.

Invariantes:

- La identidad la da el bridge: el evento ``approval`` (conversacion, job, turno)
  o el ``id`` estable de ``approval.list``. Dos pendientes distintos nunca
  comparten clave, y un evento vivo y su fila de la bandeja convergen en una.
- Fallar cerrado: lo que el bridge no sabe resolver desde la bandeja
  (``source=tools``) o no trae identidad suficiente se MUESTRA, pero no se decide.
- El token estricto lo teclea el humano. Aqui solo se compara lo tecleado y se
  reenvia lo tecleado; el token esperado nunca viaja en un request.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from nexo.approval_tokens import matches_strict_token

SOURCE_JOBS = "jobs"
SOURCE_MCP = "mcp"
SOURCE_TOOLS = "tools"

STATUS_PENDING = "pending"
STATUS_SENDING = "sending"

_RISK_LEVELS = frozenset({"low", "medium", "high"})


class ApprovalError(ValueError):
    """Error de dominio de las aprobaciones de la TUI."""


class NotActionable(ApprovalError):
    """El pendiente se muestra pero esta superficie no puede decidirlo."""


class TokenMismatch(ApprovalError):
    """Lo tecleado por el humano no coincide con la confirmacion estricta."""


def _text(value: object, limit: int = 2000) -> str:
    return str(value or "")[:limit]


def _files(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(_text(item, 300) for item in value[:50] if item)


def _egress(value: object) -> str:
    if not isinstance(value, Mapping):
        return ""
    return ", ".join(f"{key}={_text(item, 120)}" for key, item in sorted(value.items()) if item not in (None, ""))


def job_key(conversation_id: str, job_id: str) -> str:
    return f"jobs:{conversation_id}:{job_id}"


@dataclass(frozen=True)
class PendingApproval:
    key: str
    source: str
    kind: str
    summary: str
    conversation_id: str
    job_id: str = ""
    turn_id: str = ""
    inbox_id: str = ""
    risk_level: str = ""
    risk_reason: str = ""
    risk_class: str = ""
    files: tuple[str, ...] = ()
    diff: str = ""
    egress: str = ""
    confirm_strict: bool = False
    confirmation_token: str = ""  # SOLO para mostrar: el humano debe reteclearlo
    created_at: str = ""
    grant_id: str = ""  # MCP: grant que entrega ``approval.action(open)``
    expires_at: str = ""
    in_inbox: bool = False
    status: str = STATUS_PENDING
    error: str = ""

    @property
    def decidable(self) -> bool:
        if self.source == SOURCE_MCP:
            return bool(self.inbox_id and self.grant_id and self.confirmation_token)
        if self.source == SOURCE_JOBS:
            return bool(self.turn_id)
        return False

    @property
    def needs_open(self) -> bool:
        if self.decidable or not self.inbox_id:
            return False
        return self.source in {SOURCE_JOBS, SOURCE_MCP}

    @property
    def note(self) -> str:
        """Por que no se puede decidir (vacio si ya es decidible)."""

        if self.decidable:
            return ""
        if self.needs_open:
            return "Pulsa Abrir para recuperar la solicitud original."
        if self.source == SOURCE_TOOLS:
            return "Pendiente de otra superficie: no se puede decidir desde la terminal."
        return "Sin identidad suficiente para decidir desde la terminal."


def from_event(event: Mapping[str, Any]) -> PendingApproval:
    """Pendiente a partir de un evento ``approval`` (siempre via de jobs)."""

    conversation_id = _text(event.get("conversation_id"), 200)
    job_id = _text(event.get("job_id"), 200)
    turn_id = _text(event.get("turn_id"), 200)
    kind = _text(event.get("kind"), 60)
    summary = _text(event.get("summary"), 1000) or "accion pendiente"
    if job_id:
        key = job_key(conversation_id, job_id)
    else:
        digest = hashlib.sha256(f"{kind}\x00{summary}".encode()).hexdigest()[:12]
        key = f"live:{conversation_id}:{turn_id}:{digest}"
    risk_level = _text(event.get("risk_level"), 10)
    strict = event.get("confirm_strict") is True
    return PendingApproval(
        key=key,
        source=SOURCE_JOBS,
        kind=kind,
        summary=summary,
        conversation_id=conversation_id,
        job_id=job_id,
        turn_id=turn_id,
        risk_level=risk_level if risk_level in _RISK_LEVELS else "",
        risk_reason=_text(event.get("risk_reason"), 500),
        risk_class=_text(event.get("risk_class"), 60),
        files=_files(event.get("files")),
        diff=_text(event.get("diff"), 20000),
        egress=_egress(event.get("egress")),
        confirm_strict=strict,
        confirmation_token=_text(event.get("confirmation_token"), 300) if strict else "",
    )


def from_inbox(item: Mapping[str, Any]) -> PendingApproval | None:
    """Pendiente a partir de una fila de ``approval.list``; ``None`` si no trae id."""

    inbox_id = _text(item.get("id"), 200)
    if not inbox_id:
        return None
    source = _text(item.get("source"), 40)
    session_id = _text(item.get("session_id"), 200)
    job_id = _text(item.get("job_id"), 200)
    risk = _text(item.get("risk"), 40)
    if source == SOURCE_JOBS and job_id:
        key = job_key(session_id, job_id)
    else:
        key = f"{source or 'inbox'}:{inbox_id}"
    return PendingApproval(
        key=key,
        source=source,
        kind=_text(item.get("kind"), 60),
        summary=_text(item.get("summary"), 1000) or "accion pendiente",
        conversation_id=session_id,
        job_id=job_id,
        inbox_id=inbox_id,
        risk_level=risk if risk in _RISK_LEVELS else "",
        risk_class="" if risk in _RISK_LEVELS else risk,
        created_at=_text(item.get("created_at"), 60),
        in_inbox=True,
    )


@dataclass(frozen=True)
class ListDelta:
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()


class ApprovalTracker:
    """Pendientes conocidos por la UI. Se usa solo desde el hilo de la UI."""

    def __init__(self) -> None:
        self._items: dict[str, PendingApproval] = {}
        self._inbox_rows: dict[str, PendingApproval] = {}
        self._requests: dict[str, tuple[str, str]] = {}

    def __len__(self) -> int:
        return len(self._items)

    def pending(self) -> tuple[PendingApproval, ...]:
        return tuple(self._items.values())

    def inbox_rows(self) -> tuple[PendingApproval, ...]:
        """Conserva cada id del catalogo, aun si un job agrupa varias filas."""
        rows = tuple(self._inbox_rows.values())
        catalog_keys = {item.key for item in rows}
        return (*rows, *(item for item in self.pending() if item.key not in catalog_keys))

    def get(self, key: str) -> PendingApproval | None:
        return self._items.get(key)

    def remove(self, key: str) -> PendingApproval | None:
        self._requests = {rid: value for rid, value in self._requests.items() if value[0] != key}
        self._inbox_rows = {rid: row for rid, row in self._inbox_rows.items() if row.key != key}
        return self._items.pop(key, None)

    def apply_event(self, event: Mapping[str, Any]) -> PendingApproval:
        """Un ``approval`` vivo crea o MEJORA el pendiente y lo deja decidible de nuevo."""

        live = from_event(event)
        current = self._items.get(live.key)
        if current is not None:
            same_turn = live.turn_id == current.turn_id and live.kind == current.kind
            live = replace(
                live,
                inbox_id=current.inbox_id,
                in_inbox=current.in_inbox,
                created_at=current.created_at,
                status=current.status if same_turn else STATUS_PENDING,
            )
        self._items[live.key] = live
        return live

    def apply_list(self, items: object, *, protected: frozenset[str] = frozenset()) -> ListDelta:
        """Reconcilia con la bandeja: la bandeja es la autoridad de lo que SIGUE pendiente."""

        if not isinstance(items, (list, tuple)):
            raise ValueError("approval.list.result sin items validos")
        parsed: dict[str, PendingApproval] = {}
        for raw in items:
            incoming = from_inbox(raw) if isinstance(raw, Mapping) else None
            if incoming is None or incoming.inbox_id in parsed:
                raise ValueError("approval.list.result contiene filas invalidas o repetidas")
            parsed[incoming.inbox_id] = incoming
        added: list[str] = []
        seen: set[str] = set()
        rows = {rid: row for rid, row in self._inbox_rows.items() if row.key in protected}
        for incoming in parsed.values():
            rows[incoming.inbox_id] = incoming
            seen.add(incoming.key)
            current = self._items.get(incoming.key)
            if current is None:
                self._items[incoming.key] = incoming
                added.append(incoming.key)
                continue
            if current.turn_id and current.kind != incoming.kind:
                continue
            self._items[incoming.key] = replace(
                current,
                source=incoming.source or current.source,
                inbox_id=incoming.inbox_id,
                in_inbox=True,
                created_at=incoming.created_at or current.created_at,
                summary=current.summary if current.turn_id else incoming.summary,
                kind=current.kind or incoming.kind,
                risk_class=current.risk_class or incoming.risk_class,
                risk_level=current.risk_level or incoming.risk_level,
            )
        removed = tuple(
            key
            for key, item in tuple(self._items.items())
            if key not in seen and key not in protected and (item.in_inbox or item.status == STATUS_SENDING)
        )
        for key in removed:
            self.remove(key)
        self._inbox_rows = rows
        return ListDelta(added=tuple(added), removed=removed)

    def mark_sending(self, key: str) -> PendingApproval | None:
        return self._replace(key, status=STATUS_SENDING, error="")

    def mark_error(self, key: str, text: str) -> PendingApproval | None:
        return self._replace(key, status=STATUS_PENDING, error=_text(text, 300))

    def reset_sending(self, *, protected: frozenset[str] = frozenset()) -> tuple[str, ...]:
        """Tras refrescar la bandeja, lo que sigue ahi vuelve a poder decidirse."""

        keys = tuple(key for key, item in self._items.items() if item.status == STATUS_SENDING and key not in protected)
        for key in keys:
            self._replace(key, status=STATUS_PENDING)
        return keys

    def apply_open_result(self, key: str, result: Mapping[str, Any]) -> PendingApproval | None:
        """Resultado de ``approval.action(open)``: solo el MCP aporta grant y token a teclear."""

        item = self._items.get(key)
        if item is None:
            return None
        if result.get("status") == "opened":
            return self._replace(key, status=STATUS_PENDING, error="")
        if result.get("status") != "approval_required":
            return item
        details = result.get("details")
        tool = _text(details.get("tool"), 120) if isinstance(details, Mapping) else ""
        return self._replace(
            key,
            grant_id=_text(result.get("approval_id"), 200),
            confirmation_token=_text(result.get("confirmation_token"), 300),
            expires_at=_text(result.get("expires_at"), 60),
            confirm_strict=True,
            status=STATUS_PENDING,
            error="",
            summary=f"MCP {tool}: {item.summary}" if tool and tool not in item.summary else item.summary,
        )

    def register_request(self, request_id: str, key: str, operation: str) -> None:
        self._requests[request_id] = (key, operation)

    def resolve_request(self, request_id: str) -> tuple[str, str] | None:
        return self._requests.pop(request_id, None)

    def _replace(self, key: str, **changes: Any) -> PendingApproval | None:
        item = self._items.get(key)
        if item is None:
            return None
        updated = replace(item, **changes)
        self._items[key] = updated
        return updated


def needs_typed_token(item: PendingApproval, *, approve: bool) -> bool:
    if item.source == SOURCE_MCP:
        return True  # el bridge exige grant y token tambien para rechazar
    return approve and item.confirm_strict


def matches_typed_token(item: PendingApproval, typed: str) -> bool:
    expected = item.confirmation_token
    if item.source == SOURCE_MCP:
        return bool(expected) and typed.strip() == expected  # el bridge compara literal
    return matches_strict_token(typed, expected)


def decision_request(
    item: PendingApproval, *, approve: bool, typed_token: str = "", active_conversation_id: str = ""
) -> tuple[str, dict[str, Any]]:
    """Request EXACTO que resuelve el pendiente (el mismo que envia Desktop)."""

    if not item.decidable:
        raise NotActionable(item.note)
    if needs_typed_token(item, approve=approve) and not matches_typed_token(item, typed_token):
        raise TokenMismatch("El token no coincide.")
    if item.source == SOURCE_MCP:
        return "approval.action", {
            "conversation_id": active_conversation_id or item.conversation_id,
            "operation": "approve" if approve else "reject",
            "approval_id": item.inbox_id,
            "grant_id": item.grant_id,
            "confirmation_token": typed_token.strip(),
        }
    fields: dict[str, Any] = {"conversation_id": item.conversation_id, "turn_id": item.turn_id}
    if item.job_id:
        fields["job_id"] = item.job_id
    if approve and item.confirm_strict:
        fields["token"] = typed_token
    return ("approve" if approve else "reject"), fields


def open_request(item: PendingApproval, *, active_conversation_id: str) -> tuple[str, dict[str, Any]]:
    if not item.needs_open:
        raise NotActionable(item.note or "La solicitud ya esta abierta.")
    return "approval.action", {
        "conversation_id": active_conversation_id or item.conversation_id,
        "operation": "open",
        "approval_id": item.inbox_id,
    }


def list_request(conversation_id: str) -> tuple[str, dict[str, Any]]:
    return "approval.list", {"conversation_id": conversation_id}
