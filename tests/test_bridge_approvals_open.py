from __future__ import annotations

from dataclasses import replace

import pytest

from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
from nexo.jobs import AgentJob
from nexo.mcp_approval_broker import McpApprovalBroker
from tests.test_bridge_library_actions import client  # noqa: F401 - fixture con engine y multiplexer reales


def test_selects_exact_job_without_mutating_or_approving_other_jobs(client):
    client.call("approval.list")
    session = client.mux._sessions["a"]
    session._runtime_approvals = DurableRuntimeApprovalAdapter()  # el helper de grafo omite los service ports de stdio
    runtime = session.engine.agent_runtime
    first = runtime.job_store.create(
        replace(
            AgentJob.create(kind="turn", objective="Primero", input_query="x"),
            status="awaiting_approval",
            requires_approval=True,
        )
    )
    second = runtime.job_store.create(
        replace(
            AgentJob.create(kind="turn", objective="Segundo", input_query="x"),
            status="awaiting_approval",
            requires_approval=True,
        )
    )
    third = runtime.job_store.create(
        replace(AgentJob.create(kind="turn", objective="Cola ajena", input_query="x"), priority=100)
    )
    rows = client.call("approval.list")[-1]["items"]
    selected = next(row for row in rows if row["job_id"] == second.job_id)
    active = runtime.active_job_id
    reply = client.call("approval.action", operation="open", approval_id=selected["id"])[-1]
    assert reply["type"] == "approval.action.result", reply
    assert runtime.active_job_id == active and runtime.get_job(second.job_id).status == "awaiting_approval"
    event = next(e for e in client.events if e["type"] == "approval")
    assert event["job_id"] == second.job_id
    called = []

    class Executor:
        def execute(self, job, **kwargs):
            called.append(job.job_id)
            return replace(job, status="completed", final_result="done")

    runtime.executor = Executor()
    session.handle(
        {
            "type": "approve",
            "id": "approve-selected",
            "conversation_id": "a",
            "turn_id": event["turn_id"],
            "job_id": second.job_id,
        }
    )
    session.wait(5)
    assert called == [second.job_id], client.events
    assert runtime.get_job(second.job_id).status == "completed"
    assert runtime.get_job(first.job_id).status == "awaiting_approval"
    assert runtime.get_job(third.job_id).status == "queued"
    assert client.call("approval.action", operation="open", approval_id=selected["id"])[-1]["type"] == "error"


def _mcp(client):
    client.call("approval.list")
    data = client.mux._sessions["a"].engine.project_context.profile.data_dir
    broker = McpApprovalBroker(approvals_dir=data / "mcp_approvals")
    pending = broker.create(
        "write_file", {"path": "file.txt", "content": "private-body"}, "workspace_write", "confirm_strict"
    )
    item = next(row for row in client.call("approval.list")[-1]["items"] if row["source"] == "mcp")
    assert item["risk"] == "high"
    opened = client.call("approval.action", operation="open", approval_id=item["id"])[-1]
    assert opened["type"] == "approval.action.result", opened
    result = opened["result"]
    assert result["details"]["payload_digest"] == pending.payload_digest
    assert result["status"] == "approval_required" and "private-body" not in repr(client.events)
    return broker, pending, item, result


@pytest.mark.parametrize("operation", ["approve", "reject"])
def test_mcp_host_grant_is_exact_single_use_and_never_sends_args(client, operation):
    broker, pending, item, result = _mcp(client)
    assert (
        client.call(
            "approval.action",
            operation=operation,
            approval_id=item["id"],
            grant_id=result["approval_id"],
            confirmation_token="wrong",
        )[-1]["type"]
        == "error"
    )
    reply = client.call(
        "approval.action",
        operation=operation,
        approval_id=item["id"],
        grant_id=result["approval_id"],
        confirmation_token=result["confirmation_token"],
    )[-1]
    assert reply["type"] == "approval.action.result", reply
    assert reply["result"]["status"] == ("approved" if operation == "approve" else "rejected")
    if operation == "approve":
        assert not broker.consume(pending.approval_id, "write_file", {"path": "other"})
        assert broker.consume(pending.approval_id, "write_file", {"path": "file.txt", "content": "private-body"})
        assert not broker.consume(pending.approval_id, "write_file", {"path": "file.txt", "content": "private-body"})
    else:
        assert not McpApprovalBroker(approvals_dir=broker._approvals_dir).consume(
            pending.approval_id, "write_file", {"path": "file.txt", "content": "private-body"}
        )
    assert (
        client.call(
            "approval.action",
            operation=operation,
            approval_id=item["id"],
            grant_id=result["approval_id"],
            confirmation_token=result["confirmation_token"],
        )[-1]["type"]
        == "error"
    )


def test_mcp_grant_cannot_be_redeemed_by_another_conversation(client):
    _, _, item, result = _mcp(client)
    reply = client.call(
        "approval.action",
        conversation_id="b",
        operation="approve",
        approval_id=item["id"],
        grant_id=result["approval_id"],
        confirmation_token=result["confirmation_token"],
    )[-1]
    assert reply["type"] == "error"
