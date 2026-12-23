from __future__ import annotations

import json
from pathlib import Path

import pytest

from nexo.agent_actions import AgentActionParser
from nexo.approval_grants import ApprovalGrant, validate_approval_grant


def _grant(
    *,
    job_id: str = "job-1",
    action_id: str = "act-1",
    action_type: str = "apply_patch",
    args: dict[str, object] | None = None,
    risk_class: str = "FILE_WRITE",
    confirmation_policy: str = "confirm",
    confirmation_token: str = "",
) -> ApprovalGrant:
    return ApprovalGrant.create(
        job_id=job_id,
        action_id=action_id,
        action_type=action_type,
        args=args or {"changes": [{"path": "app.py", "content": "print(1)\n"}]},
        risk_class=risk_class,
        confirmation_policy=confirmation_policy,
        confirmation_token=confirmation_token,
    )


def _validate(
    grant: ApprovalGrant,
    *,
    job_id: str = "job-1",
    action_id: str = "act-1",
    action_type: str = "apply_patch",
    args: dict[str, object] | None = None,
    risk_class: str = "FILE_WRITE",
    confirmation_policy: str = "confirm",
    confirmation_token: str = "",
) -> tuple[bool, str]:
    return validate_approval_grant(
        grant.to_dict(),
        job_id=job_id,
        action_id=action_id,
        action_type=action_type,
        args=args or {"changes": [{"path": "app.py", "content": "print(1)\n"}]},
        risk_class=risk_class,
        confirmation_policy=confirmation_policy,
        confirmation_token=confirmation_token,
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"action_type": "apply_patch", "args": {"approved": True, "changes": []}},
        {"action_type": "run_safe_command", "args": {"confirmation_token": "rm"}},
        {"action_type": "run_safe_command", "approval_grant": {"grant_id": "x"}},
    ],
)
def test_model_generated_actions_reject_reserved_approval_fields(payload: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="reservados"):
        AgentActionParser().parse(json.dumps(payload))


def test_approval_grant_is_bound_to_action_id_payload_and_risk() -> None:
    grant = _grant()

    assert _validate(grant) == (True, "")
    assert _validate(grant, action_id="act-2") == (False, "approval_grant_action_mismatch")
    assert _validate(
        grant,
        args={"changes": [{"path": "app.py", "content": "print(2)\n"}]},
    ) == (False, "approval_grant_payload_mismatch")
    assert _validate(grant, risk_class="FILE_CREATE") == (False, "approval_grant_risk_mismatch")


def test_approval_grant_is_one_shot_after_consumption() -> None:
    consumed = _grant().consumed_copy()

    assert _validate(consumed) == (False, "approval_grant_consumed")


def test_confirm_strict_grant_is_bound_to_exact_token_hash() -> None:
    grant = _grant(confirmation_policy="confirm_strict", confirmation_token=".env")

    assert _validate(grant, confirmation_policy="confirm_strict", confirmation_token=".env") == (True, "")
    assert _validate(grant, confirmation_policy="confirm_strict", confirmation_token="other") == (
        False,
        "approval_grant_risk_mismatch",
    )


def test_fresh_grant_has_future_expiry_and_validates() -> None:
    # GAP-NEXO-005: create() ahora liga un TTL; un grant fresco valida.
    grant = _grant()
    assert grant.expires_at  # expiry seteado
    assert _validate(grant) == (True, "")


def test_expired_grant_is_rejected() -> None:
    # GAP-NEXO-005: un grant con TTL vencido NO puede consumirse. Cierra el
    # reuso indefinido tras restart / resume_jobs (grants sobreviven al disco).
    grant = _grant()
    payload = grant.to_dict()
    payload["expires_at"] = "2000-01-01T00:00:00Z"
    assert validate_approval_grant(
        payload,
        job_id="job-1",
        action_id="act-1",
        action_type="apply_patch",
        args={"changes": [{"path": "app.py", "content": "print(1)\n"}]},
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
    ) == (False, "approval_grant_expired")


def test_legacy_grant_without_expiry_parses_safely_but_fails_closed_as_expired() -> None:
    # #0464: los grants heredados sin `expires_at` siguen deserializándose para
    # compatibilidad de lectura, pero fail-closed al consumir/validar (sin
    # autorización eterna; exigen nueva aprobación).
    grant = _grant()
    payload = grant.to_dict()
    payload["expires_at"] = ""
    parsed = ApprovalGrant.from_dict(payload)
    assert parsed is not None
    assert parsed.expires_at == ""
    assert validate_approval_grant(
        payload,
        job_id="job-1",
        action_id="act-1",
        action_type="apply_patch",
        args={"changes": [{"path": "app.py", "content": "print(1)\n"}]},
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
    ) == (False, "approval_grant_expired")


@pytest.mark.parametrize("bad_ttl", [0, -1, -60])
def test_create_rejects_non_positive_ttl(bad_ttl: int) -> None:
    with pytest.raises(ValueError, match="TTL"):
        ApprovalGrant.create(
            job_id="job-1",
            action_id="act-1",
            action_type="apply_patch",
            args={"changes": [{"path": "app.py", "content": "print(1)\n"}]},
            risk_class="FILE_WRITE",
            confirmation_policy="confirm",
            ttl_seconds=bad_ttl,
        )


@pytest.mark.parametrize(
    "expires_at",
    [
        "",
        "   ",
        "no-es-fecha",
        "2099-01-01T00:00:00",  # naive sin zona UTC -> fail closed
        12345,
        None,
    ],
)
def test_validate_rejects_missing_malformed_or_naive_expiry(expires_at: object) -> None:
    payload = _grant().to_dict()
    payload["expires_at"] = expires_at
    assert validate_approval_grant(
        payload,
        job_id="job-1",
        action_id="act-1",
        action_type="apply_patch",
        args={"changes": [{"path": "app.py", "content": "print(1)\n"}]},
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
    ) == (False, "approval_grant_expired")


def test_validate_fails_closed_on_exact_utc_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, timezone

    import nexo.approval_grants as grants_mod

    class FixedDateTime(datetime):
        current = datetime(2026, 12, 4, 15, 0, 0, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz is None else cls.current.astimezone(tz)

    monkeypatch.setattr(grants_mod, "datetime", FixedDateTime)
    grant = ApprovalGrant.create(
        job_id="job-1",
        action_id="act-1",
        action_type="apply_patch",
        args={"changes": [{"path": "app.py", "content": "print(1)\n"}]},
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
        ttl_seconds=60,
    )
    assert grant.expires_at == "2026-12-04T15:01:00Z"
    assert _validate(grant) == (True, "")

    FixedDateTime.current = datetime(2026, 12, 4, 15, 1, 0, tzinfo=timezone.utc)
    assert _validate(grant) == (False, "approval_grant_expired")


def test_mcp_broker_and_provider_egress_boundary_and_nan_ttl_fail_closed() -> None:
    from nexo.conversation_scope import PermissionMode
    from nexo.mcp_approval_broker import McpApprovalRequest
    from nexo.provider_egress import EgressDisposition, EgressRequest, PermissionModeEgressDecisionPort

    req = McpApprovalRequest(
        approval_id="mcpappr_1",
        tool="write_file",
        payload_digest="x",
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
        created_at=100.0,
        ttl_seconds=30.0,
    )
    assert req.is_expired(129.9) is False
    assert req.is_expired(130.0) is True
    assert (
        McpApprovalRequest(
            approval_id="mcpappr_nan",
            tool="write_file",
            payload_digest="x",
            risk_class="FILE_WRITE",
            confirmation_policy="confirm",
            created_at=100.0,
            ttl_seconds=float("nan"),
        ).is_expired(101.0)
        is True
    )

    now = [100.0]
    port = PermissionModeEgressDecisionPort(
        grant_ttl_seconds=10.0,
        clock=lambda: now[0],
        cloud_policy=lambda _req: True,
    )
    egress_req = EgressRequest(
        attachment_id="att-1",
        conversation_id="conv-1",
        provider="openai",
        purpose="code_review",
        retention="request",
        permission_mode=PermissionMode.ASK,
        model="gpt-4o",
        endpoint="https://api.openai.com/v1/responses",
        sha256="a" * 64,
        size_bytes=12,
        media_type="text/plain",
        display_name="app.py",
    )
    port.grant_once(egress_req.request_id)
    now[0] = 110.0
    decision = port.decide(egress_req)
    assert decision.disposition == EgressDisposition.APPROVAL_REQUIRED
    with pytest.raises(ValueError, match="positivo"):
        port.grant_once(egress_req.request_id, ttl_seconds=0)


def test_approval_grant_end_to_end_migration_replay_revocation_retry_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from datetime import datetime, timezone

    import nexo.approval_grants as grants_mod
    from nexo.agent_actions import ActionExecutor, AgentAction, AgentActionParser
    from nexo.conversation_scope import ConversationScopeStore, PermissionMode
    from nexo.filesystem_scope import FilesystemScopeResolver
    from nexo.jobs import AgentJob, JobStatus
    from nexo.mcp_approval_broker import McpApprovalBroker
    from nexo.patcher import RepoPatcher
    from nexo.project_context import ProjectContextManager
    from nexo.runtime.approvals import ApprovalGate
    from nexo.runtime.execution_approvals import approval_grant_for_action, consume_approval_grant
    from nexo.runtime.storage import JobStore

    class ControlledClock(datetime):
        current = datetime(2026, 12, 4, 16, 0, 0, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz is None else cls.current.astimezone(tz)

    monkeypatch.setattr(grants_mod, "datetime", ControlledClock)
    # Un env var <= 0 nunca emite TTL 0 / vacio; cae al default positivo.
    monkeypatch.setenv("NEXO_APPROVAL_GRANT_TTL_SECONDS", "0")
    env_fallback = _grant()
    assert env_fallback.expires_at == "2026-12-04T17:00:00Z"

    monkeypatch.setenv("NEXO_APPROVAL_GRANT_TTL_SECONDS", "60")
    project_a = tmp_path / "proj_a"
    project_a.mkdir()
    (project_a / "app.py").write_text("x = 1\n", encoding="utf-8")
    data_a = tmp_path / "data_a"
    store_a = JobStore.for_data_dir(data_a)
    scope_store_a = ConversationScopeStore(data_a)
    scope_a = scope_store_a.create("conv-a").open_as_project(project_a, data_root=data_a)
    scope_a = scope_a.with_permission_mode(PermissionMode.ASK)
    scope_store_a.save(scope_a)
    ctx_a = ProjectContextManager.from_conversation_scope(
        scope_a, scope_store_a.conversation_dir(scope_a.conversation_id) / "runtime", ".chatbot_data"
    )
    resolver_a = FilesystemScopeResolver(ctx_a, scope_a, scope_store_a)
    executor_a = ActionExecutor(project_context=ctx_a, patcher=RepoPatcher(ctx_a), permission_scope_resolver=resolver_a)

    action = AgentActionParser().parse(
        json.dumps(
            {
                "action_id": "act-e2e",
                "action_type": "apply_patch",
                "args": {"changes": [{"path": "app.py", "operation": "replace", "content": "x = 2\n"}]},
            }
        )
    )[0]
    job = AgentJob.create(
        kind="mission",
        objective="actualizar app",
        input_query="actualizar app",
        autonomous=True,
    )

    # 1. Emision positiva de TTL y persistencia ante reinicio.
    grant = ApprovalGrant.create(
        job_id=job.job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
    )
    assert grant.expires_at == "2026-12-04T16:01:00Z"

    # 2. Migracion: job persistido con grant heredado sin expires_at carga sin crash, pero falla cerrado al ejecutar.
    legacy_payload = {**grant.to_dict(), "expires_at": ""}
    job = (
        job.transition_to(JobStatus.PLANNING.value, reason="plan")
        .transition_to(JobStatus.RUNNING.value, reason="test")
        .with_runtime_payload(
            artifacts={"actions": [action.to_dict()], "approval_grants": [legacy_payload]},
        )
    )
    store_a.save(job)
    reloaded = store_a.get(job.job_id)
    assert reloaded is not None
    found_legacy = approval_grant_for_action(reloaded, action)
    assert found_legacy is not None and found_legacy["expires_at"] == ""
    legacy_res = executor_a.execute(action, job_id=reloaded.job_id, approval_grant=found_legacy)
    assert legacy_res.requires_approval is True
    assert legacy_res.action.result.get("reason") == "approval_grant_expired"

    # 3. Aprobar con reloj controlado -> expirar -> reintentar con nuevo grant fresco -> consume una sola vez.
    grant_1 = ApprovalGrant.create(
        job_id=reloaded.job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
        ttl_seconds=30,
    )
    job_with_g1 = reloaded.with_runtime_payload(
        artifacts={**reloaded.artifacts, "approval_grants": [legacy_payload, grant_1.to_dict()]},
    )
    store_a.save(job_with_g1)
    selected = approval_grant_for_action(job_with_g1, action)
    assert selected is not None and selected["grant_id"] == grant_1.grant_id

    # Payload distinto o proyecto/job distinto falla cerrado.
    wrong_payload_res = executor_a.execute(
        AgentAction(
            action_id=action.action_id,
            action_type=action.action_type,
            args={"changes": [{"path": "app.py", "content": "x = 999\n"}]},
        ),
        job_id=job_with_g1.job_id,
        approval_grant=grant_1.to_dict(),
    )
    assert wrong_payload_res.requires_approval is True
    assert wrong_payload_res.action.result.get("reason") == "approval_grant_payload_mismatch"
    other_job_res = executor_a.execute(action, job_id="job-otro-proyecto", approval_grant=grant_1.to_dict())
    assert other_job_res.action.result.get("reason") == "approval_grant_job_mismatch"

    # Avanza reloj al borde exacto de expiracion de grant_1 -> expira y bloquea consumo.
    ControlledClock.current = datetime(2026, 12, 4, 16, 0, 30, tzinfo=timezone.utc)
    expired_res = executor_a.execute(action, job_id=job_with_g1.job_id, approval_grant=grant_1.to_dict())
    assert expired_res.requires_approval is True
    assert expired_res.action.result.get("reason") == "approval_grant_expired"

    # Reaprobacion tras expiracion via ApprovalGate + reinicio del JobStore -> consume el nuevo grant.
    paused = replace(
        job_with_g1.transition_to(JobStatus.AWAITING_APPROVAL.value, reason="retry_after_expiry").with_runtime_payload(
            artifacts={
                **job_with_g1.artifacts,
                "pending_action": {
                    "action_id": action.action_id,
                    "action_type": action.action_type,
                    "risk_class": "FILE_WRITE",
                    "confirmation_policy": "confirm",
                },
            }
        ),
        requires_approval=True,
    )
    approved_job = ApprovalGate().approve(paused)
    store_a.save(approved_job)
    restarted_store = JobStore.for_data_dir(data_a)
    restarted_job = restarted_store.get(approved_job.job_id)
    assert restarted_job is not None
    fresh_grant = approval_grant_for_action(restarted_job, action)
    assert fresh_grant is not None and fresh_grant["grant_id"] != grant_1.grant_id
    applied_res = executor_a.execute(action, job_id=restarted_job.job_id, approval_grant=fresh_grant)
    assert applied_res.action.status == "completed"
    assert (project_a / "app.py").read_text(encoding="utf-8") == "x = 2\n"

    # Consumir en el job y probar replay tras reinicio -> rechazado.
    consumed_job = consume_approval_grant(restarted_job, action)
    restarted_store.save(consumed_job)
    after_restart = restarted_store.get(consumed_job.job_id)
    assert after_restart is not None
    assert approval_grant_for_action(after_restart, action) is None
    consumed_payload = consumed_job.artifacts["approval_grants"][-1]
    replay_res = executor_a.execute(action, job_id=after_restart.job_id, approval_grant=consumed_payload)
    assert replay_res.requires_approval is True
    assert replay_res.action.result.get("reason") == "approval_grant_consumed"

    # Revocacion y proyecto distinto en broker MCP persistente entre reinicios.
    approvals_dir = data_a / "mcp_approvals"
    broker_1 = McpApprovalBroker(
        ttl_seconds=60.0,
        approvals_dir=approvals_dir,
        policy_state_provider=lambda: ("proj_a", "gen_1"),
    )
    mcp_req = broker_1.create("write_file", {"path": "app.py"}, "FILE_WRITE", "confirm")
    assert broker_1.approve(mcp_req.approval_id) is True
    broker_restarted_other_proj = McpApprovalBroker(
        ttl_seconds=60.0,
        approvals_dir=approvals_dir,
        policy_state_provider=lambda: ("proj_b", "gen_1"),
    )
    assert broker_restarted_other_proj.consume_checked(mcp_req.approval_id, "write_file", {"path": "app.py"}) == (
        False,
        "project_mismatch",
    )
    mcp_req_2 = broker_1.create("write_file", {"path": "app.py"}, "FILE_WRITE", "confirm")
    assert broker_1.deny(mcp_req_2.approval_id) is True
    assert broker_1.consume_checked(mcp_req_2.approval_id, "write_file", {"path": "app.py"}) == (
        False,
        "not_found_or_consumed",
    )
