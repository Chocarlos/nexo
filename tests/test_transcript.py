from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from nexo.commands import CommandResult
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from nexo.project_context import ProjectContextManager
from nexo.session import SessionManager
from nexo.transcript import MAX_HISTORY_PAGE_BYTES, TranscriptStore


def _session(root: Path):
    workspace = root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    context = ProjectContextManager(
        workspace,
        ".nexo",
        data_dir_override=root / "private",
        discover_project_root=False,
        is_project=False,
        conversation_id="a",
    )
    return SessionManager.create_for_project(
        context, default_mode="programacion", max_messages=10, summary_max_chars=1000
    ).session


def test_ten_thousand_roundtrip_pages_keep_order_identity_and_bounded_frames(tmp_path: Path):
    store = TranscriptStore(tmp_path / "transcript.sqlite3", "a")
    store.append_many({"role": "user" if i % 2 == 0 else "assistant", "content": f"mensaje {i}"} for i in range(10_000))
    store = TranscriptStore(store.path, "a")
    seen = []
    before = None
    for _ in range(200):
        page = store.page(before=before)
        assert len(json.dumps(page).encode()) < MAX_HISTORY_PAGE_BYTES
        assert page["total"] == 10_000
        assert len(page["messages"]) == 50
        seen[0:0] = page["messages"]
        before = page["next_before"]
    assert before is None
    assert len({row["id"] for row in seen}) == 10_000
    assert [row["content"] for row in seen] == [f"mensaje {i}" for i in range(10_000)]
    store.append({"role": "assistant", "content": "ultimo"})
    assert store.page()["total"] == 10_000
    assert store.page()["messages"][-1]["content"] == "ultimo"


def test_live_capture_precedes_context_trim_and_never_expands_prompt(tmp_path: Path):
    session = _session(tmp_path)
    for i in range(150):
        session.memory.add("user", f"entrada {i}")
        session.memory.add("assistant", f"salida {i}")
    session.save()
    assert session.transcript.page()["total"] == 300
    assert len(session.memory.snapshot()[0]) <= 10
    prompt = session.memory.build_messages("system")
    assert len(prompt) <= 12
    restored = _session(tmp_path)
    assert restored.transcript.page()["total"] == 300
    assert len(restored.memory.snapshot()[0]) <= 10
    assert "entrada 0" not in [item["content"] for item in prompt]


def test_migration_is_once_and_never_replays_journal(tmp_path: Path):
    data = tmp_path / "private"
    data.mkdir()
    state = data / "state.json"
    messages = [{"role": "user", "content": f"legacy {i}"} for i in range(100)]
    messages += [
        {"role": ["user"], "content": "malformed"},
        {"role": "system", "content": "never"},
        {"role": "user", "content": {"bad": "shape"}},
    ]
    state.write_text(json.dumps({"mode": "programacion", "messages": messages}), encoding="utf-8")
    (data / "memory.jsonl").write_text(
        json.dumps({"user": "deleted journal", "assistant": "never restore"}) + "\n", encoding="utf-8"
    )
    session = _session(tmp_path)
    assert session.transcript.page()["total"] == 100
    assert len(session.memory.snapshot()[0]) <= 10
    session.save()
    assert _session(tmp_path).transcript.page()["total"] == 100
    session.clear()
    assert _session(tmp_path).transcript.page()["total"] == 0
    assert _session(tmp_path).memory.snapshot() == ([], "")


@pytest.mark.parametrize("persist_generation", [True, False])
def test_clear_crash_does_not_resurrect_old_state_or_summary(tmp_path: Path, persist_generation: bool):
    session = _session(tmp_path)
    for i in range(20):
        session.memory.add("user", f"old message {i}")
    session.save()
    if not persist_generation:
        payload = json.loads(session.state_store.state_file.read_text(encoding="utf-8"))
        payload.pop("transcript_generation")
        session.state_store.state_file.write_text(json.dumps(payload), encoding="utf-8")
    session.memory.clear()  # SQL reset committed, then simulate death before state save.
    session.memory.add("user", "new epoch")
    restored = _session(tmp_path)
    assert restored.memory.snapshot() == ([{"role": "user", "content": "new epoch"}], "")
    assert restored.transcript.page()["total"] == 1


def test_command_clear_erases_transcript_and_restart(tmp_path: Path):
    session = _session(tmp_path)
    session.record_exchange(user_input="hola", response="hola", effective_mode="programacion")
    session.apply_command_result(
        CommandResult(handled=True, user_message="Limpiado", clear_memory=True),
        "/clear",
        activity_logger=MagicMock(),
        inventory=MagicMock(),
        learning_engine=MagicMock(),
        learning_runtime=MagicMock(),
        refresh_learning_profile=MagicMock(),
    )
    assert _session(tmp_path).transcript.page()["total"] == 0


def test_redaction_structural_refs_and_truncation(tmp_path: Path):
    store = TranscriptStore(tmp_path / "transcript.sqlite3", "a")
    from nexo.conversation_attachments import AttachmentRef, AttachmentSource

    ref = AttachmentRef(
        attachment_id="att_" + "a" * 64,
        conversation_id="a",
        display_name="evidence.txt",
        mime_type="text/plain",
        size_bytes=1,
        sha256="a" * 64,
        source=AttachmentSource.DROP.value,
        extraction_status="extracted",
        created_at="2026-01-01T00:00:00+00:00",
    ).to_dict()
    other = {**ref, "conversation_id": "b"}
    malicious = {**ref, "raw_path": "C:/secret"}
    store.append_many(
        [
            {
                "role": "user",
                "content": "/keys set openai sk-1234567890abcdefghijklmnop",
                "attachment_refs": [ref, other, malicious],
            },
            {"role": "assistant", "content": "password=secret-value", "attachment_refs": [ref]},
            {"role": "user", "content": "界" * 20_000},
        ]
    )
    page = store.page()
    serialized = json.dumps(page)
    assert "sk-123456" not in serialized and "secret-value" not in serialized and "C:/secret" not in serialized
    assert page["messages"][0]["attachment_refs"] == [ref]
    assert "attachment_refs" not in page["messages"][1]
    assert page["messages"][-1]["content"].endswith("[contenido truncado]")
    assert len(json.dumps(page).encode()) < MAX_HISTORY_PAGE_BYTES


@pytest.mark.parametrize("limit", [0, -1, 51, True, "50"])
def test_invalid_page_limit_fails_closed(tmp_path: Path, limit):
    with pytest.raises(ValueError):
        TranscriptStore(tmp_path / "history.sqlite3", "a").page(limit=limit)


def test_cursor_generation_cross_conversation_and_clear(tmp_path: Path):
    first = TranscriptStore(tmp_path / "a.sqlite3", "a")
    second = TranscriptStore(tmp_path / "b.sqlite3", "b")
    first.append_many({"role": "user", "content": str(i)} for i in range(100))
    before = first.page()["next_before"]
    with pytest.raises(ValueError, match="obsoleto"):
        second.page(before=before)
    first.clear()
    with pytest.raises(ValueError, match="obsoleto"):
        first.page(before=before)
    with pytest.raises(ValueError):
        first.page(before="../../state.json")
    with pytest.raises(ValueError, match="otra conversacion"):
        TranscriptStore(first.path, "b")


def test_concurrent_instances_are_serialized_without_duplicate_or_lost_rows(tmp_path: Path):
    stores = [TranscriptStore(tmp_path / "history.sqlite3", "a") for _ in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda item: stores[item].append_many({"role": "user", "content": f"{item}/{i}"} for i in range(75)),
                range(4),
            )
        )
    assert stores[0].page()["total"] == 300


def test_read_after_removal_never_recreates_file_or_directory(tmp_path: Path):
    store = TranscriptStore(tmp_path / "private" / "history.sqlite3", "a")
    shutil.rmtree(store.path.parent)
    with pytest.raises(FileNotFoundError):
        store.page()
    assert not store.path.parent.exists()


def test_catalog_delete_purges_transcript_with_private_conversation(tmp_path: Path):
    scopes = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(scopes)
    target = catalog.create("delete-target")
    catalog.create("keep", activate=True)
    directory = scopes.conversation_dir(target.conversation_id)
    transcript = TranscriptStore(directory / "runtime" / "transcript.sqlite3", target.conversation_id)
    transcript.append({"role": "user", "content": "private history"})
    catalog.delete(target.conversation_id, confirmed=True, expected_updated_at=target.updated_at)
    assert not directory.exists()
    with pytest.raises(FileNotFoundError):
        transcript.page()
    assert not directory.exists()
