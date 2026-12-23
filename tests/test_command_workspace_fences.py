from __future__ import annotations

import threading
import time

import pytest

from nexo.cancellation import cancellation_scope
from nexo.conversation_scope import PermissionMode
from nexo.tool_execution_fences import command_workspace_fence, turn_test_workspace
from tests.test_file_mutation_workspace_fences import Env


@pytest.mark.parametrize("competing", [False, True])
def test_turn_tests_acquire_and_release_their_own_workspace_fence(tmp_path, competing):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    original = env.lock("turn")
    if competing:
        assert env.locks.acquire(job_id="other", targets=("other.txt",), mode="write").ok

    with (
        turn_test_workspace("turn", original, lock_required=True),
        command_workspace_fence(
            env.registry, "run_tests", source="turn_tool_loop", job_id="", lock_result=None, lock_required=False
        ) as fence,
    ):
        if competing:
            assert fence.failure is not None and fence.failure.blocked_reason == "workspace_locked"
        else:
            assert fence.failure is None
            assert any(lock.target == "*" and lock.owner_job_id == "turn" for lock in env.locks.list_locks())

    assert env.locks.validate_write_access("turn", targets=(env.target.name,), lock_result=original)
    assert all(lock.target != "*" for lock in env.locks.list_locks())


@pytest.mark.parametrize("source", [None, "made_up"])
def test_missing_or_unrecognized_source_cannot_claim_another_jobs_fence(tmp_path, source):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    fence = env.lock("victim")
    context = {} if source is None else {"_source": source}
    result = env.registry.execute(
        "write_file",
        path=str(env.target),
        content="forged",
        _job_id="victim",
        _workspace_lock_result=fence,
        **context,
    )
    assert result.status == "blocked", result
    assert env.target.read_text() == "base\n"


@pytest.mark.parametrize("source", ["mcp", "http", "composer"])
def test_external_command_does_not_launch_in_a_workspace_owned_by_another_job(tmp_path, source):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    env.lock("owner")
    (env.working / "marker.py").write_text("from pathlib import Path\nPath('command-effect.txt').write_text('bad')\n")
    result = env.registry.execute("run_command", command="python marker.py", _source=source)
    assert result.status == "blocked", result
    assert not (env.working / "command-effect.txt").exists()


def wait_for(path, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    pytest.fail(f"no marker: {path.name}")


def test_command_holds_whole_workspace_fence_until_child_exits(tmp_path):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    (env.working / "marker.py").write_text(
        "from pathlib import Path\nimport time\nPath('started').write_text('yes')\n"
        "while not Path('release').exists(): time.sleep(.02)\n"
    )
    outcome = {}
    worker = threading.Thread(
        target=lambda: outcome.setdefault(
            "result",
            env.registry.execute(
                "run_command",
                command="python marker.py",
                _source="mcp",
                timeout_seconds=8,
            ),
        ),
        daemon=True,
    )
    worker.start()
    try:
        wait_for(env.working / "started")
        other = env.locks.acquire(job_id="other", targets=("t.txt",), mode="write")
        assert not other.ok
    finally:
        (env.working / "release").touch()
        worker.join(12)
    assert not worker.is_alive()
    assert outcome["result"].status == "ok"
    assert env.locks.list_locks() == ()


def test_revoking_command_fence_stops_child_before_late_effect(tmp_path):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    (env.working / "marker.py").write_text(
        "from pathlib import Path\nimport time\nPath('started').write_text('yes')\n"
        "while not Path('release').exists(): time.sleep(.02)\nPath('late-effect').write_text('bad')\n"
    )
    outcome = {}
    worker = threading.Thread(
        target=lambda: outcome.setdefault(
            "result",
            env.registry.execute(
                "run_command",
                command="python marker.py",
                _source="http",
                timeout_seconds=60,
            ),
        ),
        daemon=True,
    )
    worker.start()
    try:
        wait_for(env.working / "started")
        locks = env.locks.list_locks()
        assert locks
        for lock in locks:
            env.locks.force_release(lock.owner_job_id, reason="test takeover")
        # The child cannot finish naturally before this assertion. Cancellation
        # must stop it, rather than racing a two-second sleep on a busy runner.
        worker.join(10)
        assert not worker.is_alive()
        assert outcome["result"].status != "ok"
        assert not (env.working / "late-effect").exists()
    finally:
        (env.working / "release").touch()
        worker.join(5)


def test_borrowed_runtime_workspace_fence_is_preserved_after_command(tmp_path):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    fence = env.lock("owner", target="*")
    (env.working / "marker.py").write_text("from pathlib import Path\nPath('own-effect').write_text('yes')\n")
    result = env.registry.execute(
        "run_command",
        command="python marker.py",
        _source="agent_runtime",
        _job_id="owner",
        _workspace_lock_result=fence,
        _workspace_lock_required=True,
    )
    assert result.status == "ok", result
    assert env.locks.validate_write_access("owner", targets=("*",), lock_result=fence)


def test_stale_runtime_command_fence_cannot_launch(tmp_path):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    fence = env.lock("owner", target="*")
    env.locks.release_job("owner", lock_result=fence)
    env.lock("new-owner")
    (env.working / "marker.py").write_text("raise AssertionError('must not launch')\n")
    result = env.registry.execute(
        "run_command",
        command="python marker.py",
        _source="agent_runtime",
        _job_id="owner",
        _workspace_lock_result=fence,
        _workspace_lock_required=True,
    )
    assert result.blocked_reason == "workspace_lock_fence_required"


def test_parent_cancel_event_still_stops_command_with_transient_fence(tmp_path):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    parent_cancel = threading.Event()
    (env.working / "marker.py").write_text(
        "from pathlib import Path\nimport time\nPath('started').write_text('yes')\n"
        "time.sleep(2)\nPath('late-effect').write_text('bad')\n"
    )
    outcome = {}

    def run():
        with cancellation_scope(parent_cancel):
            outcome["result"] = env.registry.execute("run_command", command="python marker.py", _source="mcp")

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    wait_for(env.working / "started")
    parent_cancel.set()
    worker.join(10)
    assert not worker.is_alive()
    assert outcome["result"].status != "ok"
    assert not (env.working / "late-effect").exists()
    assert env.locks.list_locks() == ()
