from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

from nexo.approval_grants import ApprovalGrant, validate_approval_grant
from nexo.conversation_scope import PermissionMode
from nexo.llm_providers.base import NonFallbackProviderError
from nexo.permission_policy import PermissionAction, PermissionModePolicy
from nexo.redaction import redact_sensitive_text

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]*(?:/[A-Za-z0-9][A-Za-z0-9._:+-]*)*$")
_MEDIA_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$")
_PURPOSE_RE = re.compile(r"^[\w][\w .-]{0,79}$", re.UNICODE)
_SAFE_API_PATH_RE = re.compile(r"^(?:|/|/(?:v[1-9][0-9]*|api)(?:/[A-Za-z0-9][A-Za-z0-9._~-]*)*)$")
_LOOPBACK_AUTHORITY_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?$", re.I)
_REMOTE_AUTHORITY_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])(?::([1-9][0-9]{0,4}))?$",
    re.I,
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def find_cloud_fallback_receipt(
    grants: object, *, job_id: str, attempt_id: str, action_args: object, consumed: bool
) -> tuple[int, ApprovalGrant, float] | None:
    """Encuentra el recibo único para el envío exacto y conserva su vencimiento original."""
    if not isinstance(grants, list):
        return None
    receipt: tuple[int, ApprovalGrant, float] | None = None
    for index, payload in enumerate(grants):
        grant = ApprovalGrant.from_dict(payload)
        if grant is None or grant.consumed != consumed or grant.action_id != f"cloud_fallback:{attempt_id}":
            continue
        valid, _reason = validate_approval_grant(
            replace(grant, consumed=False).to_dict(),
            job_id=job_id,
            action_id=grant.action_id,
            action_type="cloud_fallback",
            args=action_args,
            risk_class="network_cloud",
            confirmation_policy="confirm",
        )
        if not valid:
            continue
        try:
            expiry = datetime.fromisoformat(grant.expires_at.replace("Z", "+00:00"))
            if expiry.utcoffset() is None:
                return None
            deadline = expiry.timestamp()
        except (OverflowError, OSError, ValueError):
            return None
        if receipt is not None or deadline <= time.time():
            return None
        receipt = (index, grant, deadline)
    return receipt


def has_control_or_format(value: str) -> bool:
    return any(unicodedata.category(character) in {"Cc", "Cf", "Zl", "Zp"} for character in value)


def validate_cloud_manifest_identifier(value: str, *, field_name: str, max_length: int) -> str:
    raw = str(value or "")
    normalized = raw.strip()
    if (
        normalized != raw
        or not normalized
        or len(normalized) > max_length
        or has_control_or_format(normalized)
        or not _ID_RE.fullmatch(normalized)
        or (len(normalized) > 1 and normalized[1] == ":")
        or "://" in normalized
        or redact_sensitive_text(normalized) != normalized
    ):
        raise ValueError(f"{field_name} cloud invalido.")
    return normalized


def validate_cloud_preview_metadata(
    value: str,
    *,
    field_name: str,
    required: bool,
    max_length: int,
) -> str:
    raw = str(value or "")
    safe_cost = re.fullmatch(
        r"(?:no disponible \(sin tarifa configurada\)|(?:USD|EUR|GBP|\$|€|£) ?[0-9]+(?:\.[0-9]{1,6})?|[0-9]+(?:\.[0-9]{1,6})? ?(?:USD|EUR|GBP))",
        raw,
    )
    if (
        raw != raw.strip()
        or (required and not raw)
        or len(raw) > max_length
        or has_control_or_format(raw)
        or redact_sensitive_text(raw) != raw
        or "\\" in raw
        or (field_name == "cost_estimate" and bool(raw) and safe_cost is None)
    ):
        raise ValueError(f"{field_name} cloud invalido o no redactado.")
    return raw


def validate_provider_id(value: str) -> str:
    raw = str(value or "")
    if raw != raw.strip() or not _PROVIDER_RE.fullmatch(raw) or redact_sensitive_text(raw) != raw:
        raise ValueError("provider cloud invalido.")
    return raw.lower()


def validate_model_id(value: str) -> str:
    raw = str(value or "")
    lowered = raw.lower()
    if (
        raw != raw.strip()
        or len(raw) > 128
        or not _MODEL_RE.fullmatch(raw)
        or ".." in raw
        or ":/" in raw
        or "://" in raw
        or "\\" in raw
        or has_control_or_format(raw)
        or redact_sensitive_text(raw) != raw
        or re.search(r"(?:^|/)[A-Za-z]:/", raw)
        or re.search(r"(?:^|[/:])(?:https?|file|ftp|data|javascript|mailto|ssh|wss?):", lowered)
    ):
        raise ValueError("model cloud invalido.")
    return raw


def validate_cloud_destination(value: str) -> str:
    raw = str(value or "")
    if (
        not raw
        or raw != raw.strip()
        or len(raw) > 240
        or any(character.isspace() for character in raw)
        or "\\" in raw
        or "%" in raw
        or "@" in raw
        or "?" in raw
        or "#" in raw
        or has_control_or_format(raw)
        or redact_sensitive_text(raw) != raw
    ):
        raise ValueError("destination cloud invalido.")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("destination cloud tiene authority/port invalido.") from exc
    hostname = (parsed.hostname or "").lower()
    is_loopback_http = parsed.scheme == "http" and hostname in _LOOPBACK_HOSTS
    is_remote_https = parsed.scheme == "https" and hostname not in _LOOPBACK_HOSTS
    authority_pattern = _LOOPBACK_AUTHORITY_RE if is_loopback_http else _REMOTE_AUTHORITY_RE
    match = authority_pattern.fullmatch(parsed.netloc)
    raw_port = match.group(1) if match else None
    if (
        not (is_loopback_http or is_remote_https)
        or match is None
        or parsed.username is not None
        or parsed.password is not None
        or (raw_port is not None and (port is None or not 1 <= port <= 65535))
        or not _SAFE_API_PATH_RE.fullmatch(parsed.path)
        or parsed.path.startswith("//")
        or any(segment in {".", ".."} for segment in parsed.path.split("/"))
        or re.search(r"(?:^|/)[A-Za-z]:", parsed.path)
    ):
        raise ValueError("destination cloud no cumple el contrato seguro.")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", ""))


class EgressDisposition(str, Enum):
    ALLOW = "allow"
    APPROVAL_REQUIRED = "approval_required"
    BLOCK = "block"


@dataclass(frozen=True)
class EgressRequest:
    attachment_id: str
    conversation_id: str
    provider: str
    purpose: str
    retention: str
    permission_mode: PermissionMode
    model: str
    endpoint: str
    sha256: str
    size_bytes: int
    media_type: str
    display_name: str
    operation_id: str = ""
    delivery: str = "inline"

    def __post_init__(self) -> None:
        if not _ID_RE.fullmatch(self.attachment_id) or self.attachment_id != self.attachment_id.strip():
            raise ValueError("EgressRequest.attachment_id invalido.")
        if not _CONVERSATION_ID_RE.fullmatch(self.conversation_id):
            raise ValueError("EgressRequest.conversation_id invalido.")
        if validate_provider_id(self.provider) != self.provider:
            raise ValueError("EgressRequest.provider no esta normalizado.")
        validate_model_id(self.model)
        if validate_cloud_destination(self.endpoint) != self.endpoint:
            raise ValueError("EgressRequest.endpoint no esta normalizado.")
        if (
            self.purpose != self.purpose.strip()
            or not _PURPOSE_RE.fullmatch(self.purpose)
            or has_control_or_format(self.purpose)
            or redact_sensitive_text(self.purpose) != self.purpose
        ):
            raise ValueError("EgressRequest.purpose invalido.")
        if self.retention != "request":
            raise ValueError("EgressRequest.retention debe ser request.")
        if not isinstance(self.permission_mode, PermissionMode):
            raise ValueError("EgressRequest.permission_mode invalido.")
        if type(self.size_bytes) is not int or self.size_bytes <= 0:
            raise ValueError("EgressRequest.size_bytes debe ser positivo.")
        if len(self.sha256) != 64 or any(char not in "0123456789abcdef" for char in self.sha256):
            raise ValueError("EgressRequest.sha256 invalido.")
        name = self.display_name
        if (
            not name
            or name != name.strip()
            or len(name) > 255
            or "/" in name
            or "\\" in name
            or has_control_or_format(name)
            or redact_sensitive_text(name) != name
        ):
            raise ValueError("EgressRequest.display_name debe ser un nombre seguro.")
        if self.media_type != self.media_type.lower() or not _MEDIA_TYPE_RE.fullmatch(self.media_type):
            raise ValueError("EgressRequest.media_type invalido.")
        if self.delivery not in {"inline", "files"}:
            raise ValueError("EgressRequest.delivery invalido.")
        if self.operation_id and (
            self.operation_id != self.operation_id.strip()
            or not _ID_RE.fullmatch(self.operation_id)
            or len(self.operation_id) > 128
        ):
            raise ValueError("EgressRequest.operation_id invalido.")

    @property
    def request_id(self) -> str:
        canonical = "|".join(
            (
                self.attachment_id.strip(),
                self.conversation_id.strip(),
                self.provider.strip().lower(),
                self.model.strip(),
                self.endpoint.strip().lower(),
                self.purpose.strip(),
                self.retention.strip(),
                self.permission_mode.value,
                self.sha256.strip().lower(),
                str(self.size_bytes),
                self.media_type.strip().lower(),
                self.display_name.strip(),
                self.operation_id.strip(),
                self.delivery.strip().lower(),
            )
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]

    def to_dict(self) -> dict[str, object]:
        """Safe manifest for an approval UI; it never contains local paths."""

        return {
            "request_id": self.request_id,
            "attachment_id": self.attachment_id,
            "conversation_id": self.conversation_id,
            "provider": self.provider,
            "model": self.model,
            "destination": self.endpoint,
            "purpose": self.purpose,
            "retention": self.retention,
            # ``*_digest`` is a structural persistence field. A plain
            # ``sha256`` key is intentionally redacted by JobStore.
            "content_digest": self.sha256,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "display_name": self.display_name,
            "delivery": self.delivery,
            "permission_mode": self.permission_mode.value,
            "operation_id": self.operation_id,
        }

    @classmethod
    def from_dict(cls, payload: object) -> EgressRequest:
        if not isinstance(payload, dict):
            raise ValueError("Manifest de egress invalido.")
        if set(payload) != {
            "request_id",
            "attachment_id",
            "conversation_id",
            "provider",
            "model",
            "destination",
            "purpose",
            "retention",
            "content_digest",
            "size_bytes",
            "media_type",
            "display_name",
            "delivery",
            "permission_mode",
            "operation_id",
        }:
            raise ValueError("Manifest de egress contiene campos faltantes o inesperados.")
        raw_permission_mode = payload.get("permission_mode")
        if raw_permission_mode not in {mode.value for mode in PermissionMode}:
            raise ValueError("Manifest de egress contiene PermissionMode invalido.")
        size_bytes = payload.get("size_bytes")
        if type(size_bytes) is not int:
            raise ValueError("Manifest de egress contiene size_bytes invalido.")
        request = cls(
            attachment_id=payload["attachment_id"] if isinstance(payload["attachment_id"], str) else "",
            conversation_id=payload["conversation_id"] if isinstance(payload["conversation_id"], str) else "",
            provider=payload["provider"] if isinstance(payload["provider"], str) else "",
            purpose=payload["purpose"] if isinstance(payload["purpose"], str) else "",
            retention=payload["retention"] if isinstance(payload["retention"], str) else "",
            permission_mode=PermissionMode(raw_permission_mode),
            model=payload["model"] if isinstance(payload["model"], str) else "",
            endpoint=payload["destination"] if isinstance(payload["destination"], str) else "",
            sha256=payload["content_digest"] if isinstance(payload["content_digest"], str) else "",
            size_bytes=size_bytes,
            media_type=payload["media_type"] if isinstance(payload["media_type"], str) else "",
            display_name=payload["display_name"] if isinstance(payload["display_name"], str) else "",
            operation_id=payload["operation_id"] if isinstance(payload["operation_id"], str) else "",
            delivery=payload["delivery"] if isinstance(payload["delivery"], str) else "",
        )
        if request.to_dict() != payload:
            raise ValueError("Manifest de egress no es canonico o su request_id no coincide.")
        return request


@dataclass(frozen=True)
class EgressDecision:
    request_id: str
    disposition: EgressDisposition
    reason: str
    automatic: bool = False

    @property
    def allowed(self) -> bool:
        return self.disposition is EgressDisposition.ALLOW

    @property
    def requires_approval(self) -> bool:
        return self.disposition is EgressDisposition.APPROVAL_REQUIRED


@dataclass(frozen=True)
class EgressActivity:
    request_id: str
    operation_id: str
    provider: str
    attachment_id: str
    event: str
    remote_file_hash: str = ""
    detail: str = ""


class EgressDecisionPort(Protocol):
    def decide(self, request: EgressRequest) -> EgressDecision: ...

    def decide_many(self, requests: Sequence[EgressRequest]) -> tuple[EgressDecision, ...]: ...

    def record(self, activity: EgressActivity) -> None: ...

    def grant_many_once(
        self,
        request_ids: Sequence[str],
        *,
        ttl_seconds: float | None = None,
    ) -> tuple[str, ...]: ...

    def discard_many(self, request_ids: Sequence[str]) -> None: ...

    def revoke_many_fail_closed(self, request_ids: Sequence[str]) -> None: ...


class EgressApprovalRequired(NonFallbackProviderError):
    def __init__(
        self,
        requests: EgressRequest | Sequence[EgressRequest],
        decisions: EgressDecision | Sequence[EgressDecision],
    ) -> None:
        self.requests = (requests,) if isinstance(requests, EgressRequest) else tuple(requests)
        self.decisions = (decisions,) if isinstance(decisions, EgressDecision) else tuple(decisions)
        if not self.requests or not self.decisions:
            raise ValueError("EgressApprovalRequired requiere requests y decisions pendientes.")
        self.request = self.requests[0]
        self.decision = self.decisions[0]
        super().__init__(
            "El envio de adjuntos cloud requiere aprobacion explicita antes de contactar al provider "
            f"(pendientes={len(self.requests)}, request_id={self.decision.request_id}, "
            f"provider={self.request.provider})."
        )

    def manifests(self) -> tuple[dict[str, object], ...]:
        return tuple(request.to_dict() for request in self.requests)


class PermissionModeEgressDecisionPort:
    """Thread-safe one-shot gate suitable for bridge/runtime wiring.

    The port owns no conversation persistence. The caller supplies the current
    ``PermissionMode`` in every request and persists approvals in its own layer.
    """

    def __init__(
        self,
        activity_sink: Callable[[EgressActivity], None] | None = None,
        *,
        grant_ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        cloud_policy: Callable[[EgressRequest], bool] | None = None,
    ) -> None:
        self._activity_sink = activity_sink
        self._grant_ttl_seconds = max(1.0, float(grant_ttl_seconds))
        self._clock = clock
        # Fail closed until the root wires the canonical conversation/settings
        # policy. PermissionMode alone is not authorization for cloud access.
        self._cloud_policy = cloud_policy or (lambda _request: False)
        self._lock = threading.RLock()
        self._grants: dict[str, float] = {}
        self._revoked: dict[str, float] = {}
        self._activities: list[EgressActivity] = []

    def grant_once(self, request_id: str, *, ttl_seconds: float | None = None) -> None:
        self.grant_many_once((request_id,), ttl_seconds=ttl_seconds)

    def grant_many_once(
        self,
        request_ids: Sequence[str],
        *,
        ttl_seconds: float | None = None,
    ) -> tuple[str, ...]:
        normalized_ids = tuple(str(request_id or "").strip() for request_id in request_ids)
        if not normalized_ids or any(not request_id for request_id in normalized_ids):
            raise ValueError("request_id invalido.")
        if len(set(normalized_ids)) != len(normalized_ids):
            raise ValueError("request_ids duplicados.")
        effective_ttl = self._grant_ttl_seconds
        if ttl_seconds is not None:
            if isinstance(ttl_seconds, bool) or not math.isfinite(float(ttl_seconds)) or float(ttl_seconds) <= 0:
                raise ValueError("ttl_seconds debe ser finito y positivo (> 0).")
            effective_ttl = min(effective_ttl, float(ttl_seconds))
        with self._lock:
            expires_at = self._clock() + effective_ttl
            for request_id in normalized_ids:
                self._revoked.pop(request_id, None)
                self._grants[request_id] = expires_at
        return normalized_ids

    def discard(self, request_id: str) -> None:
        self.discard_many((request_id,))

    def discard_many(self, request_ids: Sequence[str]) -> None:
        with self._lock:
            for request_id in request_ids:
                normalized = str(request_id or "").strip()
                self._grants.pop(normalized, None)
                self._revoked.pop(normalized, None)

    def revoke_many_fail_closed(self, request_ids: Sequence[str]) -> None:
        """Deny residual grants until a new explicit grant replaces the tombstone."""

        normalized_ids = tuple(str(request_id or "").strip() for request_id in request_ids)
        if not normalized_ids or any(not request_id for request_id in normalized_ids):
            raise ValueError("request_id invalido para revocacion.")
        with self._lock:
            expires_at = self._clock() + self._grant_ttl_seconds
            for request_id in normalized_ids:
                self._grants.pop(request_id, None)
                self._revoked[request_id] = expires_at

    def decide(self, request: EgressRequest) -> EgressDecision:
        return self.decide_many((request,))[0]

    def decide_many(self, requests: Sequence[EgressRequest]) -> tuple[EgressDecision, ...]:
        batch = tuple(requests)
        if not batch:
            return ()
        prepared: list[tuple[EgressRequest, object | None, bool]] = []
        for request in batch:
            if not self._cloud_policy(request):
                prepared.append((request, None, True))
                continue
            permission = PermissionModePolicy(request.permission_mode).decide(
                PermissionAction.cloud_egress("provider_file_upload", sensitive=True)
            )
            prepared.append((request, permission, False))
        with self._lock:
            now = self._clock()
            expired = [request_id for request_id, expires_at in self._grants.items() if expires_at <= now]
            for request_id in expired:
                self._grants.pop(request_id, None)
            expired_revocations = [request_id for request_id, expires_at in self._revoked.items() if expires_at <= now]
            for request_id in expired_revocations:
                self._revoked.pop(request_id, None)
            decisions: list[EgressDecision] = []
            grant_ids: list[str] = []
            for request, permission, policy_blocked in prepared:
                request_id = request.request_id
                if policy_blocked:
                    decisions.append(EgressDecision(request_id, EgressDisposition.BLOCK, "cloud_policy_blocked"))
                    continue
                if request_id in self._revoked:
                    decisions.append(EgressDecision(request_id, EgressDisposition.BLOCK, "fail_closed_revoked"))
                    continue
                assert permission is not None
                if getattr(permission, "bypass_internal_sandbox", False):
                    decisions.append(
                        EgressDecision(
                            request_id,
                            EgressDisposition.ALLOW,
                            "automatic_policy",
                            automatic=True,
                        )
                    )
                    continue
                if self._grants.get(request_id, 0.0) >= now:
                    decisions.append(EgressDecision(request_id, EgressDisposition.ALLOW, "one_shot_approval"))
                    grant_ids.append(request_id)
                    continue
                reason = str(getattr(permission, "reason", "") or "cloud_egress_preview_required")
                decisions.append(EgressDecision(request_id, EgressDisposition.APPROVAL_REQUIRED, reason))
            commit_batch = all(decision.allowed for decision in decisions)
            for (request, _permission, _blocked), decision in zip(prepared, decisions, strict=True):
                if decision.disposition is EgressDisposition.BLOCK:
                    event = "policy_blocked"
                elif decision.automatic:
                    event = "automatic_allowed" if commit_batch else "automatic_ready"
                elif decision.allowed:
                    event = "approval_consumed" if commit_batch else "approval_ready"
                else:
                    event = "approval_required"
                self.record(_activity_for(request, event))
            if commit_batch:
                for request_id in grant_ids:
                    self._grants.pop(request_id, None)
            return tuple(decisions)

    def record(self, activity: EgressActivity) -> None:
        with self._lock:
            self._activities.append(activity)
        if self._activity_sink is not None:
            self._activity_sink(activity)

    def activities(self) -> tuple[EgressActivity, ...]:
        with self._lock:
            return tuple(self._activities)


def _activity_for(
    request: EgressRequest, event: str, *, detail: str = "", remote_file_hash: str = ""
) -> EgressActivity:
    return EgressActivity(
        request_id=request.request_id,
        operation_id=request.operation_id,
        provider=request.provider,
        attachment_id=request.attachment_id,
        event=event,
        remote_file_hash=remote_file_hash,
        detail=detail,
    )


def _validated_conversation_id(value: str) -> str:
    raw = str(value or "")
    normalized = raw.strip()
    if normalized != raw:
        raise ValueError("conversation_id cloud no esta normalizado.")
    if not _CONVERSATION_ID_RE.fullmatch(normalized):
        raise ValueError("conversation_id cloud invalido.")
    return normalized


def _validated_sha256(value: str) -> str:
    digest = str(value or "").strip().lower()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError("sha256 cloud invalido.")
    return digest


def _validated_cloud_destination(value: str) -> str:
    return validate_cloud_destination(value)


def _cloud_attempt_digest(
    *,
    candidate_alias: str,
    provider: str,
    model: str,
    payload_hash: str,
    conversation_id: str,
    destination: str,
    retention: str,
    delivery: str,
    attachment_manifest_hash: str,
) -> str:
    canonical = json.dumps(
        {
            "candidate_alias": str(candidate_alias).strip(),
            "attachment_manifest_hash": _validated_sha256(attachment_manifest_hash),
            "conversation_id": _validated_conversation_id(conversation_id),
            "delivery": str(delivery).strip().lower(),
            "destination": _validated_cloud_destination(destination),
            "model": str(model).strip(),
            "payload_hash": _validated_sha256(payload_hash),
            "provider": str(provider).strip().lower(),
            "retention": str(retention).strip().lower(),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _cloud_attachment_manifest_hash(attachments: Sequence[Any]) -> str:
    canonical = json.dumps(
        [
            {
                "attachment_id": attachment.attachment_id,
                "content_digest": attachment.sha256,
                "conversation_id": attachment.conversation_id,
                "delivery": attachment.delivery,
                "destination": attachment.destination,
                "display_name": attachment.display_name,
                "media_type": attachment.media_type,
                "retention": attachment.retention,
                "size_bytes": attachment.size_bytes,
            }
            for attachment in attachments
        ],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
