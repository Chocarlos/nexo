"""Regression checks for durable patch attribution and guarded restoration."""

from __future__ import annotations

import hashlib
from pathlib import Path

from nexo.patch_record import PatchRecordStore, hash_paths
from nexo.patch_snapshot_store import PatchSnapshotStore
from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager


def _patcher(root: Path) -> RepoPatcher:
    context = ProjectContextManager(root, ".nexo_data")
    patcher = RepoPatcher(context)
    patcher.record_store = PatchRecordStore.for_data_dir(context.profile.data_dir)
    patcher.snapshot_store = PatchSnapshotStore.for_data_dir(context.profile.data_dir)
    return patcher


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def test_record_keeps_intended_postimage_when_content_changes_before_recording(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    original = b"VALUE = 1\r\n"
    target.write_bytes(original)
    patcher = _patcher(tmp_path)
    patcher.bind_mission("mission-1")
    patch = PendingPatch((ProposedFileChange("app.py", "VALUE = 2\n", operation=PatchOperation.REPLACE),))
    applied = patcher.apply(patch)
    written = target.read_bytes()
    later = b"# otro escritor desconocido\nVALUE = 8\n"
    target.write_bytes(later)

    record = patcher.record_apply(patch, applied, applied_by="classic", turn_id="turn-1")
    assert record is not None
    assert record.mission_id == "mission-1"
    assert record.turn_id == "turn-1"
    assert record.applied_by == "classic"
    assert record.tool_name == "apply_patch"
    assert record.rollback_scope == ("app.py",)
    assert record.pre_patch_hash == {"app.py": _sha(original)}
    assert record.post_patch_hash == {"app.py": _sha(written)}
    assert record.drifted_paths(hash_paths(tmp_path, ("app.py",))) == ("app.py",)
    reopened = _patcher(tmp_path)
    assert reopened.restore_patch_by_id(record.patch_id) == (None, "hash_mismatch_world_moved")
    assert target.read_bytes() == later


def test_reopened_snapshot_restores_exact_line_endings(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    original = b"FIRST = 1\r\nLAST = 2\n"
    target.write_bytes(original)
    patcher = _patcher(tmp_path)
    patch = PendingPatch((ProposedFileChange("app.py", "VALUE = 2\n", operation=PatchOperation.REPLACE),))
    applied = patcher.apply(patch)
    record = patcher.record_apply(patch, applied, applied_by="tool_registry", turn_id="turn-2")
    assert record is not None
    reopened = _patcher(tmp_path)
    restored, reason = reopened.restore_patch_by_id(record.patch_id)
    assert restored is not None, reason
    assert target.read_bytes() == original
