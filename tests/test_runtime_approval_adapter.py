from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import nexo.bridge.runtime_approvals as approval_module
from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
from nexo.bridge.session import _approval_fingerprint
from nexo.cloud_retry_store import CloudRetrySnapshot, CloudRetryStore
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.jobs import AgentJob, JobStatus
from nexo.llm_providers.base import ModelMessage
from nexo.provider_egress import (
    EgressApprovalRequired,
    EgressDecision,
    EgressDisposition,
    EgressRequest,
)
from nexo.runtime.cancel_requests import RuntimeCancelMixin


class _Store:
    def __init__(self, job: AgentJob) -> None:
        self.job = job
        self.saved: list[AgentJob] = []

    def get(self, job_id: str) -> AgentJob:
        assert job_id == self.job.job_id
        return self.job

    def save(self, job: AgentJob) -> None:
        self.job = job
        self.saved.append(job)


def _pending(job_id: str, *, kind: str) -> dict[str, object]:
    return {
        "kind": kind,
        "confirm_strict": False,
        "confirmation_token": "",
        "summary": "pendiente",
        "job_id": job_id,
    }


def test_provider_egress_reject_is_authoritative_and_keeps_prompt_out_of_runtime(monkeypatch, tmp_path: Path) -> None:
    snapshot = CloudRetrySnapshot(
        attempt_id="0123456789abcdef",
        conversation_id="conv-a",
        selected_cloud_profile="cloud_fallback",
        profile_fingerprint="a" * 64,
        reason="private prompt reason",
        reasoning_effort="high",
        messages=(ModelMessage(role="user", content="private prompt"),),
    )
    retry_store = CloudRetryStore.for_data_dir(tmp_path)
    job = AgentJob(
        job_id="job-provider",
        kind="cloud_fallback",
        objective="provider retry",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={
            "provider_egress_approval": {"status": "pending"},
            "cloud_fallback_retry_state": {},
        },
    )
    digest = retry_store.save(job.job_id, snapshot)
    job.artifacts["cloud_fallback_retry_state"] = {"retry_binding_digest": digest}
    retry_store._path(job.job_id).write_text("{corrupt", encoding="utf-8")
    store = _Store(job)

    class _Caller:
        rejected = False

        def reject_provider_egress_from_job(self, current):
            assert current is job
            self.rejected = True
            return ("request-1",)

    caller = _Caller()

    class _Runtime(RuntimeCancelMixin):
        data_dir = tmp_path
        _mutation_lock = threading.RLock()
        job_store = store

        def reject_approval(self, job_id, *, reason):
            assert job_id == job.job_id and "provider" in reason

    pending = _pending(job.job_id, kind="provider_egress")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    scope = ConversationScope("conv-a", tmp_path / "scope")
    engine = SimpleNamespace(agent_runtime=_Runtime(), model_caller=caller)
    result = DurableRuntimeApprovalAdapter().resolve(
        engine,
        scope,
        decision="reject",
        conversation_id="conv-a",
        turn_id="t1",
        job_id=job.job_id,
        token="",
        expected_fingerprint=_approval_fingerprint(pending),
    )
    assert "rechazada" in str(result).lower()
    assert caller.rejected
    assert "private prompt" not in repr(store.saved)


@pytest.mark.parametrize("retry_binding", [None, "f" * 64])
def test_cloud_reject_does_not_require_private_snapshot(
    monkeypatch,
    tmp_path: Path,
    retry_binding: str | None,
) -> None:
    approval: dict[str, object] = {
        "status": "pending",
        "conversation_id": "conv-a",
    }
    if retry_binding is not None:
        approval["retry_binding_digest"] = retry_binding
        retry_path = tmp_path / "private" / "cloud-retries" / "job-cloud-reject.json"
        retry_path.parent.mkdir(parents=True, exist_ok=True)
        retry_path.write_text("{corrupt", encoding="utf-8")
    job = AgentJob(
        job_id="job-cloud-reject",
        kind="cloud_fallback",
        objective="cloud retry",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={"cloud_fallback_approval": approval},
    )
    store = _Store(job)

    class _Runtime(RuntimeCancelMixin):
        data_dir = tmp_path
        _mutation_lock = threading.RLock()
        job_store = store
        rejected = False

        def reject_approval(self, job_id, *, reason):
            assert job_id == job.job_id and "cloud" in reason
            self.rejected = True

    runtime = _Runtime()
    pending = _pending(job.job_id, kind="cloud_fallback")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    result = DurableRuntimeApprovalAdapter().resolve(
        SimpleNamespace(agent_runtime=runtime, model_caller=SimpleNamespace()),
        ConversationScope("conv-a", tmp_path / "scope"),
        decision="reject",
        conversation_id="conv-a",
        turn_id="t1",
        job_id=job.job_id,
        token="",
        expected_fingerprint=_approval_fingerprint(pending),
    )
    assert "rechazado" in str(result).lower()
    assert runtime.rejected


def test_standalone_provider_egress_fails_without_mutating_pending_ui(monkeypatch, tmp_path: Path) -> None:
    job = AgentJob(
        job_id="job-provider-alone",
        kind="provider_egress",
        objective="provider",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={"provider_egress_approval": {"status": "pending"}},
    )
    store = _Store(job)
    runtime = SimpleNamespace(data_dir=tmp_path, _mutation_lock=threading.RLock(), job_store=store)
    pending = _pending(job.job_id, kind="provider_egress")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    engine = SimpleNamespace(agent_runtime=runtime, model_caller=SimpleNamespace())
    with pytest.raises(RuntimeError, match="continuation snapshot"):
        DurableRuntimeApprovalAdapter().resolve(
            engine,
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id=job.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(pending),
        )
    assert store.job.status == JobStatus.AWAITING_APPROVAL.value
    assert not store.saved


def test_provider_egress_approve_resumes_same_private_snapshot_and_consumes(monkeypatch, tmp_path: Path) -> None:
    snapshot = CloudRetrySnapshot(
        attempt_id="fedcba9876543210",
        conversation_id="conv-a",
        selected_cloud_profile="cloud_fallback",
        profile_fingerprint="b" * 64,
        reason="private",
        reasoning_effort="high",
        messages=(ModelMessage(role="user", content="exact private payload"),),
    )
    digest = CloudRetryStore.for_data_dir(tmp_path).save("job-provider-ok", snapshot)
    awaiting = AgentJob(
        job_id="job-provider-ok",
        kind="cloud_fallback",
        objective="provider retry",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={
            "provider_egress_approval": {"status": "pending"},
            "cloud_fallback_retry_state": {"retry_binding_digest": digest},
        },
    )
    running = AgentJob(
        job_id=awaiting.job_id,
        kind=awaiting.kind,
        objective=awaiting.objective,
        input_query=awaiting.input_query,
        status=JobStatus.RUNNING.value,
        artifacts={
            "provider_egress_approval": {"status": "grant_issued"},
            "cloud_fallback_approval": {"status": "retry_committed", "retry_binding_digest": digest},
        },
    )
    store = _Store(awaiting)

    class _Caller:
        resumed = None
        consumed = False

        def resume_cloud_fallback_snapshot(self, loaded, job):
            assert job is running
            self.resumed = loaded
            return SimpleNamespace(response="provider retry ok")

        def mark_provider_egress_consumed_from_job(self, job):
            assert job is running
            self.consumed = True
            return True

    caller = _Caller()

    class _Runtime(RuntimeCancelMixin):
        data_dir = tmp_path
        _mutation_lock = threading.RLock()
        job_store = store
        finished = False

        def approve_provider_egress_retry(self, job_id):
            assert job_id == awaiting.job_id
            store.job = running
            return running

        def commit_cloud_fallback_retry(self, job_id):
            assert job_id == awaiting.job_id
            return running

        def finish_cloud_fallback_retry(self, job_id, *, response="", failed_reason=""):
            assert job_id == awaiting.job_id and response == "provider retry ok" and not failed_reason
            self.finished = True
            settled = replace(running, status=JobStatus.COMPLETED.value, final_result=response)
            store.save(settled)
            return settled

    runtime = _Runtime()
    from nexo.runtime.approval_lifecycle import RuntimeApprovalLifecycleMixin

    runtime.model_caller = caller
    runtime.resolve_cloud_egress_approval = RuntimeApprovalLifecycleMixin.resolve_cloud_egress_approval.__get__(runtime)
    pending = _pending(awaiting.job_id, kind="provider_egress")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    result = DurableRuntimeApprovalAdapter().resolve(
        SimpleNamespace(agent_runtime=runtime, model_caller=caller),
        ConversationScope("conv-a", tmp_path / "scope"),
        decision="approve",
        conversation_id="conv-a",
        turn_id="t1",
        job_id=awaiting.job_id,
        token="",
        expected_fingerprint=_approval_fingerprint(pending),
    )
    assert result == "provider retry ok"
    assert caller.resumed == snapshot
    assert caller.consumed
    assert runtime.finished


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_generic_runtime_approval_uses_runtime_continuation(monkeypatch, tmp_path: Path, decision: str) -> None:
    job = AgentJob(
        job_id=f"job-generic-{decision}",
        kind="patch",
        objective="generic",
        input_query="server-owned job",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    store = _Store(job)

    class _Runtime(RuntimeCancelMixin):
        data_dir = tmp_path
        _mutation_lock = threading.RLock()
        job_store = store
        active_job_id = ""
        approved = False
        rejected = False

        def approve_job(self, job_id, *, confirmation_token):
            assert job_id == job.job_id and confirmation_token == ""
            self.approved = True

        def reject_approval(self, job_id, *, reason):
            assert job_id == job.job_id and reason
            self.rejected = True

        def run_next(self, *, job_id):
            settled = AgentJob(
                job_id=job.job_id,
                kind=job.kind,
                objective=job.objective,
                input_query=job.input_query,
                status=JobStatus.COMPLETED.value,
                final_result="continuation exacta",
            )
            store.save(settled)
            return settled

    runtime = _Runtime()
    pending = _pending(job.job_id, kind="action")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    result = DurableRuntimeApprovalAdapter().resolve(
        SimpleNamespace(agent_runtime=runtime, model_caller=SimpleNamespace()),
        ConversationScope("conv-a", tmp_path / "scope"),
        decision=decision,
        conversation_id="conv-a",
        turn_id="t1",
        job_id=job.job_id,
        token="",
        expected_fingerprint=_approval_fingerprint(pending),
    )
    if decision == "approve":
        assert result == "continuation exacta"
        assert runtime.approved and not runtime.rejected
    else:
        assert "rechazada" in str(result).lower()
        assert runtime.rejected and not runtime.approved


@pytest.mark.parametrize(
    ("decision", "scope_id", "runtime", "caller", "match"),
    [
        ("later", "conv-a", object(), object(), "Decision"),
        ("approve", "other", object(), object(), "otra conversacion"),
        ("approve", "conv-a", None, object(), "no disponibles"),
        ("approve", "conv-a", object(), None, "no disponibles"),
        ("approve", "conv-a", SimpleNamespace(), object(), "sin lock"),
    ],
)
def test_runtime_approval_rejects_invalid_boundary_state(
    tmp_path: Path,
    decision: str,
    scope_id: str,
    runtime: object | None,
    caller: object | None,
    match: str,
) -> None:
    engine = SimpleNamespace(agent_runtime=runtime, model_caller=caller)
    with pytest.raises((ValueError, RuntimeError), match=match):
        DurableRuntimeApprovalAdapter().resolve(
            engine,
            ConversationScope(scope_id, tmp_path / scope_id),
            decision=decision,
            conversation_id="conv-a",
            turn_id="t1",
            job_id="job-a",
            token="",
            expected_fingerprint="a" * 64,
        )


@pytest.mark.parametrize("pending", [None, _pending("different", kind="action")])
def test_runtime_approval_rejects_stale_job_identity(monkeypatch, tmp_path: Path, pending) -> None:
    runtime = SimpleNamespace(_mutation_lock=threading.RLock())
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    with pytest.raises(ValueError, match="ya no esta pendiente"):
        DurableRuntimeApprovalAdapter().resolve(
            SimpleNamespace(agent_runtime=runtime, model_caller=object()),
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id="job-a",
            token="",
            expected_fingerprint="a" * 64,
        )


@pytest.mark.parametrize("fingerprint", [None, "short", "0" * 64])
def test_runtime_approval_rejects_stale_fingerprint(monkeypatch, tmp_path: Path, fingerprint) -> None:
    pending = _pending("job-a", kind="action")
    runtime = SimpleNamespace(_mutation_lock=threading.RLock())
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    with pytest.raises(ValueError, match="cambio"):
        DurableRuntimeApprovalAdapter().resolve(
            SimpleNamespace(agent_runtime=runtime, model_caller=object()),
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id="job-a",
            token="",
            expected_fingerprint=fingerprint,
        )


@pytest.mark.parametrize(
    "mutation",
    [
        {"status": JobStatus.RUNNING.value},
        {"requires_approval": False},
        {"conversation_id": "other"},
        {"approval_status": "approved"},
    ],
)
def test_cloud_approval_revalidates_authoritative_job_state(monkeypatch, tmp_path: Path, mutation) -> None:
    approval = {
        "status": mutation.get("approval_status", "pending"),
        "conversation_id": mutation.get("conversation_id", "conv-a"),
        "retry_binding_digest": "a" * 64,
    }
    job = AgentJob(
        job_id="job-cloud-invalid",
        kind="cloud_fallback",
        objective="cloud",
        input_query="opaque",
        status=mutation.get("status", JobStatus.AWAITING_APPROVAL.value),
        requires_approval=mutation.get("requires_approval", True),
        artifacts={"cloud_fallback_approval": approval},
    )
    runtime = SimpleNamespace(
        data_dir=tmp_path,
        _mutation_lock=threading.RLock(),
        job_store=_Store(job),
    )
    pending = _pending(job.job_id, kind="cloud_fallback")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)

    with pytest.raises(ValueError, match="no esta pendiente"):
        DurableRuntimeApprovalAdapter().resolve(
            SimpleNamespace(agent_runtime=runtime, model_caller=object()),
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id=job.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(pending),
        )


def test_cloud_approval_requires_durable_binding(monkeypatch, tmp_path: Path) -> None:
    job = AgentJob(
        job_id="job-cloud-unbound",
        kind="cloud_fallback",
        objective="cloud",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={"cloud_fallback_approval": {"status": "pending", "conversation_id": "conv-a"}},
    )
    runtime = SimpleNamespace(
        data_dir=tmp_path,
        _mutation_lock=threading.RLock(),
        job_store=_Store(job),
    )
    pending = _pending(job.job_id, kind="cloud_fallback")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    with pytest.raises(ValueError, match="snapshot durable"):
        DurableRuntimeApprovalAdapter().resolve(
            SimpleNamespace(agent_runtime=runtime, model_caller=object()),
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id=job.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(pending),
        )


@pytest.mark.parametrize(("stage_fails", "publish_follow_up"), [(False, True), (False, False), (True, False)])
def test_cloud_retry_second_gate_or_staging_failure_is_terminally_coherent(
    monkeypatch,
    tmp_path: Path,
    stage_fails: bool,
    publish_follow_up: bool,
) -> None:
    snapshot = _snapshot_for_approval()
    digest = CloudRetryStore.for_data_dir(tmp_path).save("job-cloud-egress", snapshot)
    awaiting = AgentJob(
        job_id="job-cloud-egress",
        kind="cloud_fallback",
        objective="cloud",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={
            "cloud_fallback_approval": {
                "status": "pending",
                "conversation_id": "conv-a",
                "retry_binding_digest": digest,
            }
        },
    )
    running = AgentJob(
        job_id=awaiting.job_id,
        kind=awaiting.kind,
        objective=awaiting.objective,
        input_query=awaiting.input_query,
        status=JobStatus.RUNNING.value,
    )
    store = _Store(awaiting)

    class Runtime(RuntimeCancelMixin):
        data_dir = tmp_path
        _mutation_lock = threading.RLock()
        job_store = store
        finished_reason = ""

        def approve_job(self, *_args, **_kwargs):
            store.job = running

        def commit_cloud_fallback_retry(self, _job_id):
            running.artifacts["cloud_fallback_approval"] = {"status": "retry_committed", "retry_binding_digest": digest}
            return running

        def stage_provider_egress_retry(self, _job_id, _required):
            if stage_fails:
                raise OSError("disk full")
            store.job = AgentJob(
                job_id=running.job_id,
                kind=running.kind,
                objective=running.objective,
                input_query=running.input_query,
                status=JobStatus.AWAITING_APPROVAL.value,
                requires_approval=True,
            )

        def finish_cloud_fallback_retry(self, _job_id, *, failed_reason="", response=""):
            del response
            self.finished_reason = failed_reason
            store.job = AgentJob(
                job_id=running.job_id,
                kind=running.kind,
                objective=running.objective,
                input_query=running.input_query,
                status=JobStatus.FAILED.value,
            )
            return store.job

    request = EgressRequest(
        attachment_id="attachment-1",
        conversation_id="conv-a",
        provider="openai_compatible",
        purpose="model_input",
        retention="request",
        permission_mode=PermissionMode.ASK,
        model="cloud-model",
        endpoint="https://api.example.com/v1",
        sha256="a" * 64,
        size_bytes=1,
        media_type="application/pdf",
        display_name="document.pdf",
    )
    required = EgressApprovalRequired(
        request,
        EgressDecision(request.request_id, EgressDisposition.APPROVAL_REQUIRED, "preview"),
    )

    class Caller:
        def resume_cloud_fallback_snapshot(self, _snapshot, _job):
            raise required

    pending = _pending(awaiting.job_id, kind="cloud_fallback")
    follow_up = _pending(awaiting.job_id, kind="provider_egress")

    def detect_pending(_engine, **_kwargs):
        return follow_up if publish_follow_up and store.job is not awaiting else pending

    monkeypatch.setattr(approval_module, "_detect_pending_approval", detect_pending)
    runtime = Runtime()
    from nexo.runtime.approval_lifecycle import RuntimeApprovalLifecycleMixin

    runtime.model_caller = Caller()
    runtime.resolve_cloud_egress_approval = RuntimeApprovalLifecycleMixin.resolve_cloud_egress_approval.__get__(runtime)

    engine = SimpleNamespace(agent_runtime=runtime, model_caller=Caller())

    def invocation():
        return DurableRuntimeApprovalAdapter().resolve(
            engine,
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id=awaiting.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(pending),
        )

    if stage_fails:
        with pytest.raises(OSError, match="disk full"):
            invocation()
        assert "provider egress" in runtime.finished_reason
    elif publish_follow_up:
        assert "segunda aprobacion" in str(invocation())
        assert store.job.status == JobStatus.AWAITING_APPROVAL.value
        assert store.job.requires_approval
        assert engine.last_task_state.status == JobStatus.AWAITING_APPROVAL.value
    else:
        with pytest.raises(RuntimeError, match="estado definitivo"):
            invocation()


def _snapshot_for_approval() -> CloudRetrySnapshot:
    return CloudRetrySnapshot(
        attempt_id="attempt-approval",
        conversation_id="conv-a",
        selected_cloud_profile="cloud-profile",
        profile_fingerprint="a" * 64,
        reason="offline",
        reasoning_effort="high",
        messages=(ModelMessage(role="user", content="private"),),
    )


def test_generic_approval_fails_loudly_when_continuation_changes(monkeypatch, tmp_path: Path) -> None:
    job = AgentJob(
        job_id="job-generic-stale",
        kind="patch",
        objective="generic",
        input_query="opaque",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    runtime = SimpleNamespace(
        data_dir=tmp_path,
        _mutation_lock=threading.RLock(),
        job_store=_Store(job),
        approve_job=lambda *_args, **_kwargs: None,
        run_next=lambda **_kwargs: None,
        active_job_id="",
    )
    pending = _pending(job.job_id, kind="action")
    monkeypatch.setattr(approval_module, "_detect_pending_approval", lambda _engine, **_kwargs: pending)
    with pytest.raises(RuntimeError, match="continuation"):
        DurableRuntimeApprovalAdapter().resolve(
            SimpleNamespace(agent_runtime=runtime, model_caller=object()),
            ConversationScope("conv-a", tmp_path / "scope"),
            decision="approve",
            conversation_id="conv-a",
            turn_id="t1",
            job_id=job.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(pending),
        )
