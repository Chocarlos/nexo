"""Bandeja de aprobaciones de solo lectura (F3.5): fuentes, redaccion, ids y handlers."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import nexo.bridge.handlers.approvals as approvals_handler
from nexo.approvals_inbox import (
    ApprovalItem,
    ApprovalsInbox,
    ToolApprovalSnapshot,
    job_approvals,
    mcp_approvals,
    tool_approvals,
)
from nexo.bridge import protocol
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.conversation_scope import ConversationScope
from nexo.jobs import AgentJob
from nexo.mcp_approval_broker import McpApprovalBroker

SECRET = "sk-live-secret-value-123456"


class _Runtime:
    def __init__(self, *jobs: AgentJob) -> None:
        self._jobs = jobs

    def list_jobs(self, *statuses: str) -> tuple[AgentJob, ...]:
        return self._jobs


def _job(status: str, **kwargs: Any) -> AgentJob:
    base = AgentJob.create(kind="turn", objective=f"arreglar con {SECRET}", input_query="q")
    return replace(base, status=status, **kwargs)


def test_job_source_lists_only_pending_jobs_and_redacts() -> None:
    runtime = _Runtime(
        _job("awaiting_approval"),
        _job("running", pending_patch={"diff": "x"}),
        _job("completed", pending_patch={"diff": "x"}),
        _job("running"),
    )
    items = job_approvals(runtime, "proj")
    assert sorted(item.kind for item in items) == ["action", "patch"]
    assert all(item.source == "jobs" and item.project_id == "proj" and item.job_id for item in items)
    assert SECRET not in repr(items)


def test_job_source_distinguishes_egress_and_cloud_approvals() -> None:
    job = _job(
        "awaiting_approval",
        artifacts={"cloud_fallback_approval": {"status": "pending"}, "provider_egress_approval": {"status": "pending"}},
    )
    assert sorted(item.kind for item in job_approvals(_Runtime(job), "p")) == ["cloud_fallback", "provider_egress"]


def test_tool_source_item_has_no_payload_fields() -> None:
    items = tool_approvals([ToolApprovalSnapshot("appr_1", f"run {SECRET}", True, 1_700_000_000.0)], "p", "conv")
    assert len(items) == 1
    item = items[0]
    assert (item.source, item.kind, item.risk, item.session_id) == ("tools", "tool", "high", "conv")
    assert SECRET not in repr(item)
    assert set(item.to_dict()) == {
        "id",
        "source",
        "kind",
        "summary",
        "risk",
        "created_at",
        "project_id",
        "session_id",
        "job_id",
    }


def test_mcp_source_reads_without_consuming(tmp_path: Path) -> None:
    broker = McpApprovalBroker(approvals_dir=tmp_path)
    request = broker.create("mcp.tool", {"token": SECRET}, "high", "strict")
    first = mcp_approvals(broker, "p")
    again = mcp_approvals(McpApprovalBroker(approvals_dir=tmp_path), "p")
    assert [i.id for i in first] == [i.id for i in again]
    assert len(first) == 1
    assert SECRET not in repr(first)
    assert broker.get(request.approval_id) is not None
    broker.approve(request.approval_id)
    assert mcp_approvals(broker, "p") == ()


def test_ids_are_stable_and_unique_per_identity() -> None:
    snap = ToolApprovalSnapshot("appr_1", "x", False, 1.0)
    a = tool_approvals([snap], "p", "s1")[0]
    assert a.id == tool_approvals([snap], "p", "s1")[0].id
    assert a.id != tool_approvals([snap], "p", "s2")[0].id
    assert a.id != tool_approvals([snap], "q", "s1")[0].id


def test_inbox_deduplicates_and_fails_loudly() -> None:
    snap = ToolApprovalSnapshot("appr_1", "x", False, 1.0)
    inbox = ApprovalsInbox([lambda: tool_approvals([snap], "p", "s"), lambda: tool_approvals([snap], "p", "s")])
    assert len(inbox.list()) == 1
    assert inbox.get(inbox.list()[0].id) == inbox.list()[0]
    assert inbox.get("nada") is None

    def boom() -> tuple[ApprovalItem, ...]:
        raise RuntimeError("fuente caida")

    with pytest.raises(RuntimeError):
        ApprovalsInbox([boom]).list()


class _Engine:
    def __init__(self, scope: ConversationScope) -> None:
        self.conversation_scope = scope
        self.pending_patch = None
        self.pending_action = None
        self.pending_plan = None
        self.agent_runtime = None
        self.event_bus = None

    def close(self) -> None:
        return None


def _mux(tmp_path: Path, **kwargs: Any) -> tuple[BridgeMultiplexer, list[dict[str, Any]]]:
    emitted: list[dict[str, Any]] = []
    mux = BridgeMultiplexer(
        lambda cid: _Engine(ConversationScope(cid, tmp_path / cid)),
        emitted.append,
        initial_conversation_id="a",
        **kwargs,
    )
    return mux, emitted


def _ready(mux: BridgeMultiplexer, emitted: list[dict[str, Any]]) -> dict[str, Any]:
    mux.handle({"type": "hello", "id": "h"})
    return next(e for e in emitted if e.get("type") == "ready")


def test_handlers_list_and_get_through_the_bridge(tmp_path: Path) -> None:
    mux, emitted = _mux(tmp_path)
    assert mux.handle({"type": "approval.list", "id": 1, "conversation_id": "a"}) is True
    mux.wait(5)
    assert emitted[-1] == {"type": "approval.list.result", "id": 1, "conversation_id": "a", "items": []}
    assert mux.handle({"type": "approval.get", "id": 2, "conversation_id": "a", "approval_id": "nope"}) is True
    mux.wait(5)
    assert emitted[-1] == {"type": "approval.get.result", "id": 2, "conversation_id": "a", "item": None}
    mux.close()


def test_handler_lists_pending_tool_approvals_of_open_sessions(tmp_path: Path) -> None:
    mux, emitted = _mux(tmp_path)
    mux.handle({"type": "approval.list", "id": 0, "conversation_id": "a"})
    mux.wait(5)
    (session,) = mux.open_sessions()
    assert session._create_tool_approval("run_tests", {}, True, {}, "op-1", threading.Event()) is not None  # noqa: SLF001
    mux.handle({"type": "approval.list", "id": 3, "conversation_id": "a"})
    mux.wait(5)
    items = emitted[-1]["items"]
    assert [(i["source"], i["kind"], i["risk"]) for i in items] == [("tools", "tool", "high")]
    mux.handle({"type": "approval.get", "id": 4, "conversation_id": "a", "approval_id": items[0]["id"]})
    mux.wait(5)
    assert emitted[-1]["item"] == items[0]
    mux.close()


def test_get_rejects_invalid_approval_id_with_correlated_error(tmp_path: Path) -> None:
    mux, emitted = _mux(tmp_path)
    mux.handle({"type": "approval.get", "id": 5, "conversation_id": "a", "approval_id": ""})
    mux.wait(5)
    assert emitted[-1]["type"] == "error"
    assert emitted[-1]["id"] == 5
    mux.close()


def test_feature_is_announced_only_with_the_handlers_registered(tmp_path: Path) -> None:
    with_handlers, emitted_a = _mux(tmp_path)
    without, emitted_b = _mux(tmp_path, request_handlers={})
    ready_a = _ready(with_handlers, emitted_a)["capabilities"]
    ready_b = _ready(without, emitted_b)["capabilities"]
    assert ready_a["features"].get("approvals") == 1
    assert "approvals" not in ready_b["features"]
    assert protocol.REQ_APPROVAL_LIST not in ready_a["core"]["requests"]
    assert protocol.REQ_APPROVAL_GET not in ready_a["core"]["requests"]
    assert approvals_handler.features({}) == {}
    with_handlers.close()
    without.close()


def test_slow_source_does_not_block_the_reader_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow_inbox(context: Any) -> ApprovalsInbox:
        def source() -> tuple[ApprovalItem, ...]:
            release.wait(5)
            return ()

        return ApprovalsInbox([source])

    monkeypatch.setattr(approvals_handler, "inbox_for_context", slow_inbox)
    mux, emitted = _mux(tmp_path)
    started = time.monotonic()
    assert mux.handle({"type": "approval.list", "id": 6, "conversation_id": "a"}) is True
    assert time.monotonic() - started < 1.0
    assert not any(e.get("type") == "approval.list.result" for e in emitted)
    release.set()
    mux.wait(5)
    assert emitted[-1]["type"] == "approval.list.result"
    mux.close()
