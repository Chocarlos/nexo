"""Grants per-accion no-adivinables para acciones confirm_strict sobre HTTP.

Reemplaza el token `confirm_strict` CONSTANTE compartido (proof-of-human-presence
publico) por un grant per-accion: no-adivinable (`secrets.token_urlsafe`),
single-use (se borra al redimir), con TTL corto, y ligado al DIGEST EXACTO de la
accion (kind + argv). Asi un grant emitido para `git worktree remove feature-x`
no puede ejecutar `remove feature-y` (sin replay cruzado), y un cliente que ya
tiene el Bearer aun necesita un ida-y-vuelta por accion en vez de una constante.

Local-first: el store vive en memoria por servidor. Un restart invalida las
confirmaciones pendientes, lo cual es fail-closed correcto (no persistimos una
autorizacion reutilizable en disco).
"""

from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from nexo.approval_grants import sha256_text

# TTL corto: la ventana de un confirm humano en un cliente HTTP. Mas generoso que
# esto solo alarga la vida de un grant sin redimir; mas corto rompe flujos lentos.
DEFAULT_HTTP_GRANT_TTL_SECONDS = 300
# Cota dura del store para que grants nunca redimidos no crezcan sin limite.
MAX_HTTP_GRANTS = 256


def http_action_digest(*, action_kind: str, argv: object) -> str:
    """Digest canonico de la accion exacta (kind + argv) al que se liga el grant."""
    items = list(argv) if isinstance(argv, (list, tuple)) else []
    payload = {"action_kind": str(action_kind or ""), "argv": [str(item) for item in items]}
    return sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


@dataclass
class _StoredGrant:
    action_kind: str
    action_digest: str
    expires_at: str


class HttpActionGrantStore:
    """Grants confirm_strict per-accion para HTTP: no-adivinable, single-use, TTL."""

    def __init__(self, *, ttl_seconds: int | None = None, max_grants: int = MAX_HTTP_GRANTS) -> None:
        self._ttl = int(ttl_seconds) if ttl_seconds and int(ttl_seconds) > 0 else DEFAULT_HTTP_GRANT_TTL_SECONDS
        self._max = max(1, int(max_grants))
        self._lock = threading.RLock()
        self._grants: dict[str, _StoredGrant] = {}

    def issue(self, *, action_kind: str, action_digest: str) -> dict[str, object]:
        with self._lock:
            self._prune_locked()
            if len(self._grants) >= self._max:
                self._evict_oldest_locked()
            grant_id = "hgrant_" + secrets.token_urlsafe(24)
            expires_at = _iso(_now() + timedelta(seconds=self._ttl))
            self._grants[grant_id] = _StoredGrant(
                action_kind=str(action_kind or ""),
                action_digest=str(action_digest or ""),
                expires_at=expires_at,
            )
            return {"grant_id": grant_id, "expires_at": expires_at, "ttl_seconds": self._ttl}

    def redeem(self, *, grant_id: str, action_kind: str, action_digest: str) -> tuple[bool, str]:
        gid = str(grant_id or "").strip()
        if not gid:
            return False, "http_grant_missing"
        with self._lock:
            grant = self._grants.get(gid)
            if grant is None:
                return False, "http_grant_unknown"
            if self._is_expired(grant.expires_at):
                self._grants.pop(gid, None)
                return False, "http_grant_expired"
            if grant.action_kind != str(action_kind or "") or grant.action_digest != str(action_digest or ""):
                # NO se consume ante mismatch: un grant valido para otra accion no
                # se quema por un intento de replay cruzado; caduca por TTL.
                return False, "http_grant_action_mismatch"
            # single-use: se elimina al redimir con exito.
            self._grants.pop(gid, None)
            return True, ""

    @staticmethod
    def _is_expired(expires_at: str) -> bool:
        expiry = _parse_iso(expires_at)
        if expiry is None:
            # Fail-closed: un expires_at ausente o no parseable (corrupcion interna)
            # se trata como expirado; un grant sin expiry valido NO se honra.
            return True
        return _now() >= expiry

    def _prune_locked(self) -> None:
        for gid in [gid for gid, grant in self._grants.items() if self._is_expired(grant.expires_at)]:
            self._grants.pop(gid, None)

    def _evict_oldest_locked(self) -> None:
        # dict preserva orden de insercion: los primeros son los mas viejos.
        overflow = len(self._grants) - self._max + 1
        for gid in list(self._grants.keys())[: max(1, overflow)]:
            self._grants.pop(gid, None)
