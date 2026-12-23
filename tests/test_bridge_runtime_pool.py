from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.bridge import protocol
from nexo.bridge.multiplexer import SharedWorkspaceLockAuthority
from nexo.bridge.runtime_pool import ConversationRuntimePool, PoolOperation


def _operation(conversation_id: str, started: list[str]) -> PoolOperation:
    return PoolOperation(conversation_id, f"op-{conversation_id}", lambda: started.append(conversation_id))


def test_pool_default_two_and_fifo_visible() -> None:
    started: list[str] = []
    pool = ConversationRuntimePool()

    first = pool.submit(_operation("a", started))
    second = pool.submit(_operation("b", started))
    third = pool.submit(_operation("c", started))
    if first.state == protocol.RUNTIME_RUNNING:
        _operation("a", started).start()
    if second.state == protocol.RUNTIME_RUNNING:
        _operation("b", started).start()

    assert pool.parallelism == 2
    assert first.state == second.state == protocol.RUNTIME_RUNNING
    assert third.state == protocol.RUNTIME_QUEUED
    assert third.queued_position == 1
    assert [item["conversation_id"] for item in pool.snapshot().queued] == ["c"]

    assert pool.complete("a", "op-a") is True
    assert started == ["a", "b", "c"]


def test_limit_mutation_never_cancels_active_and_drains_fifo() -> None:
    started: list[str] = []
    pool = ConversationRuntimePool(2)
    for conversation_id in ("a", "b"):
        operation = _operation(conversation_id, started)
        assert pool.submit(operation).state == protocol.RUNTIME_RUNNING
        operation.start()
    assert pool.submit(_operation("c", started)).state == protocol.RUNTIME_QUEUED

    pool.set_parallelism(1)
    assert {item["conversation_id"] for item in pool.snapshot().active} == {"a", "b"}
    assert pool.complete("a", "op-a") is True
    assert started == ["a", "b"]
    assert pool.complete("b", "op-b") is True
    assert started == ["a", "b", "c"]


def test_cancel_queued_reindexes_and_same_conversation_is_single_operation() -> None:
    pool = ConversationRuntimePool(1)
    started: list[str] = []
    a = _operation("a", started)
    assert pool.submit(a).state == protocol.RUNTIME_RUNNING
    a.start()
    assert pool.submit(_operation("b", started)).queued_position == 1
    assert pool.submit(_operation("c", started)).queued_position == 2
    assert pool.submit(PoolOperation("a", "op-a-2", lambda: None)).accepted is False

    assert pool.cancel_queued("b", "op-b") is True
    assert [(item["conversation_id"], item["position"]) for item in pool.snapshot().queued] == [("c", 1)]


@pytest.mark.parametrize("value", [0, 9, True, 1.5])
def test_parallelism_rejects_out_of_range_and_bool(value) -> None:
    with pytest.raises(ValueError):
        ConversationRuntimePool().set_parallelism(value)  # type: ignore[arg-type]


def test_restore_marks_running_and_queued_interrupted_without_callbacks() -> None:
    restored = {
        "parallelism": 1,
        "active": [{"conversation_id": "a", "operation_id": "t7"}],
        "queued": [{"conversation_id": "b", "operation_id": "t3", "position": 1}],
    }
    pool = ConversationRuntimePool(restored_state=restored)

    snapshot = pool.snapshot()
    assert snapshot.parallelism == 1
    assert snapshot.active == ()
    assert snapshot.queued == ()
    assert {(item["conversation_id"], item["prior_status"]) for item in snapshot.recovery} == {
        ("a", protocol.RUNTIME_RUNNING),
        ("b", protocol.RUNTIME_QUEUED),
    }


def test_close_preserves_active_and_queued_as_recovery_without_starting_queue() -> None:
    started: list[str] = []
    pool = ConversationRuntimePool(1)
    active = _operation("a", started)
    assert pool.submit(active).state == protocol.RUNTIME_RUNNING
    active.start()
    assert pool.submit(_operation("b", started)).state == protocol.RUNTIME_QUEUED
    pool.close()
    assert started == ["a"]
    assert {(item["conversation_id"], item["prior_status"]) for item in pool.snapshot().recovery} == {
        ("a", protocol.RUNTIME_RUNNING),
        ("b", protocol.RUNTIME_QUEUED),
    }


def _fake_engine(workspace: Path):
    patcher = SimpleNamespace(workspace_locks=None)
    action_executor = SimpleNamespace(workspace_locks=None, patcher=patcher)
    conflicts = SimpleNamespace(workspace_locks=None)
    runtime = SimpleNamespace(
        workspace_locks=None,
        conflict_resolution=conflicts,
        scheduler=SimpleNamespace(conflict_resolution=conflicts),
        executor=SimpleNamespace(action_executor=action_executor),
    )
    return SimpleNamespace(
        conversation_scope=SimpleNamespace(primary_working_directory=workspace),
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=workspace)),
        agent_runtime=runtime,
        patcher=patcher,
        tool_registry=SimpleNamespace(patcher=patcher),
    )


def test_workspace_lock_authority_is_shared_per_canonical_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    authority = SharedWorkspaceLockAuthority(tmp_path / "data")
    engine_a = _fake_engine(workspace)
    engine_b = _fake_engine(workspace)
    authority.bind(engine_a)
    authority.bind(engine_b)

    manager = engine_a.agent_runtime.workspace_locks
    assert manager is engine_b.agent_runtime.workspace_locks
    assert engine_a.patcher.workspace_locks is manager
    assert engine_b.agent_runtime.conflict_resolution.workspace_locks is manager

    first = manager.acquire(job_id="job-a", targets=("same.py",), mode="write")
    second = manager.acquire(job_id="job-b", targets=("same.py",), mode="write")
    assert first.ok is True
    assert second.ok is False
    assert second.conflicts[0].owner_job_id == "job-a"


def test_distinct_workspaces_do_not_share_lock_authority(tmp_path: Path) -> None:
    authority = SharedWorkspaceLockAuthority(tmp_path / "data")
    engine_a = _fake_engine(tmp_path / "repo-a")
    engine_b = _fake_engine(tmp_path / "repo-b")
    authority.bind(engine_a)
    authority.bind(engine_b)
    assert engine_a.agent_runtime.workspace_locks is not engine_b.agent_runtime.workspace_locks


def test_pool_rejects_blank_operation_and_recovers_invalid_persisted_limit() -> None:
    with pytest.raises(ValueError, match="operation_id"):
        PoolOperation("conversation-a", " ", lambda: None)
    assert ConversationRuntimePool(restored_state={"parallelism": True}).parallelism == 2


def test_pool_reports_terminal_states_and_stale_completions() -> None:
    pool = ConversationRuntimePool(1)
    started: list[str] = []
    assert pool.state_for("missing") == protocol.RUNTIME_IDLE
    active = _operation("a", started)
    queued = _operation("b", started)
    assert pool.submit(active).state == protocol.RUNTIME_RUNNING
    assert pool.submit(queued).state == protocol.RUNTIME_QUEUED
    assert pool.state_for("a") == protocol.RUNTIME_RUNNING
    assert pool.state_for("b") == protocol.RUNTIME_QUEUED
    assert pool.has_operation("a") and pool.has_operation("b")
    assert not pool.complete("a", "wrong-operation")
    assert not pool.cancel_queued("missing")
    pool.close(notify=False)
    assert not pool.submit(_operation("c", started)).accepted
    assert pool.close() == ()


def test_pool_clear_recovery_and_change_sink_failure_do_not_rollback() -> None:
    snapshots = []

    def failing_sink(snapshot):
        snapshots.append(snapshot)
        raise OSError("persistence unavailable")

    pool = ConversationRuntimePool(
        restored_state={"active": [{"conversation_id": "a", "operation_id": "turn:1"}]},
        on_change=failing_sink,
    )
    pool.clear_recovery()
    assert pool.snapshot().recovery == ()
    assert snapshots
    assert pool.submit(_operation("a", [])).accepted


def test_pool_callback_failure_releases_slot_and_drains_next() -> None:
    started: list[str] = []
    pool = ConversationRuntimePool(1)
    first = PoolOperation("a", "turn:a", lambda: None)

    def fail_start() -> None:
        raise RuntimeError("worker startup failed")

    assert pool.submit(first).state == protocol.RUNTIME_RUNNING
    assert pool.submit(PoolOperation("b", "turn:b", fail_start)).state == protocol.RUNTIME_QUEUED
    assert pool.submit(PoolOperation("c", "turn:c", lambda: started.append("c"))).state == protocol.RUNTIME_QUEUED
    assert pool.complete("a", "turn:a")
    assert started == ["c"]
    assert pool.state_for("b") == protocol.RUNTIME_IDLE
    assert pool.state_for("c") == protocol.RUNTIME_RUNNING


def test_pool_wait_for_idle_supports_blocking_and_timeout() -> None:
    pool = ConversationRuntimePool(1)
    assert pool.submit(PoolOperation("a", "turn:a", lambda: None)).accepted
    assert not pool.wait_for_idle(timeout=0)

    completed = threading.Event()

    def finish() -> None:
        assert pool.complete("a", "turn:a")
        completed.set()

    worker = threading.Thread(target=finish)
    worker.start()
    assert pool.wait_for_idle(timeout=None)
    worker.join(timeout=2)
    assert completed.is_set()


def test_pool_restore_filters_corrupt_entries_and_deduplicates() -> None:
    restored = {
        "active": [None, {"conversation_id": "../bad", "operation_id": "turn:bad"}],
        "queued": "not-a-list",
        "recovery": [
            None,
            {"conversation_id": "../bad", "operation_id": "turn:1"},
            {"conversation_id": "a", "operation_id": "../bad"},
            {"conversation_id": "a", "operation_id": "turn:1", "prior_status": "completed"},
            {"conversation_id": "a", "operation_id": "turn:1", "prior_status": "queued"},
            {"conversation_id": "a", "operation_id": "turn:1", "prior_status": "running"},
        ],
    }
    recovery = ConversationRuntimePool(restored_state=restored).snapshot().recovery
    assert recovery == (
        {
            "conversation_id": "a",
            "operation_id": "turn:1",
            "status": protocol.RUNTIME_INTERRUPTED,
            "prior_status": protocol.RUNTIME_RUNNING,
        },
    )
