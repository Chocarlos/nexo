from __future__ import annotations

import threading

import pytest

from nexo.conversation_scope import PermissionMode
from nexo.workspace_locks import WorkspaceLockManager
from tests.test_file_mutation_workspace_fences import OPERATIONS, Env


@pytest.mark.parametrize("tool", sorted(OPERATIONS))
def test_foreign_job_cannot_acquire_target_between_final_check_and_effect(tmp_path, monkeypatch, tool):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    service = env.registry.file_mutation_service
    original_check = service._final_check
    checked, attempting, acquired = threading.Event(), threading.Event(), threading.Event()
    foreign = WorkspaceLockManager.for_data_dir(env.context.profile.data_dir)
    outcome = {}
    interleaved = []

    def other_writer():
        try:
            assert checked.wait(5)
            attempting.set()
            outcome["lock"] = foreign.acquire(job_id="foreign-job", targets=("t.txt",), mode="write")
            acquired.set()
        except BaseException as error:
            outcome["error"] = error

    def controlled_final_check(*args, **kwargs):
        result = original_check(*args, **kwargs)
        assert result is None
        checked.set()
        assert attempting.wait(5)
        # The competing manager uses the actual OS file lock. While a mutation
        # owns that lock, acquisition must wait until its effect commits.
        interleaved.append(acquired.wait(0.2))
        return result

    monkeypatch.setattr(service, "_final_check", controlled_final_check)
    worker = threading.Thread(target=other_writer, daemon=True)
    worker.start()
    try:
        result = env.adapter.call_tool(tool, args=OPERATIONS[tool](env))
        assert result.status == "ok", result
    finally:
        checked.set()
        worker.join(12)
    assert not worker.is_alive()
    assert "error" not in outcome, outcome
    assert outcome["lock"].ok
    assert interleaved == [False]


def test_nested_mutation_guard_uses_one_os_lock_and_releases_on_error(tmp_path):
    locks = WorkspaceLockManager.for_data_dir(tmp_path)
    with pytest.raises(ValueError, match="stop"):
        with locks.mutation_guard():
            with locks.mutation_guard():
                assert locks.acquire(job_id="a", targets=("file",), mode="write").ok
                raise ValueError("stop")
    # A fresh manager can read/release/acquire after exception unwinding.
    other = WorkspaceLockManager.for_data_dir(tmp_path)
    other.release_job("a")
    assert other.acquire(job_id="b", targets=("file",), mode="write").ok
