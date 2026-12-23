import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from nexo.attachment_artifacts import AttachmentArtifactConflictError
from nexo.attachment_derived import DerivedAttachmentArtifacts
from nexo.attachment_turn_context import AttachmentTurnContextBuilder
from nexo.conversation_attachments import ConversationAttachmentStore
from nexo.file_extraction import FileExtractionResult
from tests.test_wiring_attachment_artifacts import _stage, _store


def test_stale_automatic_derivation_cannot_overwrite_a_manual_correction(tmp_path):
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "note.txt", b"original", "text/plain")
    AttachmentTurnContextBuilder(store).build(
        conversation_id=ref.conversation_id, attachment_ids=[ref.attachment_id], user_input="x"
    )
    original = store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id)
    store.save_artifact_record(original.corrected("manual", expected_revision=original.revision))
    stale = FileExtractionResult(
        path=None, text="original", extractor="text", mime_type="text/plain", extraction_status="extracted"
    )
    DerivedAttachmentArtifacts(store).register(ref, stale)
    assert store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id).preview == "manual"


def prepared(tmp_path):
    store = _store(tmp_path)
    ref = _stage(store, tmp_path, "note.txt", b"original", "text/plain")
    AttachmentTurnContextBuilder(store).build(
        conversation_id=ref.conversation_id, attachment_ids=[ref.attachment_id], user_input="x"
    )
    original = store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id)
    return store, ref, original


def test_stale_automatic_write_loses_to_a_correction_after_its_read(tmp_path, monkeypatch):
    store, ref, original = prepared(tmp_path)
    save = store.save_artifact_record

    def intervening(record, *, expected_revision=None):
        save(original.corrected("manual", expected_revision=original.revision), expected_revision=original.revision)
        save(record, expected_revision=expected_revision)

    monkeypatch.setattr(store, "save_artifact_record", intervening)
    stale = FileExtractionResult(
        path=None, text="stale", extractor="text", mime_type="text/plain", extraction_status="extracted"
    )
    assert "no persistido" in DerivedAttachmentArtifacts(store).register(ref, stale)
    assert store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id).preview == "manual"


def test_compare_revision_rejects_replay_and_new_turn_consumes_saved_correction(tmp_path):
    store, ref, original = prepared(tmp_path)
    corrected = original.corrected("manual", expected_revision=original.revision)
    store.save_artifact_record(corrected, expected_revision=original.revision)
    with pytest.raises(AttachmentArtifactConflictError):
        store.save_artifact_record(
            original.corrected("stale", expected_revision=original.revision), expected_revision=original.revision
        )
    restored = ConversationAttachmentStore(tmp_path / ref.conversation_id, ref.conversation_id)
    context = AttachmentTurnContextBuilder(restored).build(
        conversation_id=ref.conversation_id, attachment_ids=[ref.attachment_id], user_input="x"
    )
    assert context.context_bundle.items[0].sanitized_preview == "manual"
    assert (
        restored.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id).revision
        == original.revision + 1
    )


@pytest.mark.parametrize("expected", [True, -1, "1"])
def test_compare_revision_does_not_accept_bool_or_invalid_revision(tmp_path, expected):
    store, _, original = prepared(tmp_path)
    with pytest.raises(ValueError):
        store.save_artifact_record(
            original.corrected("manual", expected_revision=original.revision), expected_revision=expected
        )


def test_revision_cannot_jump_under_compare_revision(tmp_path):
    store, _, original = prepared(tmp_path)
    with pytest.raises(AttachmentArtifactConflictError):
        store.save_artifact_record(
            replace(original, revision=original.revision + 2), expected_revision=original.revision
        )


def test_compare_revision_serializes_two_real_processes(tmp_path):
    store, ref, original = prepared(tmp_path)
    script = """
import json, sys, time
from pathlib import Path
from nexo.attachment_artifacts import AttachmentArtifactRecord, AttachmentArtifactConflictError
from nexo.conversation_attachments import ConversationAttachmentStore
root, owner, raw, ready, start = sys.argv[1:]
store = ConversationAttachmentStore(Path(root), owner)
record = AttachmentArtifactRecord.from_dict(json.loads(raw))
Path(ready).touch()
deadline = time.monotonic() + 15
while not Path(start).exists():
    if time.monotonic() > deadline: raise TimeoutError('start')
    time.sleep(.01)
try:
    store.save_artifact_record(record, expected_revision=record.revision - 1)
    print('saved')
except AttachmentArtifactConflictError:
    print('conflict')
"""
    start = tmp_path / "start"
    children = []
    try:
        for index in range(2):
            record = original.corrected(f"manual-{index}", expected_revision=original.revision)
            children.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        script,
                        str(tmp_path / ref.conversation_id),
                        ref.conversation_id,
                        json.dumps(record.to_dict()),
                        str(tmp_path / f"ready-{index}"),
                        str(start),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
                )
            )
        deadline = time.monotonic() + 15
        while not all((tmp_path / f"ready-{i}").exists() for i in range(2)):
            assert time.monotonic() < deadline, "children did not become ready"
            time.sleep(0.01)
        start.touch()
        outcomes = []
        for child in children:
            stdout, stderr = child.communicate(timeout=20)
            assert child.returncode == 0, stderr
            outcomes.append(stdout.strip())
        assert sorted(outcomes) == ["conflict", "saved"]
        saved = store.load_artifact_record(ref.attachment_id, conversation_id=ref.conversation_id)
        assert saved.revision == original.revision + 1 and saved.preview in {"manual-0", "manual-1"}
    finally:
        start.touch()
        for child in children:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)


def test_private_mutation_guard_does_not_recreate_a_missing_parent(tmp_path):
    from nexo.workspace_locks import WorkspaceLockManager, WorkspaceLockStateError

    parent = tmp_path / "missing"
    guard = WorkspaceLockManager(parent / "refs.json", create_parent=False)
    with pytest.raises(WorkspaceLockStateError), guard.mutation_guard():
        pytest.fail("mutation must not start")
    assert not parent.exists()
