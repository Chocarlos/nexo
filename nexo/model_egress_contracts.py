"""Validated manifests and approval snapshots for model egress."""

from __future__ import annotations

import re
from dataclasses import dataclass

from nexo.provider_egress import (
    _cloud_attachment_manifest_hash,
    _cloud_attempt_digest,
    _validated_cloud_destination,
    _validated_conversation_id,
    _validated_sha256,
    has_control_or_format,
    validate_cloud_manifest_identifier,
    validate_cloud_preview_metadata,
    validate_model_id,
    validate_provider_id,
)
from nexo.redaction import (
    CloudFallbackPreview,
    redact_sensitive_text,
)

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


_MEDIA_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")


_CLOUD_RETENTION = "request"


_CLOUD_DELIVERIES = frozenset({"inline", "files"})


_CLOUD_ATTACHMENT_FIELDS = frozenset(
    {
        "attachment_id",
        "conversation_id",
        "display_name",
        "size_bytes",
        "media_type",
        "destination",
        "retention",
        "delivery",
        "sha256",
        "content_digest",
    }
)


_CLOUD_APPROVAL_FIELDS = frozenset(
    {
        "schema_version",
        "approval_kind",
        "attempt_id",
        "selected_cloud_profile",
        "provider",
        "model",
        "conversation_id",
        "destination",
        "retention",
        "delivery",
        "attachment_manifest_hash",
        "payload_hash",
        "requested_alias",
        "failed_alias",
        "attachments",
        "attachment_count",
        "code_fragments",
        "secrets_detected",
        "estimated_tokens",
        "timeout_s",
        "cost_estimate",
        "wire_redacted",
        "approved",
        "approved_at",
        "status",
        # Lifecycle-owned terminal metadata is safe and ignored when parsing
        # the immutable approval snapshot.
        "grant_registered",
        "grant_attempt_id",
        "rejected_at",
        "job_id",
        "artifact_id",
        "artifact_digest",
        "approval_scope_digest",
        "grant_issued_at",
        "retry_binding_digest",
        "retry_committed_at",
    }
)


_CLOUD_APPROVAL_REQUIRED_FIELDS = frozenset(
    {
        "schema_version",
        "approval_kind",
        "attempt_id",
        "selected_cloud_profile",
        "provider",
        "model",
        "conversation_id",
        "destination",
        "retention",
        "delivery",
        "attachment_manifest_hash",
        "payload_hash",
        "requested_alias",
        "failed_alias",
        "attachments",
        "attachment_count",
        "code_fragments",
        "secrets_detected",
        "estimated_tokens",
        "timeout_s",
        "cost_estimate",
        "wire_redacted",
        "approved",
        "status",
    }
)


@dataclass(frozen=True)
class CloudAttachmentPreview:
    attachment_id: str
    conversation_id: str
    display_name: str
    size_bytes: int
    media_type: str
    destination: str
    retention: str
    delivery: str
    sha256: str

    def __post_init__(self) -> None:
        validate_cloud_manifest_identifier(self.attachment_id, field_name="attachment_id", max_length=256)
        _validated_conversation_id(self.conversation_id)
        name = self.display_name
        if not name or name != name.strip() or "/" in name or "\\" in name or has_control_or_format(name):
            raise ValueError("CloudAttachmentPreview.display_name invalido.")
        if redact_sensitive_text(name) != name:
            raise ValueError("CloudAttachmentPreview.display_name debe estar redactado.")
        if self.size_bytes < 0:
            raise ValueError("CloudAttachmentPreview.size_bytes invalido.")
        media_type = self.media_type
        if media_type != media_type.strip().lower() or not _MEDIA_TYPE_RE.fullmatch(media_type):
            raise ValueError("CloudAttachmentPreview.media_type invalido.")
        _validated_cloud_destination(self.destination)
        if self.retention != _CLOUD_RETENTION:
            raise ValueError("CloudAttachmentPreview.retention debe ser request.")
        if self.delivery not in _CLOUD_DELIVERIES:
            raise ValueError("CloudAttachmentPreview.delivery invalido.")
        if _validated_sha256(self.sha256) != self.sha256:
            raise ValueError("CloudAttachmentPreview.sha256 no esta normalizado.")

    @classmethod
    def from_dict(cls, payload: object) -> CloudAttachmentPreview:
        if not isinstance(payload, dict):
            raise ValueError("Manifest de adjunto cloud invalido.")
        if set(payload) != _CLOUD_ATTACHMENT_FIELDS:
            raise ValueError("Manifest de adjunto cloud contiene campos faltantes o no autorizados.")
        if any(
            not isinstance(payload.get(field), str)
            for field in (
                "attachment_id",
                "conversation_id",
                "display_name",
                "media_type",
                "destination",
                "retention",
                "delivery",
                "sha256",
                "content_digest",
            )
        ):
            raise ValueError("Manifest de adjunto cloud contiene tipos invalidos.")
        raw_sha256_field = payload["sha256"]
        raw_content_digest = payload["content_digest"]
        content_digest = raw_content_digest.strip().lower()
        if raw_content_digest != content_digest:
            raise ValueError("content_digest cloud no esta normalizado.")
        sha256_field = raw_sha256_field.strip().lower()
        sha256 = content_digest or sha256_field
        redacted_sha_field = raw_sha256_field.startswith("[REDACTED") and raw_sha256_field.endswith("]")
        if not redacted_sha_field and raw_sha256_field != sha256_field:
            raise ValueError("sha256 cloud no esta normalizado.")
        if sha256_field and not redacted_sha_field and content_digest and content_digest != sha256_field:
            raise ValueError("Manifest de adjunto cloud tiene hashes inconsistentes.")
        size_bytes = payload.get("size_bytes")
        if type(size_bytes) is not int:
            raise ValueError("Manifest de adjunto cloud tiene size_bytes invalido.")
        return cls(
            attachment_id=payload["attachment_id"],
            conversation_id=payload["conversation_id"],
            display_name=payload["display_name"],
            size_bytes=size_bytes,
            media_type=payload["media_type"],
            destination=payload["destination"],
            retention=payload["retention"],
            delivery=payload["delivery"],
            sha256=sha256,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "attachment_id": self.attachment_id,
            "conversation_id": self.conversation_id,
            "display_name": self.display_name,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "destination": self.destination,
            "retention": self.retention,
            "delivery": self.delivery,
            # UI preview compatibility; ``content_digest`` is the persistence-
            # safe alias because JobStore intentionally redacts a plain
            # ``sha256`` field.
            "sha256": self.sha256,
            "content_digest": self.sha256,
        }

    def render(self) -> str:
        return (
            f"- {self.display_name} [{self.conversation_id}/{self.attachment_id}] "
            f"({self.size_bytes} bytes, {self.media_type}) "
            f"→ {self.destination}; delivery={self.delivery}; retention={self.retention}"
        )


@dataclass(frozen=True)
class CloudFallbackApprovalRequest:
    attempt_id: str
    selected_cloud_profile: str
    provider: str
    model: str
    conversation_id: str
    destination: str
    retention: str
    delivery: str
    attachment_manifest_hash: str
    reason: str
    preview: CloudFallbackPreview
    payload_hash: str
    attachments: tuple[CloudAttachmentPreview, ...] = ()
    requested_alias: str = ""
    failed_alias: str = ""

    def __post_init__(self) -> None:
        _validated_conversation_id(self.conversation_id)
        destination = _validated_cloud_destination(self.destination)
        if destination != self.destination:
            raise ValueError("CloudFallbackApprovalRequest.destination no esta normalizado.")
        if self.retention != _CLOUD_RETENTION:
            raise ValueError("CloudFallbackApprovalRequest.retention debe ser request.")
        if self.delivery not in _CLOUD_DELIVERIES:
            raise ValueError("CloudFallbackApprovalRequest.delivery invalido.")
        if validate_provider_id(self.provider) != self.provider:
            raise ValueError("CloudFallbackApprovalRequest.provider no esta normalizado.")
        validate_model_id(self.model)
        if _validated_sha256(self.attachment_manifest_hash) != self.attachment_manifest_hash:
            raise ValueError("CloudFallbackApprovalRequest.attachment_manifest_hash invalido.")
        _validated_sha256(self.payload_hash)
        if not self.attempt_id or len(self.attempt_id) != 16:
            raise ValueError("CloudFallbackApprovalRequest.attempt_id invalido.")
        validate_cloud_manifest_identifier(
            self.selected_cloud_profile,
            field_name="selected_cloud_profile",
            max_length=128,
        )
        for field_name, value in (("requested_alias", self.requested_alias), ("failed_alias", self.failed_alias)):
            if value:
                validate_cloud_manifest_identifier(value, field_name=field_name, max_length=128)
        validate_cloud_preview_metadata(
            self.preview.cost_estimate,
            field_name="cost_estimate",
            required=False,
            max_length=160,
        )
        if len(self.attachments) > 64:
            raise ValueError("CloudFallbackApprovalRequest excede el maximo de adjuntos.")
        if len({attachment.attachment_id for attachment in self.attachments}) != len(self.attachments):
            raise ValueError("CloudFallbackApprovalRequest contiene attachment_id duplicado.")
        if self.attachments:
            if any(attachment.conversation_id != self.conversation_id for attachment in self.attachments):
                raise ValueError("Manifest cloud contiene un adjunto de otra conversacion.")
            if any(attachment.destination != self.destination for attachment in self.attachments):
                raise ValueError("Manifest cloud contiene destinos inconsistentes.")
            if any(attachment.retention != self.retention for attachment in self.attachments):
                raise ValueError("Manifest cloud contiene retenciones inconsistentes.")
            if any(attachment.delivery != self.delivery for attachment in self.attachments):
                raise ValueError("Manifest cloud no representa honestamente el delivery del lote.")
        elif self.delivery != "inline":
            raise ValueError("Cloud text-only requiere delivery=inline.")
        if self.attachment_manifest_hash != _cloud_attachment_manifest_hash(self.attachments):
            raise ValueError("attachment_manifest_hash no coincide con el manifest cloud.")
        expected_attempt = _cloud_attempt_digest(
            candidate_alias=self.selected_cloud_profile,
            provider=self.provider,
            model=self.model,
            payload_hash=self.payload_hash,
            conversation_id=self.conversation_id,
            destination=self.destination,
            retention=self.retention,
            delivery=self.delivery,
            attachment_manifest_hash=self.attachment_manifest_hash,
        )
        if self.attempt_id != expected_attempt:
            raise ValueError("CloudFallbackApprovalRequest.attempt_id no coincide con el manifest.")

    def to_dict(self) -> dict[str, object]:
        # Persist only decision metadata. Prompt content, filesystem paths,
        # credentials and rendered previews stay out of server-owned artifacts.
        return {
            "schema_version": 2,
            "approval_kind": "cloud_fallback",
            "attempt_id": self.attempt_id,
            "selected_cloud_profile": self.selected_cloud_profile,
            "provider": self.provider,
            "model": self.model,
            "conversation_id": self.conversation_id,
            "destination": self.destination,
            "retention": self.retention,
            "delivery": self.delivery,
            "attachment_manifest_hash": self.attachment_manifest_hash,
            "payload_hash": self.payload_hash,
            "requested_alias": self.requested_alias,
            "failed_alias": self.failed_alias,
            "attachments": [attachment.to_dict() for attachment in self.attachments],
            "attachment_count": len(self.attachments),
            "code_fragments": self.preview.code_fragments,
            "secrets_detected": self.preview.secrets_detected,
            "estimated_tokens": self.preview.estimated_tokens,
            "timeout_s": self.preview.timeout_s,
            "cost_estimate": self.preview.to_dict()["cost_estimate"],
            "wire_redacted": self.preview.wire_redacted,
            "approved": False,
            "status": "pending",
        }

    @classmethod
    def from_dict(cls, payload: object) -> CloudFallbackApprovalRequest:
        if not isinstance(payload, dict):
            raise ValueError("CloudFallbackApprovalRequest persistido invalido.")
        payload_fields = set(payload)
        if payload_fields - _CLOUD_APPROVAL_FIELDS or not _CLOUD_APPROVAL_REQUIRED_FIELDS <= payload_fields:
            raise ValueError("CloudFallbackApprovalRequest contiene campos faltantes o no autorizados.")
        if type(payload.get("schema_version")) is not int or payload["schema_version"] != 2:
            raise ValueError("Version de CloudFallbackApprovalRequest no soportada.")
        if str(payload.get("approval_kind", "")) != "cloud_fallback":
            raise ValueError("approval_kind cloud invalido.")
        raw_attachments = payload.get("attachments")
        if not isinstance(raw_attachments, list):
            raise ValueError("CloudFallbackApprovalRequest.attachments debe ser una lista.")
        if len(raw_attachments) > 64:
            raise ValueError("CloudFallbackApprovalRequest excede el maximo de adjuntos.")
        attachments = tuple(CloudAttachmentPreview.from_dict(item) for item in raw_attachments)
        if len({attachment.attachment_id for attachment in attachments}) != len(attachments):
            raise ValueError("CloudFallbackApprovalRequest contiene attachment_id duplicado.")
        metric_names = ("code_fragments", "secrets_detected", "estimated_tokens", "timeout_s")
        if any(type(payload.get(name)) is not int for name in metric_names):
            raise ValueError("Metricas de CloudFallbackApprovalRequest invalidas.")
        code_fragments = payload["code_fragments"]
        secrets_detected = payload["secrets_detected"]
        estimated_tokens = payload["estimated_tokens"]
        timeout_s = payload["timeout_s"]
        if min(code_fragments, secrets_detected, estimated_tokens, timeout_s) < 0:
            raise ValueError("Metricas de CloudFallbackApprovalRequest negativas.")
        if type(payload.get("attachment_count")) is not int or payload["attachment_count"] != len(attachments):
            raise ValueError("attachment_count no coincide con el manifest cloud.")
        if type(payload.get("approved")) is not bool or type(payload.get("wire_redacted")) is not bool:
            raise ValueError("Flags de CloudFallbackApprovalRequest invalidos.")
        status = payload.get("status")
        if status not in {
            "pending",
            "approved",
            "grant_issued",
            "retry_committed",
            "rejected",
            "failed",
            "cancelled",
        }:
            raise ValueError("status de CloudFallbackApprovalRequest invalido.")
        if not isinstance(payload.get("cost_estimate"), str):
            raise ValueError("cost_estimate de CloudFallbackApprovalRequest invalido.")
        reason = "cloud_fallback"
        return cls(
            attempt_id=payload["attempt_id"] if isinstance(payload["attempt_id"], str) else "",
            selected_cloud_profile=(
                payload["selected_cloud_profile"] if isinstance(payload["selected_cloud_profile"], str) else ""
            ),
            provider=payload["provider"] if isinstance(payload["provider"], str) else "",
            model=payload["model"] if isinstance(payload["model"], str) else "",
            conversation_id=payload["conversation_id"] if isinstance(payload["conversation_id"], str) else "",
            destination=payload["destination"] if isinstance(payload["destination"], str) else "",
            retention=payload["retention"] if isinstance(payload["retention"], str) else "",
            delivery=payload["delivery"] if isinstance(payload["delivery"], str) else "",
            attachment_manifest_hash=(
                payload["attachment_manifest_hash"] if isinstance(payload["attachment_manifest_hash"], str) else ""
            ),
            reason=reason,
            preview=CloudFallbackPreview(
                purpose=reason,
                code_fragments=code_fragments,
                file_paths=(),
                secrets_detected=secrets_detected,
                redacted_payload="",
                approved=payload["approved"],
                model=str(payload.get("model", "")).strip(),
                estimated_tokens=estimated_tokens,
                timeout_s=timeout_s,
                cost_estimate=payload["cost_estimate"],
                wire_redacted=payload["wire_redacted"],
            ),
            payload_hash=payload["payload_hash"] if isinstance(payload["payload_hash"], str) else "",
            attachments=attachments,
            requested_alias=payload["requested_alias"] if isinstance(payload["requested_alias"], str) else "",
            failed_alias=payload["failed_alias"] if isinstance(payload["failed_alias"], str) else "",
        )

    def render(self) -> str:
        lines = [
            "Cloud fallback requerido.",
            f"- conversacion: {self.conversation_id}",
            f"- destino: {self.destination}",
            f"- proveedor/modelo: {self.provider}:{self.model}",
            f"- delivery: {self.delivery}",
            f"- retencion: {self.retention}",
            f"- adjuntos: {len(self.attachments)}",
            f"- fragmentos de texto: {self.preview.code_fragments}",
            f"- tokens estimados: ~{self.preview.estimated_tokens}",
            f"- secretos detectados: {self.preview.secrets_detected}",
            f"- proposito: {redact_sensitive_text(self.reason, 500)}",
        ]
        if self.attachments:
            lines.append("Adjuntos a enviar:")
            lines.extend(attachment.render() for attachment in self.attachments)
        return "\n".join(lines)
