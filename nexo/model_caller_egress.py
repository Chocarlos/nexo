"""Cloud consent, grant lifecycle and outbound payload construction."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import threading
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from nexo.cloud_retry_store import CloudRetrySnapshot, CloudRetryStore
from nexo.egress_policy import EgressGrant, authorize_cloud_profile_egress
from nexo.jobs import AgentJob, JobStatus
from nexo.llm_providers.base import (
    AttachmentBinding,
    AttachmentContent,
    AttachmentDeliveryPort,
    ModelMessage,
    ModelMessageInput,
    NonFallbackProviderError,
    TextContent,
    ToolDefinition,
    ToolResultContent,
    add_exception_note_safely,
    attachment_content_key,
    normalize_model_messages,
)
from nexo.model_caller_routing import ModelRoutingSupport
from nexo.model_egress_contracts import (
    _CLOUD_DELIVERIES,
    _CLOUD_RETENTION,
    CloudAttachmentPreview,
    CloudFallbackApprovalRequest,
)
from nexo.models import (
    ModelProfile,
    is_cloud_egress_profile,
)
from nexo.ollama_client import ChatClientError
from nexo.provider_egress import (
    EgressApprovalRequired,
    EgressDecisionPort,
    EgressRequest,
    _cloud_attachment_manifest_hash,
    _cloud_attempt_digest,
    _validated_cloud_destination,
    _validated_conversation_id,
    _validated_sha256,
    find_cloud_fallback_receipt,
    validate_cloud_manifest_identifier,
    validate_provider_id,
)
from nexo.redaction import (
    build_cloud_fallback_preview,
    redact_keyed_payload,
    redact_sensitive_text,
)

_PROVIDER_EGRESS_REQUIRED_FIELDS = frozenset(
    {
        "schema_version",
        "approval_kind",
        "status",
        "artifact_id",
        "job_id",
        "provider",
        "conversation_id",
        "attempt_id",
        "batch_fingerprint_digest",
        "batch_digest",
        "manifests",
        "created_at_epoch",
        "expires_at_epoch",
    }
)


_PROVIDER_EGRESS_LIFECYCLE_FIELDS = frozenset(
    {
        "approved_at_epoch",
        "consumed_at_epoch",
        "consumption_discard_error",
        "consumption_discard_status",
        "consumption_failed_at_epoch",
        "expired_at_epoch",
        "expiry_discard_error",
        "expiry_discard_status",
        "grant_failed_at_epoch",
        "grant_issued_at_epoch",
        "rejected_at_epoch",
        "rejection_discard_error",
        "rejection_discard_status",
        "rollback_status",
    }
)


class CloudFallbackApprovalRequired(ChatClientError):
    def __init__(
        self,
        request: CloudFallbackApprovalRequest,
        retry_snapshot: CloudRetrySnapshot | None = None,
    ) -> None:
        self.request = request
        self.retry_snapshot = retry_snapshot
        super().__init__(
            "Cloud fallback requiere aprobacion explicita antes de egress "
            f"(attempt_id={request.attempt_id}, provider={request.provider}:{request.model})."
        )


def _redact_tool_arguments(arguments: str) -> str:
    """Redacta las cadenas de los argumentos de una llamada sin romper el JSON del wire."""
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return redact_sensitive_text(arguments)
    return json.dumps(redact_keyed_payload(parsed), ensure_ascii=False)


def _first_control_exception(errors: Sequence[BaseException]) -> BaseException | None:
    return next((error for error in errors if not isinstance(error, Exception)), None)


def _safe_base_exception_category(error: BaseException) -> str:
    if isinstance(error, KeyboardInterrupt):
        return "keyboard_interrupt"
    if isinstance(error, SystemExit):
        return "system_exit"
    if isinstance(error, GeneratorExit):
        return "generator_exit"
    if isinstance(error, Exception):
        return "exception"
    return "base_exception"


class ModelEgressSupport(ModelRoutingSupport):
    """Cloud consent, grant lifecycle and outbound payload construction."""

    if TYPE_CHECKING:
        _cloud_egress_grants: dict[str, dict[str, object]]
        _cloud_grants_lock: threading.RLock
        _provider_egress_artifacts_lock: threading.RLock
        attachment_port: AttachmentDeliveryPort | None
        egress_port: EgressDecisionPort | None

    def stage_cloud_fallback_approval_from_job(
        self,
        job: AgentJob,
        request: CloudFallbackApprovalRequest,
        *,
        retry_snapshot: CloudRetrySnapshot | None = None,
        retry_store: CloudRetryStore | None = None,
    ) -> str:
        """Bind a pending cloud approval snapshot to one server-owned Job."""

        if (
            not isinstance(job, AgentJob)
            or not isinstance(request, CloudFallbackApprovalRequest)
            or job.status != JobStatus.AWAITING_APPROVAL.value
            or not job.requires_approval
            or self._cloud_conversation_id(required=False) != request.conversation_id
        ):
            return ""
        with self._cloud_grants_lock:
            initial_payload = request.to_dict()
            current_payload = job.artifacts.get("cloud_fallback_approval")
            pending_action = job.artifacts.get("pending_action")
            try:
                persisted_request = CloudFallbackApprovalRequest.from_dict(current_payload)
            except (TypeError, ValueError):
                return ""
            if (
                not isinstance(current_payload, dict)
                or set(current_payload) != set(initial_payload)
                or persisted_request.to_dict() != initial_payload
                or pending_action != self.cloud_fallback_pending_action(request)
            ):
                return ""
            raw_actions = job.artifacts.get("actions")
            if raw_actions not in (None, []):
                return ""
            artifact_id = secrets.token_hex(16)
            approval_scope_digest = self._cloud_fallback_action_scope_digest(
                artifact_id=artifact_id,
                job_id=job.job_id,
                request=request,
            )
            action_args = self._cloud_fallback_action_args(
                request,
                approval_scope_digest=approval_scope_digest,
            )
            canonical_action = {
                "action_id": f"cloud_fallback:{request.attempt_id}",
                "action_type": "cloud_fallback",
                "status": "awaiting_approval",
                "requires_confirmation": True,
                "risk_class": "network_cloud",
                "confirmation_policy": "confirm",
                "args": action_args,
            }
            payload = dict(initial_payload)
            payload["job_id"] = job.job_id
            payload["artifact_id"] = artifact_id
            payload["approval_scope_digest"] = approval_scope_digest
            payload["artifact_digest"] = self._cloud_fallback_artifact_digest(
                artifact_id=artifact_id,
                job_id=job.job_id,
                request=request,
            )
            if retry_snapshot is not None or retry_store is not None:
                if retry_snapshot is None or retry_store is None:
                    return ""
                if (
                    retry_snapshot.attempt_id != request.attempt_id
                    or retry_snapshot.conversation_id != request.conversation_id
                    or retry_snapshot.selected_cloud_profile != request.selected_cloud_profile
                ):
                    return ""
                try:
                    retry_fingerprint = retry_store.save(job.job_id, retry_snapshot)
                except (OSError, TypeError, ValueError):
                    return ""
                payload["retry_binding_digest"] = retry_fingerprint
            job.artifacts["cloud_fallback_approval"] = payload
            job.artifacts["pending_action"] = {
                **canonical_action,
                "confirmation_token": "",
            }
            job.artifacts["actions"] = [canonical_action]
        return request.attempt_id

    @staticmethod
    def cloud_profile_fingerprint(profile: ModelProfile) -> str:
        """Fingerprint de toda configuracion capaz de cambiar el wire request."""

        payload = {
            "provider": profile.provider,
            "model": profile.model,
            "alias": profile.alias,
            "enabled": profile.enabled,
            "base_url": profile.base_url,
            "api_key_env": profile.api_key_env,
            "max_context_tokens": profile.max_context_tokens,
            "reserved_reasoning_tokens": profile.reserved_reasoning_tokens,
            "max_output_tokens": profile.max_output_tokens,
            "prompt_profile": profile.prompt_profile,
            "supports_prompt_caching": profile.supports_prompt_caching,
            "prompt_cache_header": profile.prompt_cache_header,
            "performance_profile": profile.performance_profile,
            "advanced": profile.advanced,
        }
        try:
            canonical = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("El perfil cloud no es serializable de forma canonica") from exc
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def cloud_fallback_pending_action(cls, request: CloudFallbackApprovalRequest) -> dict[str, object]:
        """Return the exact safe pending-action contract the root must persist."""

        if not isinstance(request, CloudFallbackApprovalRequest):
            raise TypeError("request cloud invalido.")
        return cls._cloud_fallback_pending_action(request)

    def grant_cloud_fallback_once_from_job(self, job: object) -> str:
        if not isinstance(job, AgentJob):
            return ""
        if job.status != JobStatus.RUNNING.value or job.requires_approval:
            return ""
        approval = job.artifacts.get("cloud_fallback_approval")
        if not isinstance(approval, dict):
            return ""
        with self._cloud_grants_lock:
            if (
                str(approval.get("status", "")).strip().lower() != "approved"
                or approval.get("approved") is not True
                or not str(approval.get("approved_at", "")).strip()
                or str(approval.get("job_id", "")) != job.job_id
                or "grant_registered" in approval
                or "grant_attempt_id" in approval
            ):
                return ""
            artifact_id = str(approval.get("artifact_id", ""))
            if len(artifact_id) != 32 or any(character not in "0123456789abcdef" for character in artifact_id):
                return ""
            try:
                request = CloudFallbackApprovalRequest.from_dict(approval)
            except (TypeError, ValueError):
                return ""
            if request.conversation_id != self._cloud_conversation_id(required=False):
                return ""
            expected_artifact_digest = self._cloud_fallback_artifact_digest(
                artifact_id=artifact_id,
                job_id=job.job_id,
                request=request,
            )
            if str(approval.get("artifact_digest", "")) != expected_artifact_digest:
                return ""
            expected_scope_digest = self._cloud_fallback_action_scope_digest(
                artifact_id=artifact_id,
                job_id=job.job_id,
                request=request,
            )
            if str(approval.get("approval_scope_digest", "")) != expected_scope_digest:
                return ""
            action_args = self._cloud_fallback_action_args(
                request,
                approval_scope_digest=expected_scope_digest,
            )
            raw_grants = job.artifacts.get("approval_grants")
            receipt = find_cloud_fallback_receipt(
                raw_grants, job_id=job.job_id, attempt_id=request.attempt_id, action_args=action_args, consumed=False
            )
            if receipt is None or not isinstance(raw_grants, list):
                return ""
            matching_grant_index, matching_grant, expires_at = receipt
            grant_id = self._register_cloud_fallback_grant(request, expires_at=expires_at)
            if not grant_id:
                return ""
            raw_grants[matching_grant_index] = matching_grant.consumed_copy().to_dict()
            approval["status"] = "grant_issued"
            approval["grant_registered"] = True
            approval["grant_attempt_id"] = grant_id
            approval["grant_issued_at"] = time.time()
            return grant_id

    def stage_provider_egress_approval_from_job(
        self,
        job: AgentJob,
        approval_required: EgressApprovalRequired,
        *,
        ttl_seconds: float = 300.0,
    ) -> str:
        """Create the canonical pending artifact directly on a real server Job."""

        if (
            not isinstance(job, AgentJob)
            or job.status != JobStatus.AWAITING_APPROVAL.value
            or not job.requires_approval
        ):
            return ""
        requests = tuple(approval_required.requests)
        if not requests:
            return ""
        provider = requests[0].provider.strip().lower()
        conversation_id = requests[0].conversation_id.strip()
        attempt_id = requests[0].operation_id.strip()
        if not provider or not conversation_id or not attempt_id:
            return ""
        if not self._provider_egress_owner_matches(conversation_id):
            return ""
        if len(requests) > 64 or len({request.attachment_id for request in requests}) != len(requests):
            return ""
        if any(
            request.provider.strip().lower() != provider
            or request.conversation_id.strip() != conversation_id
            or request.operation_id.strip() != attempt_id
            for request in requests
        ):
            return ""
        manifests = [request.to_dict() for request in requests]
        batch_fingerprint_digest = self._provider_egress_batch_fingerprint(
            job_id=job.job_id,
            provider=provider,
            conversation_id=conversation_id,
            attempt_id=attempt_id,
            manifests=manifests,
        )
        with self._provider_egress_artifacts_lock:
            existing = job.artifacts.get("provider_egress_approval")
            if isinstance(existing, dict):
                existing_status = str(existing.get("status", "")).strip().lower()
                if existing_status not in {"consumed", "rejected", "expired", "grant_failed"}:
                    if str(existing.get("batch_fingerprint_digest", "")) != batch_fingerprint_digest:
                        return ""
                    return str(existing.get("batch_digest", ""))
            artifact_id = secrets.token_hex(16)
            batch_digest = self._provider_egress_approval_digest(
                artifact_id=artifact_id,
                batch_fingerprint=batch_fingerprint_digest,
            )
            now = time.time()
            artifact: dict[str, object] = {
                "schema_version": 2,
                "approval_kind": "provider_egress",
                "status": "pending",
                "artifact_id": artifact_id,
                "job_id": job.job_id,
                "provider": provider,
                "conversation_id": conversation_id,
                "attempt_id": attempt_id,
                "batch_fingerprint_digest": batch_fingerprint_digest,
                "batch_digest": batch_digest,
                "manifests": manifests,
                "created_at_epoch": now,
                "expires_at_epoch": now + max(1.0, float(ttl_seconds)),
            }
            job.artifacts["provider_egress_approval"] = artifact
        return batch_digest

    def approve_provider_egress_from_job(self, job: AgentJob, *, batch_digest: str) -> bool:
        """Transition a canonical pending artifact to approved under the caller lock."""

        if (
            not isinstance(job, AgentJob)
            or job.status != JobStatus.RUNNING.value
            or not job.approved_at
            or job.requires_approval
        ):
            return False
        with self._provider_egress_artifacts_lock:
            loaded = self._provider_egress_artifact(job, allowed_statuses={"pending"})
            if loaded is None or loaded[3] != str(batch_digest or ""):
                return False
            artifact = loaded[0]
            artifact["status"] = "approved"
            artifact["approved_at_epoch"] = time.time()
            return True

    def grant_provider_egress_once_from_job(self, job: AgentJob) -> tuple[str, ...]:
        """Issue one in-process grant from an approved, fingerprinted real Job artifact."""

        if self.egress_port is None or not isinstance(job, AgentJob):
            return ()
        if job.status != JobStatus.RUNNING.value or not job.approved_at or job.requires_approval:
            return ()
        with self._provider_egress_artifacts_lock:
            loaded = self._provider_egress_artifact(job, allowed_statuses={"approved"})
            if loaded is None:
                return ()
            artifact, _requests, request_ids, _batch_digest = loaded
            expires_at = artifact.get("expires_at_epoch")
            if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
                return ()
            remaining_ttl = float(expires_at) - time.time()
            if remaining_ttl <= 0:
                artifact["status"] = "expired"
                artifact["expired_at_epoch"] = time.time()
                return ()
            artifact["status"] = "grant_issued"
            artifact["grant_issued_at_epoch"] = time.time()
            try:
                granted = self.egress_port.grant_many_once(request_ids, ttl_seconds=remaining_ttl)
                if tuple(granted) != request_ids:
                    raise RuntimeError("EgressDecisionPort devolvio un grant batch incompleto.")
            except BaseException as exc:
                rollback_errors, rollback_completed = self._discard_provider_grants_fail_safe(request_ids)
                artifact["status"] = "grant_failed"
                artifact["grant_failed_at_epoch"] = time.time()
                if rollback_errors:
                    artifact["rollback_status"] = (
                        "completed_after_interruption" if rollback_completed else "discard_failed"
                    )
                    add_exception_note_safely(exc, "El rollback del grant provider-egress tambien fallo.")
                elif rollback_completed:
                    artifact["rollback_status"] = "completed"
                if not isinstance(exc, Exception):
                    raise
                return ()
            return request_ids

    def reject_provider_egress_from_job(self, job: AgentJob) -> tuple[str, ...]:
        """Revoke a pending/unconsumed batch and leave a terminal rejection tombstone."""

        if self.egress_port is None or not isinstance(job, AgentJob):
            return ()
        with self._provider_egress_artifacts_lock:
            loaded = self._provider_egress_artifact(
                job,
                allowed_statuses={"pending", "approved", "grant_issued"},
                allow_expired=True,
            )
            if loaded is None:
                return ()
            artifact, _requests, request_ids, _batch_digest = loaded
            artifact["status"] = "rejected"
            artifact["rejected_at_epoch"] = time.time()
            discard_errors, discard_completed = self._discard_provider_grants_fail_safe(request_ids)
            if discard_errors:
                artifact["rejection_discard_status"] = "completed_after_interruption" if discard_completed else "failed"
                artifact["rejection_discard_error"] = _safe_base_exception_category(discard_errors[0])
                control_error = _first_control_exception(discard_errors)
                if control_error is not None:
                    raise control_error
                return ()
            artifact["rejection_discard_status"] = "completed"
            return request_ids

    def mark_provider_egress_consumed_from_job(self, job: AgentJob) -> bool:
        """Mark a successfully retried batch terminal; root persists the updated Job."""

        if not isinstance(job, AgentJob):
            return False
        with self._provider_egress_artifacts_lock:
            loaded = self._provider_egress_artifact(
                job,
                allowed_statuses={"grant_issued"},
                allow_expired=True,
            )
            if loaded is None:
                return False
            artifact, _requests, request_ids, _batch_digest = loaded
            if self.egress_port is None:
                return False
            discard_errors, discard_completed = self._discard_provider_grants_fail_safe(request_ids)
            if discard_errors:
                artifact["status"] = "consumed" if discard_completed else "consumption_failed"
                terminal_at = time.time()
                if discard_completed:
                    artifact["consumed_at_epoch"] = terminal_at
                else:
                    artifact["consumption_failed_at_epoch"] = terminal_at
                artifact["consumption_discard_status"] = (
                    "completed_after_interruption" if discard_completed else "failed"
                )
                artifact["consumption_discard_error"] = _safe_base_exception_category(discard_errors[0])
                control_error = _first_control_exception(discard_errors)
                if control_error is not None:
                    raise control_error
                return False
            artifact["status"] = "consumed"
            artifact["consumed_at_epoch"] = time.time()
            artifact["consumption_discard_status"] = "completed"
            return True

    def _provider_egress_artifact(
        self,
        job: AgentJob,
        *,
        allowed_statuses: set[str],
        allow_expired: bool = False,
    ) -> tuple[dict[str, object], tuple[EgressRequest, ...], tuple[str, ...], str] | None:
        artifact = job.artifacts.get("provider_egress_approval")
        if not isinstance(artifact, dict):
            return None
        artifact_fields = set(artifact)
        if not _PROVIDER_EGRESS_REQUIRED_FIELDS <= artifact_fields or artifact_fields - (
            _PROVIDER_EGRESS_REQUIRED_FIELDS | _PROVIDER_EGRESS_LIFECYCLE_FIELDS
        ):
            return None
        if type(artifact.get("schema_version")) is not int or artifact["schema_version"] != 2:
            return None
        if str(artifact.get("approval_kind", "")) != "provider_egress":
            return None
        if str(artifact.get("job_id", "")) != job.job_id:
            return None
        status = str(artifact.get("status", "")).strip().lower()
        if status not in allowed_statuses:
            return None
        provider = artifact.get("provider")
        conversation_id = artifact.get("conversation_id")
        attempt_id = artifact.get("attempt_id")
        raw_manifests = artifact.get("manifests")
        if (
            not isinstance(provider, str)
            or not isinstance(conversation_id, str)
            or not isinstance(attempt_id, str)
            or not isinstance(raw_manifests, list)
            or not 1 <= len(raw_manifests) <= 64
        ):
            return None
        try:
            provider_is_canonical = validate_provider_id(provider) == provider
            conversation_is_canonical = _validated_conversation_id(conversation_id) == conversation_id
            attempt_is_canonical = (
                validate_cloud_manifest_identifier(attempt_id, field_name="attempt_id", max_length=128) == attempt_id
            )
        except ValueError:
            return None
        if (
            not provider_is_canonical
            or not conversation_is_canonical
            or not attempt_is_canonical
            or not self._provider_egress_owner_matches(conversation_id)
        ):
            return None
        try:
            requests = tuple(EgressRequest.from_dict(manifest) for manifest in raw_manifests)
        except (TypeError, ValueError):
            return None
        if not requests:
            return None
        request_ids: list[str] = []
        for manifest, request in zip(raw_manifests, requests, strict=True):
            if (
                not isinstance(manifest, dict)
                or manifest != request.to_dict()
                or request.provider.strip().lower() != provider
                or request.conversation_id.strip() != conversation_id
                or request.operation_id.strip() != attempt_id
                or str(manifest.get("request_id", "")) != request.request_id
            ):
                return None
            request_ids.append(request.request_id)
        normalized_ids = tuple(request_ids)
        if len(set(normalized_ids)) != len(normalized_ids):
            return None
        expected_fingerprint = self._provider_egress_batch_fingerprint(
            job_id=job.job_id,
            provider=provider,
            conversation_id=conversation_id,
            attempt_id=attempt_id,
            manifests=raw_manifests,
        )
        if str(artifact.get("batch_fingerprint_digest", "")) != expected_fingerprint:
            return None
        artifact_id = str(artifact.get("artifact_id", "")).strip()
        if len(artifact_id) != 32 or any(char not in "0123456789abcdef" for char in artifact_id):
            return None
        expected_digest = self._provider_egress_approval_digest(
            artifact_id=artifact_id,
            batch_fingerprint=expected_fingerprint,
        )
        if str(artifact.get("batch_digest", "")) != expected_digest:
            return None
        created_at = artifact.get("created_at_epoch")
        expires_at = artifact.get("expires_at_epoch")
        if (
            isinstance(created_at, bool)
            or not isinstance(created_at, (int, float))
            or isinstance(expires_at, bool)
            or not isinstance(expires_at, (int, float))
            or not math.isfinite(created_at)
            or not math.isfinite(expires_at)
            or created_at <= 0
            or expires_at < created_at
        ):
            return None
        for field_name in artifact_fields & _PROVIDER_EGRESS_LIFECYCLE_FIELDS:
            value = artifact[field_name]
            if field_name.endswith("_at_epoch") and (
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0
            ):
                return None
        if not allow_expired and expires_at < time.time():
            artifact["status"] = "expired"
            artifact["expired_at_epoch"] = time.time()
            if self.egress_port is not None:
                discard_errors, discard_completed = self._discard_provider_grants_fail_safe(normalized_ids)
                if discard_errors:
                    artifact["expiry_discard_status"] = (
                        "completed_after_interruption" if discard_completed else "failed"
                    )
                    artifact["expiry_discard_error"] = _safe_base_exception_category(discard_errors[0])
                    control_error = _first_control_exception(discard_errors)
                    if control_error is not None:
                        raise control_error
            return None
        return artifact, requests, normalized_ids, expected_digest

    def _provider_egress_owner_matches(self, conversation_id: str) -> bool:
        """Bind provider egress to the caller's active scope when one exists.

        Lightweight unit fakes historically omit a resolver; production
        composition always supplies one. If a resolver is present, absence or
        mismatch fails closed.
        """

        resolver = getattr(self, "permission_scope_resolver", None)
        if resolver is None:
            return False
        scope = getattr(resolver, "conversation_scope", None)
        return bool(scope is not None and getattr(scope, "conversation_id", "") == conversation_id)

    def _discard_provider_grants_fail_safe(
        self,
        request_ids: Sequence[str],
    ) -> tuple[tuple[BaseException, ...], bool]:
        """Revoke atomically before cleanup so no residual grant is consumable."""

        assert self.egress_port is not None
        errors: list[BaseException] = []
        revoked = False
        try:
            # The concrete port installs the tombstone and removes grants under
            # its own lock. This must precede any fallible cleanup attempt.
            self.egress_port.revoke_many_fail_closed(request_ids)
            revoked = True
        except BaseException as exc:
            errors.append(exc)
        for _attempt in range(2):
            try:
                self.egress_port.discard_many(request_ids)
                return tuple(errors), True
            except BaseException as exc:
                errors.append(exc)
        return tuple(errors), revoked

    @staticmethod
    def _provider_egress_batch_fingerprint(
        *,
        job_id: str,
        provider: str,
        conversation_id: str,
        attempt_id: str,
        manifests: Sequence[dict[str, object]],
    ) -> str:
        canonical = json.dumps(
            {
                "job_id": str(job_id),
                "provider": str(provider).strip().lower(),
                "conversation_id": str(conversation_id),
                "attempt_id": str(attempt_id),
                "manifests": list(manifests),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _provider_egress_approval_digest(*, artifact_id: str, batch_fingerprint: str) -> str:
        canonical = f"provider-egress-v2|{artifact_id}|{batch_fingerprint}"
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def grant_cloud_fallback_once(self, approval: CloudFallbackApprovalRequest | dict[str, object]) -> str:
        """Deprecated unsafe seam: grants require a staged, approved AgentJob."""

        del approval
        return ""

    def _register_cloud_fallback_grant(self, request: CloudFallbackApprovalRequest, *, expires_at: float) -> str:
        if self._cloud_conversation_id(required=False) != request.conversation_id or expires_at <= time.time():
            return ""
        with self._cloud_grants_lock:
            if request.attempt_id in self._cloud_egress_grants:
                return ""
            self._cloud_egress_grants[request.attempt_id] = {
                "attempt_id": request.attempt_id,
                "selected_cloud_profile": request.selected_cloud_profile,
                "provider": request.provider,
                "model": request.model,
                "conversation_id": request.conversation_id,
                "destination": request.destination,
                "retention": request.retention,
                "delivery": request.delivery,
                "attachment_manifest_hash": request.attachment_manifest_hash,
                "payload_hash": request.payload_hash,
                "expires_at_epoch": expires_at,
                "consumed": False,
            }
        return request.attempt_id

    @staticmethod
    def _cloud_fallback_artifact_digest(
        *,
        artifact_id: str,
        job_id: str,
        request: CloudFallbackApprovalRequest,
    ) -> str:
        canonical = json.dumps(
            {
                "artifact_id": artifact_id,
                "job_id": job_id,
                "request": request.to_dict(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _cloud_fallback_action_args(
        request: CloudFallbackApprovalRequest,
        *,
        approval_scope_digest: str = "",
    ) -> dict[str, object]:
        args: dict[str, object] = {
            "attempt_id": request.attempt_id,
            "selected_cloud_profile": request.selected_cloud_profile,
            "provider": request.provider,
            "model": request.model,
            "conversation_id": request.conversation_id,
            "destination": request.destination,
            "retention": request.retention,
            "delivery": request.delivery,
            "attachment_manifest_hash": request.attachment_manifest_hash,
            "payload_hash": request.payload_hash,
        }
        if approval_scope_digest:
            args["approval_scope_digest"] = _validated_sha256(approval_scope_digest)
        return args

    @classmethod
    def _cloud_fallback_pending_action(cls, request: CloudFallbackApprovalRequest) -> dict[str, object]:
        return {
            "action_id": f"cloud_fallback:{request.attempt_id}",
            "action_type": "cloud_fallback",
            "status": "awaiting_approval",
            "requires_confirmation": True,
            "confirmation_policy": "confirm",
            "confirmation_token": "",
            "risk_class": "network_cloud",
            "args": cls._cloud_fallback_action_args(request),
        }

    @staticmethod
    def _cloud_fallback_action_scope_digest(
        *,
        artifact_id: str,
        job_id: str,
        request: CloudFallbackApprovalRequest,
    ) -> str:
        canonical = json.dumps(
            {
                "approval_kind": "cloud_fallback",
                "artifact_id": artifact_id,
                "job_id": job_id,
                "request": request.to_dict(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def discard_cloud_fallback_grant(self, attempt_id: str) -> None:
        attempt_id = str(attempt_id or "").strip()
        if not attempt_id:
            return
        with self._cloud_grants_lock:
            self._cloud_egress_grants.pop(attempt_id, None)

    def _authorize_cloud_egress_grant(
        self,
        profile: ModelProfile,
        *,
        purpose: str,
        expires_at: float,
        grant: EgressGrant | None = None,
        consume: bool = False,
    ) -> EgressGrant:
        scope = getattr(getattr(self, "permission_scope_resolver", None), "conversation_scope", None)
        mode = str(getattr(self.settings, "model_privacy_mode", "") or "") or None
        try:
            return authorize_cloud_profile_egress(
                profile,
                scope=scope,
                privacy_mode=mode,
                purpose=purpose,
                expires_at=expires_at,
                grant=grant,
                consume=consume,
            )
        except ValueError as exc:
            raise ChatClientError(str(exc)) from exc

    def _outbound_messages_for_profile(
        self,
        messages: Sequence[ModelMessageInput],
        profile: ModelProfile,
        *,
        allow_sensitive_egress: bool = False,
        egress_grant: EgressGrant | None = None,
    ) -> tuple[ModelMessage, ...]:
        if not is_cloud_egress_profile(profile):
            return normalize_model_messages(messages)
        self._authorize_cloud_egress_grant(
            profile, purpose="llm_serialization", expires_at=time.time() + 60.0, grant=egress_grant
        )
        if allow_sensitive_egress:
            return normalize_model_messages(messages)
        redacted: list[ModelMessage] = []
        for message in normalize_model_messages(messages):
            # El historial nativo viaja con el texto: argumentos de llamadas y salidas de herramientas.
            calls = tuple(
                replace(call, arguments=_redact_tool_arguments(call.arguments)) for call in message.tool_calls
            )
            if isinstance(message.content, str):
                redacted.append(replace(message, content=redact_sensitive_text(message.content), tool_calls=calls))
                continue
            blocks = tuple(
                TextContent(redact_sensitive_text(block.text))
                if isinstance(block, TextContent)
                else replace(block, content=redact_sensitive_text(block.content))
                if isinstance(block, ToolResultContent)
                else block
                for block in message.content
            )
            redacted.append(replace(message, content=blocks, tool_calls=calls))
        return tuple(redacted)

    def _build_cloud_fallback_approval_request(
        self,
        *,
        candidate_alias: str,
        profile: ModelProfile,
        reason: str,
        candidate_messages: Sequence[ModelMessageInput],
        requested_alias: str,
        failed_alias: str,
        wire_redacted: bool,
        attachment_bindings: tuple[AttachmentBinding, ...],
        tools: Sequence[ToolDefinition] = (),
    ) -> CloudFallbackApprovalRequest:
        conversation_id = self._cloud_conversation_id()
        try:
            destination = _validated_cloud_destination(profile.base_url)
        except ValueError:
            raise NonFallbackProviderError("Cloud egress rechazo un destination inseguro o no representable.") from None
        retention = _CLOUD_RETENTION
        delivery = self._cloud_delivery_for_bindings(
            attachment_bindings,
            conversation_id=conversation_id,
        )
        from nexo.text_tool_transport import manifest_token_budget

        preview = build_cloud_fallback_preview(
            purpose=reason or "cloud fallback",
            code_fragments=self._text_fragments(candidate_messages),
            file_paths=(),
            model=profile.model,
            estimated_tokens=self._approx_prompt_tokens(candidate_messages) + manifest_token_budget(tuple(tools)),
            timeout_s=int(getattr(self.settings, "request_timeout_seconds", 0) or 0),
            wire_redacted=wire_redacted,
        )
        try:
            attachments = tuple(
                CloudAttachmentPreview(
                    attachment_id=binding.content.attachment_id,
                    conversation_id=binding.content.conversation_id,
                    display_name=redact_sensitive_text(binding.metadata.display_name.strip(), 255),
                    size_bytes=binding.metadata.size_bytes,
                    media_type=binding.metadata.media_type.strip().lower(),
                    destination=destination,
                    retention=retention,
                    delivery=delivery,
                    sha256=binding.metadata.sha256.strip().lower(),
                )
                for binding in attachment_bindings
            )
        except ValueError:
            raise NonFallbackProviderError("Cloud egress rechazo metadata de adjunto insegura o no canonica.") from None
        attachment_manifest_hash = _cloud_attachment_manifest_hash(attachments)
        payload_hash = self._cloud_payload_hash(
            candidate_messages,
            attachment_bindings=attachment_bindings,
            requested_alias=requested_alias,
            failed_alias=failed_alias,
            reason=reason,
            conversation_id=conversation_id,
            destination=destination,
            retention=retention,
            delivery=delivery,
            attachment_manifest_hash=attachment_manifest_hash,
            tools=tools,
        )
        attempt_id = self._cloud_attempt_id(
            candidate_alias=candidate_alias,
            provider=profile.provider,
            model=profile.model,
            payload_hash=payload_hash,
            conversation_id=conversation_id,
            destination=destination,
            retention=retention,
            delivery=delivery,
            attachment_manifest_hash=attachment_manifest_hash,
        )
        return CloudFallbackApprovalRequest(
            attempt_id=attempt_id,
            selected_cloud_profile=candidate_alias,
            provider=profile.provider,
            model=profile.model,
            conversation_id=conversation_id,
            destination=destination,
            retention=retention,
            delivery=delivery,
            attachment_manifest_hash=attachment_manifest_hash,
            reason=reason,
            preview=preview,
            payload_hash=payload_hash,
            attachments=attachments,
            requested_alias=requested_alias,
            failed_alias=failed_alias,
        )

    def _consume_cloud_fallback_grant(self, request: CloudFallbackApprovalRequest) -> float | None:
        with self._cloud_grants_lock:
            grant = self._cloud_egress_grants.get(request.attempt_id)
            if not isinstance(grant, dict) or grant.get("consumed"):
                return None
            if not self._cloud_grant_matches_request(grant, request):
                return None
            grant["consumed"] = True
            return cast(float, grant["expires_at_epoch"])

    def _restore_cloud_fallback_grant(self, request: CloudFallbackApprovalRequest) -> bool:
        with self._cloud_grants_lock:
            grant = self._cloud_egress_grants.get(request.attempt_id)
            if not isinstance(grant, dict) or not bool(grant.get("consumed", False)):
                return False
            if not self._cloud_grant_matches_request(grant, request):
                return False
            grant["consumed"] = False
            self._cloud_egress_grants[request.attempt_id] = grant
            return True

    def _cloud_payload_hash(
        self,
        messages: Sequence[ModelMessageInput],
        *,
        attachment_bindings: tuple[AttachmentBinding, ...],
        requested_alias: str,
        failed_alias: str,
        reason: str,
        conversation_id: str,
        destination: str,
        retention: str,
        delivery: str,
        attachment_manifest_hash: str,
        tools: Sequence[ToolDefinition] = (),
    ) -> str:
        payload = {
            "attachment_manifest_hash": attachment_manifest_hash,
            "conversation_id": conversation_id,
            "delivery": delivery,
            "destination": destination,
            "failed_alias": str(failed_alias).strip(),
            "messages": self._message_manifests(messages, attachment_bindings=attachment_bindings),
            "reason": str(reason).strip(),
            "requested_alias": str(requested_alias).strip(),
            "retention": retention,
        }
        if tools:
            payload["tools"] = [
                {"name": tool.name, "description": tool.description, "parameters": tool.parameters} for tool in tools
            ]
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _cloud_attempt_id(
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
        return _cloud_attempt_digest(
            candidate_alias=candidate_alias,
            provider=provider,
            model=model,
            payload_hash=payload_hash,
            conversation_id=conversation_id,
            destination=destination,
            retention=retention,
            delivery=delivery,
            attachment_manifest_hash=attachment_manifest_hash,
        )

    @staticmethod
    def _cloud_delivery_for_bindings(
        attachment_bindings: tuple[AttachmentBinding, ...],
        *,
        conversation_id: str,
    ) -> str:
        if not attachment_bindings:
            return "inline"
        deliveries: set[str] = set()
        for binding in attachment_bindings:
            content = binding.content
            if content.conversation_id != conversation_id:
                raise NonFallbackProviderError("Cloud egress rechazo un adjunto de otra conversacion.")
            if content.retention.strip().lower() != _CLOUD_RETENTION:
                raise NonFallbackProviderError("Cloud egress solo permite retencion request.")
            delivery = content.delivery.value
            deliveries.add("inline" if delivery == "auto" else delivery)
        if len(deliveries) != 1:
            raise NonFallbackProviderError("Cloud egress no puede representar honestamente un lote con delivery mixto.")
        delivery = next(iter(deliveries))
        if delivery not in _CLOUD_DELIVERIES:
            raise NonFallbackProviderError("Cloud egress recibio un delivery no soportado.")
        return delivery

    @staticmethod
    def _cloud_grant_matches_request(grant: dict[str, object], request: CloudFallbackApprovalRequest) -> bool:
        expires_at = grant.get("expires_at_epoch")
        if not isinstance(expires_at, float) or not math.isfinite(expires_at) or expires_at <= time.time():
            return False
        expected = {
            "selected_cloud_profile": request.selected_cloud_profile,
            "provider": request.provider.lower(),
            "model": request.model,
            "conversation_id": request.conversation_id,
            "destination": request.destination,
            "retention": request.retention,
            "delivery": request.delivery,
            "attachment_manifest_hash": request.attachment_manifest_hash,
            "payload_hash": request.payload_hash,
        }
        actual = {
            "selected_cloud_profile": str(grant.get("selected_cloud_profile", "")),
            "provider": str(grant.get("provider", "")).lower(),
            "model": str(grant.get("model", "")),
            "conversation_id": str(grant.get("conversation_id", "")),
            "destination": str(grant.get("destination", "")),
            "retention": str(grant.get("retention", "")),
            "delivery": str(grant.get("delivery", "")),
            "attachment_manifest_hash": str(grant.get("attachment_manifest_hash", "")),
            "payload_hash": str(grant.get("payload_hash", "")),
        }
        return actual == expected

    @classmethod
    def _approx_prompt_tokens(cls, messages: Sequence[ModelMessageInput]) -> int:
        total_chars = sum(len(fragment) for fragment in cls._text_fragments(messages))
        return max(1, total_chars // 4)

    @staticmethod
    def _text_fragments(messages: Sequence[ModelMessageInput]) -> list[str]:
        """Todo el texto que viaja al proveedor: sirve para contar secretos y estimar tokens de la aprobacion.

        Incluye las salidas de herramientas y los argumentos de las llamadas nativas, que forman parte del payload
        firmado igual que el texto (la vista previa no puede mostrar menos de lo que se envia).
        """
        fragments: list[str] = []
        for message in normalize_model_messages(messages):
            if isinstance(message.content, str):
                fragments.append(message.content)
            else:
                for block in message.content:
                    if isinstance(block, TextContent):
                        fragments.append(block.text)
                    elif isinstance(block, ToolResultContent):
                        fragments.append(block.content)
            fragments.extend(f"{call.name} {call.arguments}".strip() for call in message.tool_calls)
        return fragments

    def _message_manifests(
        self,
        messages: Sequence[ModelMessageInput],
        *,
        attachment_bindings: tuple[AttachmentBinding, ...],
    ) -> list[dict[str, object]]:
        binding_by_key = {binding.key: binding for binding in attachment_bindings}
        manifests: list[dict[str, object]] = []
        for message in normalize_model_messages(messages):
            if isinstance(message.content, str):
                content: object = {"kind": "text", "text": message.content}
            else:
                blocks: list[dict[str, object]] = []
                for block in message.content:
                    if isinstance(block, TextContent):
                        blocks.append({"kind": "text", "text": block.text})
                        continue
                    if isinstance(block, ToolResultContent):
                        blocks.append(
                            {
                                "kind": "tool_result",
                                "tool_call_id": block.tool_call_id,
                                "content": block.content,
                                "is_error": block.is_error,
                            }
                        )
                        continue
                    assert isinstance(block, AttachmentContent)
                    attachment: dict[str, object] = {
                        "attachment_id": block.attachment_id,
                        "delivery": block.delivery.value,
                        "kind": block.kind.value,
                        "media_type": block.media_type,
                        "conversation_id": block.conversation_id,
                        "purpose": block.purpose,
                        "retention": block.retention,
                    }
                    binding = binding_by_key.get(attachment_content_key(block))
                    if binding is not None:
                        metadata = binding.metadata
                        attachment.update(
                            {
                                "sha256": metadata.sha256,
                                "size_bytes": metadata.size_bytes,
                                "media_type": metadata.media_type,
                                "display_name": metadata.display_name,
                            }
                        )
                    blocks.append(attachment)
                content = blocks
            manifest: dict[str, object] = {"role": message.role, "content": content}
            if message.tool_calls:
                manifest["tool_calls"] = [
                    {"id": call.id, "name": call.name, "arguments": call.arguments} for call in message.tool_calls
                ]
            manifests.append(manifest)
        return manifests

    def _snapshot_attachment_bindings(
        self,
        messages: tuple[ModelMessage, ...],
    ) -> tuple[AttachmentBinding, ...]:
        attachments = [
            part
            for message in messages
            if not isinstance(message.content, str)
            for part in message.content
            if isinstance(part, AttachmentContent)
        ]
        if not attachments:
            return ()
        if self.attachment_port is None:
            raise NonFallbackProviderError(
                "No hay AttachmentDeliveryPort conectado para crear el manifest cloud autoritativo."
            )
        bindings: dict[tuple[str, ...], AttachmentBinding] = {}
        for attachment in attachments:
            metadata = self.attachment_port.describe(
                attachment_id=attachment.attachment_id,
                conversation_id=attachment.conversation_id,
            )
            binding = AttachmentBinding(content=attachment, metadata=metadata)
            previous = bindings.get(binding.key)
            if previous is not None and previous != binding:
                raise NonFallbackProviderError("El mismo adjunto produjo metadata inconsistente.")
            bindings[binding.key] = binding
        return tuple(bindings.values())
