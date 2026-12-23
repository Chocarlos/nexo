from __future__ import annotations

import pytest

from nexo.bridge.session import BridgeSession
from nexo.patcher import PendingPatch, ProposedFileChange
from tests.test_bridge_turn_details import Engine, drive


def prepare(tmp_path):
    before = "first\n" + "unchanged\n" * 12 + "last\n"
    after = "FIRST\n" + "unchanged\n" * 12 + "LAST\n"
    (tmp_path / "app.py").write_text(before, encoding="utf-8")
    (tmp_path / "other.py").write_text("old\n", encoding="utf-8")
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")

    def process(*args, **kwargs):
        patch = PendingPatch(
            changes=(
                ProposedFileChange("app.py", after, "python", "replace"),
                ProposedFileChange("other.py", "new\n", "python", "replace"),
            )
        )
        pre = engine.patcher.pre_hashes_for(patch)
        result = engine.patcher.apply(patch)
        engine.patcher.record_apply(patch, result, pre_hashes=pre)
        return "done"

    engine.process = process
    drive(session, type="chat", text="patch")
    pid = next(event["details"]["patch_id"] for event in emitted if event["type"] == "turn.details")
    return engine, session, emitted, pid, before, after


def test_partial_hunk_preserves_other_effects_then_full_restore(tmp_path):
    engine, session, emitted, pid, before, after = prepare(tmp_path)
    args = {"patch_id": pid, "path": "app.py", "hunk_index": 0}
    drive(session, type="tool.run", id="select", name="restore_patch", args=args)
    gate = next(event for event in reversed(emitted) if event["type"] == "tool.result")
    assert gate["result"]["requires_approval"]
    drive(
        session,
        type="tool.run",
        id="confirm",
        name="restore_patch",
        args=args,
        approval_id=gate["result"]["approval_id"],
        turn_id=gate["turn_id"],
    )
    assert (tmp_path / "app.py").read_text() == after.replace("FIRST", "first")
    assert (tmp_path / "other.py").read_text() == "new\n"
    refreshed = [event for event in emitted if event["type"] == "turn.details"][-1]
    assert refreshed["turn_id"] != gate["turn_id"] and refreshed["details"]["rollback_available"]
    assert "-first" not in refreshed["details"]["diff"]
    result, reason = engine.patcher.restore_patch_by_id(pid)
    assert result is not None and not reason
    assert (tmp_path / "app.py").read_text() == before
    assert (tmp_path / "other.py").read_text() == "old\n"


@pytest.mark.parametrize("path,index", [("../outside.py", None), ("missing.py", 0), ("app.py", 100), ("app.py", True)])
def test_invalid_partial_target_never_writes(tmp_path, path, index):
    engine, _, _, pid, _, after = prepare(tmp_path)
    result = engine.tool_registry.execute("restore_patch", patch_id=pid, path=path, hunk_index=index, approved=True)
    assert result.status in {"failed", "blocked"}
    assert (tmp_path / "app.py").read_text() == after


def test_file_restore_preserves_other_files_and_world_moved_blocks(tmp_path):
    engine, _, _, pid, before, after = prepare(tmp_path)
    result, reason = engine.patcher.restore_patch_by_id(pid, path="other.py")
    assert result is not None and not reason
    assert (tmp_path / "other.py").read_text() == "old\n"
    assert (tmp_path / "app.py").read_text() == after
    (tmp_path / "app.py").write_text("human edit", encoding="utf-8")
    result, reason = engine.patcher.restore_patch_by_id(pid, path="app.py")
    assert result is None and reason == "hash_mismatch_world_moved"
    assert (tmp_path / "app.py").read_text() == "human edit"


def test_hunk_fingerprint_mismatch_is_rejected_without_writing(tmp_path):
    engine, _, _, pid, _, after = prepare(tmp_path)
    result = engine.tool_registry.execute(
        "restore_patch", patch_id=pid, path="app.py", hunk_index=0, hunk_fingerprint="0" * 16, approved=True
    )
    assert result.status in {"failed", "blocked"}
    assert result.blocked_reason == "hunk_fingerprint_mismatch"
    assert (tmp_path / "app.py").read_text() == after


def test_hunk_fingerprint_match_restores_block(tmp_path):
    from nexo.patch_hunks import hunk_fingerprint

    engine, _, _, pid, before, after = prepare(tmp_path)
    fingerprint = hunk_fingerprint(before, after, 0)
    result = engine.tool_registry.execute(
        "restore_patch", patch_id=pid, path="app.py", hunk_index=0, hunk_fingerprint=fingerprint, approved=True
    )
    assert result.status == "ok"
    assert (tmp_path / "app.py").read_text() == after.replace("FIRST", "first")
