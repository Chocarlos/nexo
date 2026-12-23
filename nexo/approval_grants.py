from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

JsonDict = dict[str, Any]

# GAP-NEXO-005: TTL por defecto de un grant de aprobacion. Un grant se crea en el
# momento de la aprobacion humana y se consume poco despues; un TTL generoso (1h)
# no afecta flujos legitimos pero cierra el reuso indefinido (los grants se
# persisten en job.artifacts y sobreviven a restarts / resume_jobs).
DEFAULT_APPROVAL_GRANT_TTL_SECONDS = 3600


def _grant_ttl_seconds() -> int:
    raw = os.getenv("NEXO_APPROVAL_GRANT_TTL_SECONDS", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_APPROVAL_GRANT_TTL_SECONDS
    return value if value > 0 else DEFAULT_APPROVAL_GRANT_TTL_SECONDS


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso_plus_seconds(iso_ts: str, seconds: int) -> str:
    base = _parse_iso(iso_ts) or datetime.now(timezone.utc)
    nxt = base + timedelta(seconds=max(1, int(seconds)))
    return nxt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_expired(expires_at: object) -> bool:
    expiry = _parse_iso(expires_at)
    if expiry is None:
        return True
    now = datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc) >= expiry


RESERVED_APPROVAL_FIELDS = frozenset(
    {
        "approved",
        "approved_at",
        "approved_by",
        "approval",
        "approval_id",
        "approval_grant",
        "approval_token",
        "confirmation_token",
        "confirmed",
        "confirmed_at",
        "consent",
        "grant",
        "user_decision",
    }
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def contains_reserved_approval_field(value: object) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in RESERVED_APPROVAL_FIELDS:
                return True
            if contains_reserved_approval_field(item):
                return True
    if isinstance(value, list):
        return any(contains_reserved_approval_field(item) for item in value)
    return False


def reject_reserved_approval_fields(value: object, *, context: str = "payload") -> None:
    if contains_reserved_approval_field(value):
        raise ValueError(f"{context} contiene campos de aprobacion reservados")


def scrub_reserved_approval_fields(value: object) -> object:
    if isinstance(value, dict):
        return {
            str(key): scrub_reserved_approval_fields(item)
            for key, item in value.items()
            if str(key).strip().lower() not in RESERVED_APPROVAL_FIELDS
        }
    if isinstance(value, list):
        return [scrub_reserved_approval_fields(item) for item in value]
    if isinstance(value, tuple):
        return [scrub_reserved_approval_fields(item) for item in value]
    return value


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_text(value: object) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def action_payload_digest(*, action_type: str, args: object) -> str:
    payload = {
        "action_type": str(action_type or ""),
        "args": scrub_reserved_approval_fields(args if isinstance(args, dict) else {}),
    }
    return sha256_text(_canonical_json(payload))


def risk_decision_digest(*, risk_class: str, confirmation_policy: str, confirmation_token: str = "") -> str:
    payload = {
        "risk_class": str(risk_class or ""),
        "confirmation_policy": str(confirmation_policy or ""),
        "confirmation_token_hash": sha256_text(confirmation_token) if confirmation_token else "",
    }
    return sha256_text(_canonical_json(payload))


@dataclass(frozen=True)
class ApprovalGrant:
    grant_id: str
    job_id: str
    action_id: str
    action_type: str
    payload_digest: str
    risk_digest: str
    risk_class: str
    confirmation_policy: str
    issued_at: str
    nonce_hash: str
    expires_at: str = ""
    confirmation_token_hash: str = ""
    consumed: bool = False
    consumed_at: str = ""

    @classmethod
    def create(
        cls,
        *,
        job_id: str,
        action_id: str,
        action_type: str,
        args: object,
        risk_class: str,
        confirmation_policy: str,
        confirmation_token: str = "",
        ttl_seconds: int | None = None,
    ) -> ApprovalGrant:
        nonce = uuid4().hex
        issued = utc_now()
        if ttl_seconds is None:
            ttl = _grant_ttl_seconds()
        else:
            if isinstance(ttl_seconds, bool):
                raise ValueError("El TTL de ApprovalGrant debe ser positivo (> 0).")
            ttl = int(ttl_seconds)
            if ttl <= 0:
                raise ValueError("El TTL de ApprovalGrant debe ser positivo (> 0).")
        expires_at = _iso_plus_seconds(issued, ttl)
        return cls(
            grant_id=f"grant_{uuid4().hex[:12]}",
            job_id=str(job_id or ""),
            action_id=str(action_id or ""),
            action_type=str(action_type or ""),
            payload_digest=action_payload_digest(action_type=str(action_type or ""), args=args),
            risk_digest=risk_decision_digest(
                risk_class=str(risk_class or ""),
                confirmation_policy=str(confirmation_policy or ""),
                confirmation_token=str(confirmation_token or ""),
            ),
            risk_class=str(risk_class or ""),
            confirmation_policy=str(confirmation_policy or ""),
            confirmation_token_hash=sha256_text(confirmation_token) if confirmation_token else "",
            issued_at=issued,
            nonce_hash=sha256_text(nonce),
            expires_at=expires_at,
        )

    def to_dict(self) -> JsonDict:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: object) -> ApprovalGrant | None:
        if not isinstance(payload, dict):
            return None
        try:
            return cls(
                grant_id=str(payload.get("grant_id", "")),
                job_id=str(payload.get("job_id", "")),
                action_id=str(payload.get("action_id", "")),
                action_type=str(payload.get("action_type", "")),
                payload_digest=str(payload.get("payload_digest", "")),
                risk_digest=str(payload.get("risk_digest", "")),
                risk_class=str(payload.get("risk_class", "")),
                confirmation_policy=str(payload.get("confirmation_policy", "")),
                confirmation_token_hash=str(payload.get("confirmation_token_hash", "")),
                issued_at=str(payload.get("issued_at", "")),
                nonce_hash=str(payload.get("nonce_hash", "")),
                expires_at=str(payload.get("expires_at", "")),
                consumed=bool(payload.get("consumed", False)),
                consumed_at=str(payload.get("consumed_at", "")),
            )
        except (TypeError, ValueError):
            return None

    def consumed_copy(self) -> ApprovalGrant:
        return replace(self, consumed=True, consumed_at=utc_now())


def validate_approval_grant(
    grant_payload: object,
    *,
    job_id: str,
    action_id: str,
    action_type: str,
    args: object,
    risk_class: str,
    confirmation_policy: str,
    confirmation_token: str = "",
) -> tuple[bool, str]:
    grant = ApprovalGrant.from_dict(grant_payload)
    if grant is None:
        return False, "approval_grant_missing"
    if grant.consumed:
        return False, "approval_grant_consumed"
    if _is_expired(grant.expires_at):
        return False, "approval_grant_expired"
    if grant.job_id != str(job_id or ""):
        return False, "approval_grant_job_mismatch"
    if grant.action_id != str(action_id or ""):
        return False, "approval_grant_action_mismatch"
    if grant.action_type != str(action_type or ""):
        return False, "approval_grant_type_mismatch"
    expected_payload = action_payload_digest(action_type=action_type, args=args)
    if grant.payload_digest != expected_payload:
        return False, "approval_grant_payload_mismatch"
    expected_risk = risk_decision_digest(
        risk_class=risk_class,
        confirmation_policy=confirmation_policy,
        confirmation_token=confirmation_token,
    )
    if grant.risk_digest != expected_risk:
        return False, "approval_grant_risk_mismatch"
    return True, ""
