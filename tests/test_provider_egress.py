from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.conversation_scope import PermissionMode
from nexo.jobs import AgentJob, JobStatus
from nexo.llm_providers.base import NonFallbackProviderError
from nexo.model_caller import ModelCaller
from nexo.provider_attachments import ConversationAttachmentDeliveryAdapter
from nexo.provider_egress import (
    EgressApprovalRequired,
    EgressDisposition,
    EgressRequest,
    PermissionModeEgressDecisionPort,
)
from nexo.runtime.approvals import ApprovalGate
from nexo.runtime.storage import JobStore


def _request(**overrides: object) -> EgressRequest:
    payload: dict[str, object] = {
        "attachment_id": "att-1",
        "conversation_id": "conversation-1",
        "provider": "anthropic",
        "model": "claude-test",
        "endpoint": "https://api.anthropic.com",
        "purpose": "analisis",
        "retention": "request",
        "sha256": "a" * 64,
        "size_bytes": 123,
        "media_type": "application/pdf",
        "display_name": "source.pdf",
        "permission_mode": PermissionMode.ASK,
        "operation_id": "op-1",
    }
    payload.update(overrides)
    return EgressRequest(**payload)  # type: ignore[arg-type]


class _InterruptOnceDiscardPort(PermissionModeEgressDecisionPort):
    def __init__(self, interruption: BaseException) -> None:
        super().__init__(cloud_policy=_allow_cloud)
        self.interruption = interruption
        self.discard_attempts = 0

    def discard_many(self, request_ids) -> None:
        self.discard_attempts += 1
        if self.discard_attempts == 1:
            raise self.interruption
        super().discard_many(request_ids)


def _allow_cloud(_request: EgressRequest) -> bool:
    return True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("attachment_id", "../escape"),
        ("conversation_id", "../escape"),
        ("provider", "Anthropic"),
        ("endpoint", "https://API.ANTHROPIC.COM"),
        ("purpose", "sk-1234567890abcdef"),
        ("permission_mode", "ask"),
        ("size_bytes", True),
        ("size_bytes", 0),
        ("sha256", "A" * 64),
        ("display_name", "../secret.pdf"),
        ("display_name", "sk-1234567890abcdef.txt"),
        ("media_type", "Application/PDF"),
        ("delivery", "auto"),
        ("operation_id", "../operation"),
    ],
)
def test_egress_request_rejects_noncanonical_security_fields(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        _request(**{field: value})


def test_egress_manifest_parser_rejects_shape_permission_and_size() -> None:
    request = _request()
    payload = request.to_dict()
    with pytest.raises(ValueError, match="Manifest"):
        EgressRequest.from_dict([])
    with pytest.raises(ValueError, match="PermissionMode"):
        EgressRequest.from_dict({**payload, "permission_mode": "root"})
    with pytest.raises(ValueError, match="size_bytes"):
        EgressRequest.from_dict({**payload, "size_bytes": True})


def test_egress_approval_requires_nonempty_requests_and_decisions() -> None:
    with pytest.raises(ValueError, match="requiere"):
        EgressApprovalRequired((), ())


def test_egress_port_rejects_invalid_grants_and_expires_revocation() -> None:
    now = [100.0]
    port = PermissionModeEgressDecisionPort(
        cloud_policy=_allow_cloud,
        grant_ttl_seconds=2,
        clock=lambda: now[0],
    )
    request = _request()
    with pytest.raises(ValueError, match="request_id"):
        port.grant_many_once(())
    with pytest.raises(ValueError, match="request_id"):
        port.grant_many_once(("",))
    with pytest.raises(ValueError, match="duplicados"):
        port.grant_many_once((request.request_id, request.request_id))
    with pytest.raises(ValueError, match="revocacion"):
        port.revoke_many_fail_closed(())
    assert port.decide_many(()) == ()

    port.revoke_many_fail_closed((request.request_id,))
    assert port.decide(request).reason == "fail_closed_revoked"
    now[0] = 103.0
    assert port.decide(request).requires_approval


@pytest.mark.parametrize("mode", [PermissionMode.ASK, PermissionMode.ACCEPT_EDITS])
def test_interactive_modes_require_one_shot_approval(mode: PermissionMode) -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    request = _request(permission_mode=mode)
    first = port.decide(request)
    assert first.disposition is EgressDisposition.APPROVAL_REQUIRED

    port.grant_once(first.request_id)
    assert port.decide(request).allowed is True
    assert port.decide(request).requires_approval is True


def test_automatic_is_allowed_and_audited() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    decision = port.decide(_request(permission_mode=PermissionMode.AUTOMATIC))
    assert decision.allowed is True
    assert decision.automatic is True
    assert port.activities()[0].event == "automatic_allowed"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("conversation_id", "conversation-2"),
        ("sha256", "b" * 64),
        ("size_bytes", 124),
        ("media_type", "image/png"),
        ("display_name", "other.pdf"),
        ("model", "claude-other"),
        ("purpose", "otro"),
        ("endpoint", "https://api.anthropic.com/v2"),
        ("permission_mode", PermissionMode.AUTOMATIC),
    ],
)
def test_manifest_fields_are_bound_to_request_id(field: str, value: object) -> None:
    baseline = _request()
    changed = _request(**{field: value})
    assert baseline.request_id != changed.request_id


def test_provider_retention_outside_request_is_rejected() -> None:
    with pytest.raises(ValueError, match="retention debe ser request"):
        _request(retention="provider")


@pytest.mark.parametrize("model", ["foo:/etc/passwd", "abc:/secret", "ollama:/root"])
def test_provider_model_id_rejects_path_shaped_values(model: str) -> None:
    with pytest.raises(ValueError, match="model cloud invalido"):
        _request(model=model)


def test_egress_manifest_rejects_forged_request_id_and_extra_fields() -> None:
    payload = _request().to_dict()
    with pytest.raises(ValueError, match="request_id no coincide"):
        EgressRequest.from_dict({**payload, "request_id": "0" * 20})
    with pytest.raises(ValueError, match="campos faltantes o inesperados"):
        EgressRequest.from_dict({**payload, "prompt": "local secret"})


def test_expired_grant_is_not_consumed() -> None:
    now = [10.0]
    port = PermissionModeEgressDecisionPort(
        grant_ttl_seconds=5,
        clock=lambda: now[0],
        cloud_policy=_allow_cloud,
    )
    request = _request()
    pending = port.decide(request)
    port.grant_once(pending.request_id)
    now[0] = 20.0
    assert port.decide(request).requires_approval is True


def test_audit_failure_fails_closed() -> None:
    def broken_sink(_activity: object) -> None:
        raise RuntimeError("audit sink caido")

    port = PermissionModeEgressDecisionPort(broken_sink, cloud_policy=_allow_cloud)
    with pytest.raises(RuntimeError, match="audit sink"):
        port.decide(_request(permission_mode=PermissionMode.AUTOMATIC))


def test_missing_canonical_cloud_policy_fails_closed() -> None:
    port = PermissionModeEgressDecisionPort()
    decision = port.decide(_request(permission_mode=PermissionMode.AUTOMATIC))
    assert decision.disposition is EgressDisposition.BLOCK
    assert port.activities()[0].event == "policy_blocked"


def _caller_with_egress(port: PermissionModeEgressDecisionPort) -> ModelCaller:
    caller = object.__new__(ModelCaller)
    caller.egress_port = port
    caller._provider_egress_artifacts_lock = threading.RLock()
    caller.permission_scope_resolver = SimpleNamespace(
        conversation_scope=SimpleNamespace(conversation_id="conversation-1")
    )
    return caller


def test_provider_egress_requires_authoritative_matching_conversation_owner() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    caller.permission_scope_resolver = None
    request = _request()
    job = AgentJob(
        job_id="job_owner_missing",
        kind="provider_egress",
        objective="aprobar egress",
        input_query="aprobar adjunto",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    required = EgressApprovalRequired((request,), port.decide_many((request,)))
    assert caller.stage_provider_egress_approval_from_job(job, required) == ""

    caller.permission_scope_resolver = SimpleNamespace(
        conversation_scope=SimpleNamespace(conversation_id="conversation-2")
    )
    assert caller.stage_provider_egress_approval_from_job(job, required) == ""


def _approval_job(
    caller: ModelCaller,
    port: PermissionModeEgressDecisionPort,
    *requests: EgressRequest,
    job_id: str = "job_egress_a",
) -> tuple[AgentJob, str]:
    job = AgentJob(
        job_id=job_id,
        kind="provider_egress",
        objective="aprobar egress",
        input_query="aprobar adjuntos",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    decisions = port.decide_many(requests)
    required = EgressApprovalRequired(requests, decisions)
    digest = caller.stage_provider_egress_approval_from_job(job, required)
    assert digest
    approved_job = ApprovalGate().approve(job)
    assert caller.approve_provider_egress_from_job(approved_job, batch_digest=digest)
    return approved_job, digest


def test_model_caller_grants_complete_server_owned_egress_batch() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    first = _request(attachment_id="att-1", sha256="a" * 64)
    second = _request(attachment_id="att-2", sha256="b" * 64)
    job, _digest = _approval_job(caller, port, first, second)
    granted = caller.grant_provider_egress_once_from_job(job)
    assert granted == (first.request_id, second.request_id)
    assert all(decision.allowed for decision in port.decide_many((first, second)))
    assert caller.mark_provider_egress_consumed_from_job(job)
    assert job.artifacts["provider_egress_approval"]["status"] == "consumed"
    assert caller.grant_provider_egress_once_from_job(job) == ()


def test_model_caller_rejects_tampered_egress_manifest() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request()
    job, _digest = _approval_job(caller, port, request)
    manifest = job.artifacts["provider_egress_approval"]["manifests"][0]
    manifest["conversation_id"] = "conversation-2"
    assert caller.grant_provider_egress_once_from_job(job) == ()
    assert port.decide(request).requires_approval


def test_model_caller_rejects_tampered_permission_mode_without_defaulting() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request()
    job, _digest = _approval_job(caller, port, request)
    manifest = job.artifacts["provider_egress_approval"]["manifests"][0]
    manifest["permission_mode"] = "unexpected"

    assert caller.grant_provider_egress_once_from_job(job) == ()
    assert port.decide(request).requires_approval


def test_model_caller_rolls_back_partial_egress_grant_failure() -> None:
    class BrokenBatchPort(PermissionModeEgressDecisionPort):
        def grant_many_once(self, request_ids, *, ttl_seconds=None):
            super().grant_many_once((request_ids[0],), ttl_seconds=ttl_seconds)
            raise RuntimeError("grant store failed")

    port = BrokenBatchPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    first = _request(attachment_id="att-1", sha256="a" * 64)
    second = _request(attachment_id="att-2", sha256="b" * 64)
    job, _digest = _approval_job(caller, port, first, second)
    assert caller.grant_provider_egress_once_from_job(job) == ()
    assert all(decision.requires_approval for decision in port.decide_many((first, second)))
    assert job.artifacts["provider_egress_approval"]["status"] == "grant_failed"


def test_provider_egress_artifact_grant_is_atomic_under_concurrency() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"concurrent").hexdigest())
    job, _digest = _approval_job(caller, port, request)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _index: caller.grant_provider_egress_once_from_job(job), range(8)))

    assert sum(bool(result) for result in results) == 1
    assert job.artifacts["provider_egress_approval"]["status"] == "grant_issued"


def test_provider_egress_reject_revokes_unconsumed_grant() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"reject").hexdigest())
    job, _digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    assert caller.reject_provider_egress_from_job(job) == (request.request_id,)
    assert job.artifacts["provider_egress_approval"]["status"] == "rejected"
    assert port.decide(request).requires_approval


def test_provider_egress_reject_is_terminal_when_discard_fails() -> None:
    class BrokenDiscardPort(PermissionModeEgressDecisionPort):
        def discard_many(self, request_ids):
            del request_ids
            raise RuntimeError("discard store failed")

    port = BrokenDiscardPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"reject-failure").hexdigest())
    job, _digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    assert caller.reject_provider_egress_from_job(job) == ()
    artifact = job.artifacts["provider_egress_approval"]
    assert artifact["status"] == "rejected"
    assert artifact["rejection_discard_status"] == "completed_after_interruption"
    assert caller.grant_provider_egress_once_from_job(job) == ()
    decision = port.decide(request)
    assert decision.disposition is EgressDisposition.BLOCK
    assert decision.reason == "fail_closed_revoked"


def test_provider_egress_revoke_precedes_fallible_discard_without_race_window() -> None:
    request = _request(sha256=hashlib.sha256(b"race-window").hexdigest())
    observed: list[tuple[EgressDisposition, str]] = []

    class RacingDiscardPort(PermissionModeEgressDecisionPort):
        def discard_many(self, request_ids):
            del request_ids
            decision = self.decide(request)
            observed.append((decision.disposition, decision.reason))
            raise RuntimeError("discard store failed")

    port = RacingDiscardPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    job, _digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    assert caller.reject_provider_egress_from_job(job) == ()
    assert observed
    assert all(disposition is EgressDisposition.BLOCK for disposition, _reason in observed)
    assert all(reason == "fail_closed_revoked" for _disposition, reason in observed)


def test_provider_egress_partial_grant_rollback_revokes_fail_closed() -> None:
    primary = KeyboardInterrupt("PRIMARY_GRANT")

    class BrokenRollbackPort(PermissionModeEgressDecisionPort):
        def grant_many_once(self, request_ids, *, ttl_seconds=None):
            super().grant_many_once((request_ids[0],), ttl_seconds=ttl_seconds)
            raise primary

        def discard_many(self, request_ids):
            del request_ids
            raise SystemExit("DISCARD_SECRET")

    port = BrokenRollbackPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    first = _request(attachment_id="att-1", sha256=hashlib.sha256(b"rollback-first").hexdigest())
    second = _request(attachment_id="att-2", sha256=hashlib.sha256(b"rollback-second").hexdigest())
    job, _digest = _approval_job(caller, port, first, second)

    with pytest.raises(KeyboardInterrupt) as raised:
        caller.grant_provider_egress_once_from_job(job)

    assert raised.value is primary
    artifact = job.artifacts["provider_egress_approval"]
    assert artifact["status"] == "grant_failed"
    assert artifact["rollback_status"] == "completed_after_interruption"
    decisions = port.decide_many((first, second))
    assert all(decision.disposition is EgressDisposition.BLOCK for decision in decisions)
    assert all(decision.reason == "fail_closed_revoked" for decision in decisions)


def test_provider_egress_mark_consumed_retries_discard_and_preserves_keyboard_interrupt() -> None:
    interruption = KeyboardInterrupt("DO_NOT_PERSIST")
    port = _InterruptOnceDiscardPort(interruption)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"mark-control").hexdigest())
    job, _digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    with pytest.raises(KeyboardInterrupt) as raised:
        caller.mark_provider_egress_consumed_from_job(job)

    artifact = job.artifacts["provider_egress_approval"]
    assert raised.value is interruption
    assert artifact["status"] == "consumed"
    assert artifact["consumption_discard_status"] == "completed_after_interruption"
    assert artifact["consumption_discard_error"] == "keyboard_interrupt"
    assert port.discard_attempts == 2
    assert port.decide(request).requires_approval


def test_provider_egress_reject_retries_discard_and_preserves_generator_exit() -> None:
    interruption = GeneratorExit("DO_NOT_PERSIST")
    port = _InterruptOnceDiscardPort(interruption)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"reject-control").hexdigest())
    job, _digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    with pytest.raises(GeneratorExit) as raised:
        caller.reject_provider_egress_from_job(job)

    artifact = job.artifacts["provider_egress_approval"]
    assert raised.value is interruption
    assert artifact["status"] == "rejected"
    assert artifact["rejection_discard_status"] == "completed_after_interruption"
    assert artifact["rejection_discard_error"] == "generator_exit"
    assert port.discard_attempts == 2
    assert port.decide(request).requires_approval


def test_provider_egress_expiry_retries_discard_and_preserves_system_exit() -> None:
    interruption = SystemExit("DO_NOT_PERSIST")
    port = _InterruptOnceDiscardPort(interruption)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"expiry-control").hexdigest())
    job, _digest = _approval_job(caller, port, request)
    port.grant_once(request.request_id)
    artifact = job.artifacts["provider_egress_approval"]
    artifact["created_at_epoch"] = time.time() - 10
    artifact["expires_at_epoch"] = time.time() - 5

    with pytest.raises(SystemExit) as raised:
        caller.grant_provider_egress_once_from_job(job)

    assert raised.value is interruption
    assert artifact["status"] == "expired"
    assert artifact["expiry_discard_status"] == "completed_after_interruption"
    assert artifact["expiry_discard_error"] == "system_exit"
    assert port.discard_attempts == 2
    assert port.decide(request).requires_approval


def test_provider_egress_artifact_is_bound_to_real_job() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"job-bound").hexdigest())
    job_a, _digest = _approval_job(caller, port, request, job_id="job_egress_a")
    job_b = replace(job_a, job_id="job_egress_b", artifacts=dict(job_a.artifacts))

    assert caller.grant_provider_egress_once_from_job(job_b) == ()

    class ArtifactLookalike:
        artifacts = job_a.artifacts

    assert caller.grant_provider_egress_once_from_job(ArtifactLookalike()) == ()  # type: ignore[arg-type]


def test_provider_egress_grant_requires_completed_job_approval_gate() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"approval-gate").hexdigest())
    job = AgentJob(
        job_id="job_needs_gate",
        kind="provider_egress",
        objective="aprobar egress",
        input_query="aprobar adjunto",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    required = EgressApprovalRequired((request,), port.decide_many((request,)))
    digest = caller.stage_provider_egress_approval_from_job(job, required)

    assert not caller.approve_provider_egress_from_job(job, batch_digest=digest)
    assert caller.grant_provider_egress_once_from_job(job) == ()
    approved_job = ApprovalGate().approve(job)
    assert caller.approve_provider_egress_from_job(approved_job, batch_digest=digest)
    assert caller.grant_provider_egress_once_from_job(approved_job) == (request.request_id,)


def test_provider_egress_artifact_survives_real_job_store_roundtrip(tmp_path: Path) -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    content_digest = hashlib.sha256(b"mixed-real-digest").hexdigest()
    request = _request(sha256=content_digest)
    job, digest = _approval_job(caller, port, request)
    # Return to pending so the persisted server job owns the approval transition.
    job.artifacts["provider_egress_approval"]["status"] = "pending"
    store = JobStore(tmp_path / "jobs")
    store.save(job)
    reloaded = store.get(job.job_id)

    manifest = reloaded.artifacts["provider_egress_approval"]["manifests"][0]
    assert manifest["content_digest"] == content_digest
    assert caller.approve_provider_egress_from_job(reloaded, batch_digest=digest)
    assert caller.grant_provider_egress_once_from_job(reloaded) == (request.request_id,)


def test_provider_egress_artifact_expires_without_issuing_fresh_grant(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr("nexo.model_caller.time.time", lambda: now[0])
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"expiry").hexdigest())
    job = AgentJob(
        job_id="job_expiry",
        kind="provider_egress",
        objective="aprobar egress",
        input_query="aprobar adjunto",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    required = EgressApprovalRequired((request,), port.decide_many((request,)))
    digest = caller.stage_provider_egress_approval_from_job(job, required, ttl_seconds=1)
    job = ApprovalGate().approve(job)
    assert caller.approve_provider_egress_from_job(job, batch_digest=digest)
    now[0] = 102.0

    assert caller.grant_provider_egress_once_from_job(job) == ()
    assert job.artifacts["provider_egress_approval"]["status"] == "expired"


def test_provider_egress_grant_never_outlives_artifact(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr("nexo.model_caller.time.time", lambda: now[0])
    port = PermissionModeEgressDecisionPort(
        cloud_policy=_allow_cloud,
        grant_ttl_seconds=300,
        clock=lambda: now[0],
    )
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"bounded-ttl").hexdigest())
    job = AgentJob(
        job_id="job_bounded_ttl",
        kind="provider_egress",
        objective="aprobar egress",
        input_query="aprobar adjunto",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    required = EgressApprovalRequired((request,), port.decide_many((request,)))
    digest = caller.stage_provider_egress_approval_from_job(job, required, ttl_seconds=5)
    job = ApprovalGate().approve(job)
    assert caller.approve_provider_egress_from_job(job, batch_digest=digest)
    now[0] = 104.5
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    now[0] = 105.1
    assert port.decide(request).requires_approval


def test_consumed_tombstone_revokes_unconsumed_port_grant() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"consume-revokes").hexdigest())
    job, _digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(job) == (request.request_id,)

    assert caller.mark_provider_egress_consumed_from_job(job)
    assert port.decide(request).requires_approval


def test_restage_uses_new_digest_and_rejects_stale_approval() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"aba").hexdigest())
    first_job, first_digest = _approval_job(caller, port, request)
    assert caller.grant_provider_egress_once_from_job(first_job) == (request.request_id,)
    assert caller.mark_provider_egress_consumed_from_job(first_job)

    second_job = replace(
        first_job.transition_to(JobStatus.AWAITING_APPROVAL.value, reason="nuevo batch de egress"),
        requires_approval=True,
    )
    required = EgressApprovalRequired((request,), port.decide_many((request,)))
    second_digest = caller.stage_provider_egress_approval_from_job(second_job, required)
    assert second_digest and second_digest != first_digest
    second_job = ApprovalGate().approve(second_job)
    assert not caller.approve_provider_egress_from_job(second_job, batch_digest=first_digest)
    assert caller.approve_provider_egress_from_job(second_job, batch_digest=second_digest)


def test_provider_egress_staging_requires_real_awaiting_approval_state() -> None:
    port = PermissionModeEgressDecisionPort(cloud_policy=_allow_cloud)
    caller = _caller_with_egress(port)
    request = _request(sha256=hashlib.sha256(b"stage-state").hexdigest())
    required = EgressApprovalRequired((request,), port.decide_many((request,)))
    running = AgentJob(
        job_id="job_running_stage",
        kind="provider_egress",
        objective="aprobar egress",
        input_query="aprobar adjunto",
        status=JobStatus.RUNNING.value,
        requires_approval=False,
        approved_at="2026-07-16T00:00:00+00:00",
    )

    assert caller.stage_provider_egress_approval_from_job(running, required) == ""


def test_provider_egress_contract_imports_in_fresh_process() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import nexo.provider_egress"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


@dataclass(frozen=True)
class _F3AttachmentRef:
    attachment_id: str
    conversation_id: str
    sha256: str
    size_bytes: int
    mime_type: str
    display_name: str = "source.pdf"


class _F3AttachmentSource:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.reference = _F3AttachmentRef(
            attachment_id="att-1",
            conversation_id="conversation-1",
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            mime_type="application/pdf",
        )

    def metadata(self, attachment_id: str, *, conversation_id: str) -> _F3AttachmentRef:
        if attachment_id != self.reference.attachment_id or conversation_id != self.reference.conversation_id:
            raise PermissionError("cross-conversation")
        return self.reference

    def read_bytes(self, attachment_id: str, *, conversation_id: str, max_bytes: int) -> bytes:
        self.metadata(attachment_id, conversation_id=conversation_id)
        assert len(self.data) <= max_bytes
        return self.data

    def iter_bytes(self, attachment_id: str, *, conversation_id: str, max_bytes: int):
        self.metadata(attachment_id, conversation_id=conversation_id)
        assert len(self.data) <= max_bytes
        yield self.data[:2]
        yield self.data[2:]


def test_front3_delivery_adapter_rejects_cross_conversation() -> None:
    adapter = ConversationAttachmentDeliveryAdapter(_F3AttachmentSource(b"pdf"))
    with pytest.raises(PermissionError, match="cross-conversation"):
        adapter.describe(attachment_id="att-1", conversation_id="conversation-2")


def test_front3_delivery_adapter_validates_authoritative_stream() -> None:
    source = _F3AttachmentSource(b"pdf-content")
    adapter = ConversationAttachmentDeliveryAdapter(source)
    expected = adapter.describe(attachment_id="att-1", conversation_id="conversation-1")
    with adapter.open_stream(
        attachment_id="att-1",
        conversation_id="conversation-1",
        expected=expected,
    ) as delivery:
        assert delivery.stream.read() == b"pdf-content"
        assert delivery.display_name == "source.pdf"


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "b" * 64},
        {"size_bytes": 999},
        {"mime_type": "image/png"},
    ],
)
def test_front3_delivery_adapter_rejects_reference_toctou(change: dict[str, object]) -> None:
    source = _F3AttachmentSource(b"pdf-content")
    adapter = ConversationAttachmentDeliveryAdapter(source)
    expected = adapter.describe(attachment_id="att-1", conversation_id="conversation-1")
    source.reference = replace(source.reference, **change)
    with pytest.raises(NonFallbackProviderError, match="TOCTOU"):
        with adapter.open_stream(
            attachment_id="att-1",
            conversation_id="conversation-1",
            expected=expected,
        ):
            pass


def test_front3_delivery_adapter_rejects_byte_toctou() -> None:
    source = _F3AttachmentSource(b"pdf-content")
    adapter = ConversationAttachmentDeliveryAdapter(source)
    expected = adapter.describe(attachment_id="att-1", conversation_id="conversation-1")
    source.data = b"changed"
    with pytest.raises(NonFallbackProviderError, match="sha256 o tamano"):
        with adapter.open_stream(
            attachment_id="att-1",
            conversation_id="conversation-1",
            expected=expected,
        ):
            pass


def test_real_front3_store_contract_when_integrated(tmp_path: Path) -> None:
    from nexo.conversation_attachments import (
        AttachmentOwnershipError,
        ConversationAttachmentStore,
    )

    original = tmp_path / "source.pdf"
    original.write_bytes(b"%PDF-contract")
    store = ConversationAttachmentStore(tmp_path / "conversation-1", "conversation-1")
    reference = store.stage(
        original,
        source="picker",
        mime_type="application/pdf",
    )
    adapter = ConversationAttachmentDeliveryAdapter(store)
    expected = adapter.describe(
        attachment_id=reference.attachment_id,
        conversation_id="conversation-1",
    )
    with adapter.open_stream(
        attachment_id=reference.attachment_id,
        conversation_id="conversation-1",
        expected=expected,
    ) as delivery:
        assert delivery.stream.read() == b"%PDF-contract"
    with pytest.raises(AttachmentOwnershipError):
        adapter.describe(
            attachment_id=reference.attachment_id,
            conversation_id="conversation-2",
        )
