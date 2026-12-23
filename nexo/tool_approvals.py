from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from uuid import uuid4

from nexo.approval_grants import action_payload_digest, scrub_reserved_approval_fields
from nexo.approval_tokens import matches_strict_token


@dataclass(frozen=True)
class PendingToolApproval:
    approval_id: str
    tool_name: str
    args: dict[str, object]
    payload_digest: str
    strict: bool
    confirmation_token: str
    expires_at: float


class ToolApprovalBroker:
    """Concesiones efimeras, ligadas y de un solo uso para tools directas.

    Los argumentos viven solo en memoria. El caller nunca puede convertir un
    ``approved`` incluido en JSON en autoridad; ese booleano lo inyecta la
    superficie despues de consumir una concesion exacta.
    """

    def __init__(self, *, ttl_seconds: float = 600.0, max_pending: int = 64) -> None:
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_pending = max(1, int(max_pending))
        self._lock = threading.RLock()
        self._pending: dict[str, PendingToolApproval] = {}

    def create(
        self,
        tool_name: str,
        args: dict[str, object],
        *,
        strict: bool,
        path_hint: str = "",
        confirmation_token: str = "",
    ) -> PendingToolApproval:
        safe_args = scrub_reserved_approval_fields(args)
        normalized_args = dict(safe_args) if isinstance(safe_args, dict) else {}
        approval_id = f"tool_approval_{uuid4().hex}"
        token = str(confirmation_token or "").strip()
        if strict and not token:
            token = f"{tool_name} {str(path_hint or approval_id).strip()}"
        pending = PendingToolApproval(
            approval_id=approval_id,
            tool_name=str(tool_name),
            args=normalized_args,
            payload_digest=action_payload_digest(action_type=tool_name, args=normalized_args),
            strict=bool(strict),
            confirmation_token=token,
            expires_at=time.monotonic() + self.ttl_seconds,
        )
        with self._lock:
            self._prune_locked()
            while len(self._pending) >= self.max_pending:
                oldest = min(self._pending.values(), key=lambda item: item.expires_at)
                self._pending.pop(oldest.approval_id, None)
            self._pending[approval_id] = pending
        return pending

    def consume(self, approval_id: str, *, confirmation_token: str = "") -> PendingToolApproval | None:
        normalized_id = str(approval_id or "").strip()
        with self._lock:
            self._prune_locked()
            pending = self._pending.get(normalized_id)
            if pending is None:
                return None
            if action_payload_digest(action_type=pending.tool_name, args=pending.args) != pending.payload_digest:
                self._pending.pop(normalized_id, None)
                return None
            if pending.strict and not matches_strict_token(confirmation_token, pending.confirmation_token):
                return None
            self._pending.pop(normalized_id, None)
            return pending

    def deny(self, approval_id: str) -> bool:
        with self._lock:
            self._prune_locked()
            return self._pending.pop(str(approval_id or "").strip(), None) is not None

    def _prune_locked(self) -> None:
        now = time.monotonic()
        self._pending = {
            approval_id: pending for approval_id, pending in self._pending.items() if pending.expires_at > now
        }
