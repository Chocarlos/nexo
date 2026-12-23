"""Persistence and provider-wire tests for conversation attachment references."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from nexo.conversation_attachments import AttachmentRef, AttachmentSource, ConversationAttachmentStore
from nexo.exchange_recorder import ExchangeRecorder
from nexo.project_context import ProjectContextManager
from nexo.router import RouteDecision
from nexo.session import SessionManager
from nexo.validator import ValidationResult

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


def _project_context(tmp_path: Path, conversation_id: str = "conversation-a") -> ProjectContextManager:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return ProjectContextManager(
        workspace,
        ".chatbot_data",
        data_dir_override=tmp_path / "conversation-data",
        project_id_override=f"conversation-{conversation_id}",
        project_name_override="Sin proyecto",
        discover_project_root=False,
        is_project=False,
        conversation_id=conversation_id,
    )


def _session(tmp_path: Path, conversation_id: str = "conversation-a"):
    context = _project_context(tmp_path, conversation_id)
    artifacts = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    )
    return context, artifacts


def _stage_ref(tmp_path: Path, conversation_id: str = "conversation-a") -> tuple[AttachmentRef, Path]:
    source = tmp_path / "outside-picker" / "evidence.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f"payload privado\ntoken={FAKE_TOKEN}", encoding="utf-8")
    store = ConversationAttachmentStore(tmp_path / "private-conversation", conversation_id)
    ref = store.stage(source, source=AttachmentSource.DROP, mime_type="text/plain")
    return ref, source


def _route() -> RouteDecision:
    return RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response=None,
        reason="attachment_turn",
    )


def _ref_for(conversation_id: str, *, suffix: str = "a") -> AttachmentRef:
    digest = suffix * 64
    return AttachmentRef(
        attachment_id=f"att_{digest}",
        conversation_id=conversation_id,
        display_name=f"{suffix}.txt",
        mime_type="text/plain",
        size_bytes=3,
        sha256=digest,
        source=AttachmentSource.PICKER.value,
        extraction_status="extracted",
        created_at="2026-07-14T12:00:00+00:00",
    )


def test_exchange_recorder_roundtrips_refs_through_state_and_journal_without_content_leaks(
    tmp_path: Path,
) -> None:
    context, artifacts = _session(tmp_path)
    ref, source = _stage_ref(tmp_path)
    learning_runtime = MagicMock()
    recorder = ExchangeRecorder(
        session=artifacts.session,
        memory_store=artifacts.memory_store,
        learning_runtime=learning_runtime,
        project_id=context.profile.project_id,
        maybe_reflect=MagicMock(),
        last_task_state_getter=lambda: None,
    )

    recorder.record(
        user_input="",
        response="hallazgos",
        route=_route(),
        effective_mode="programacion",
        retrieval=None,
        model_alias="local_fast",
        prompt_tokens=12,
        workflow_nodes=["router", "call_model"],
        validation=ValidationResult(status="PASS"),
        attachment_refs=(ref,),
    )

    state_payload = json.loads(context.profile.state_file.read_text(encoding="utf-8"))
    journal_rows = artifacts.memory_store.read_all()
    assert state_payload["messages"][0] == {
        "role": "user",
        "content": "",
        "attachment_refs": [ref.to_dict()],
    }
    assert journal_rows[0]["user"] == ""
    assert journal_rows[0]["attachment_refs"] == [ref.to_dict()]

    persisted = context.profile.state_file.read_text(encoding="utf-8") + context.profile.memory_file.read_text(
        encoding="utf-8"
    )
    assert FAKE_TOKEN not in persisted
    assert "payload privado" not in persisted
    assert str(source) not in persisted
    assert str(tmp_path) not in persisted

    reloaded = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    ).session
    messages, _ = reloaded.memory.snapshot()
    assert messages[0]["attachment_refs"] == [ref.to_dict()]
    assert messages[0]["content"] == ""
    assert all(set(message) == {"role", "content"} for message in reloaded.memory.build_messages("sistema"))
    learning_runtime.record_workflow_trace.assert_called_once()


def test_journal_restores_refs_when_legacy_state_has_no_attachment_field(tmp_path: Path) -> None:
    context, artifacts = _session(tmp_path)
    first = _ref_for("conversation-a", suffix="a")
    second = _ref_for("conversation-a", suffix="b")
    context.profile.state_file.write_text(
        json.dumps(
            {
                "mode": "programacion",
                "messages": [
                    {"role": "user", "content": ""},
                    {"role": "assistant", "content": "primera"},
                    {"role": "user", "content": ""},
                    {"role": "assistant", "content": "segunda"},
                ],
            }
        ),
        encoding="utf-8",
    )
    artifacts.memory_store.append({"user": "", "assistant": "primera", "attachment_refs": [first.to_dict()]})
    artifacts.memory_store.append({"user": "", "assistant": "segunda", "attachment_refs": [second.to_dict()]})

    reloaded = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    ).session
    messages, _ = reloaded.memory.snapshot()

    assert messages[0]["attachment_refs"] == [first.to_dict()]
    assert messages[2]["attachment_refs"] == [second.to_dict()]
    assert messages[0]["content"] == messages[2]["content"] == ""


def test_journal_restores_missing_refs_when_state_overlay_is_partially_populated(tmp_path: Path) -> None:
    context, artifacts = _session(tmp_path)
    first = _ref_for("conversation-a", suffix="a")
    second = _ref_for("conversation-a", suffix="b")
    context.profile.state_file.write_text(
        json.dumps(
            {
                "mode": "programacion",
                "messages": [
                    {"role": "user", "content": "", "attachment_refs": [first.to_dict()]},
                    {"role": "assistant", "content": "primera"},
                    {"role": "user", "content": ""},
                    {"role": "assistant", "content": "segunda"},
                ],
            }
        ),
        encoding="utf-8",
    )
    artifacts.memory_store.append({"user": "", "assistant": "primera", "attachment_refs": [first.to_dict()]})
    artifacts.memory_store.append({"user": "", "assistant": "segunda", "attachment_refs": [second.to_dict()]})

    reloaded = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    ).session
    messages, _ = reloaded.memory.snapshot()

    assert messages[0]["attachment_refs"] == [first.to_dict()]
    assert messages[2]["attachment_refs"] == [second.to_dict()]


def test_legacy_history_without_refs_remains_compatible_and_wire_shape_is_exact(tmp_path: Path) -> None:
    context, _ = _session(tmp_path)
    context.profile.state_file.write_text(
        json.dumps(
            {
                "mode": "programacion",
                "summary": "resumen",
                "messages": [
                    {"role": "user", "content": "hola"},
                    {"role": "assistant", "content": "respuesta"},
                ],
            }
        ),
        encoding="utf-8",
    )

    reloaded = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    ).session
    messages, summary = reloaded.memory.snapshot()

    assert summary == "resumen"
    assert messages == [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": "respuesta"},
    ]
    provider_messages = reloaded.memory.build_messages("sistema")
    assert all(set(message) == {"role", "content"} for message in provider_messages)


def test_invalid_cross_owner_and_duplicate_refs_are_ignored_during_state_restore(tmp_path: Path) -> None:
    context, _ = _session(tmp_path)
    owned = _ref_for("conversation-a", suffix="a")
    foreign = _ref_for("conversation-b", suffix="b")
    invalid = {**owned.to_dict(), "attachment_id": "../escape"}
    context.profile.state_file.write_text(
        json.dumps(
            {
                "mode": "programacion",
                "messages": [
                    {
                        "role": "user",
                        "content": "analiza",
                        "attachment_refs": [invalid, foreign.to_dict(), owned.to_dict(), owned.to_dict()],
                    },
                    {
                        "role": "assistant",
                        "content": "listo",
                        "attachment_refs": [owned.to_dict()],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    reloaded = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    ).session
    messages, _ = reloaded.memory.snapshot()

    assert messages[0]["attachment_refs"] == [owned.to_dict()]
    assert "attachment_refs" not in messages[1]


def test_invalid_or_foreign_journal_refs_do_not_rehydrate_legacy_history(tmp_path: Path) -> None:
    context, artifacts = _session(tmp_path)
    foreign = _ref_for("conversation-b", suffix="b")
    invalid = {**foreign.to_dict(), "sha256": "not-a-hash"}
    context.profile.state_file.write_text(
        json.dumps(
            {
                "mode": "programacion",
                "messages": [
                    {"role": "user", "content": "analiza"},
                    {"role": "assistant", "content": "listo"},
                ],
            }
        ),
        encoding="utf-8",
    )
    artifacts.memory_store.append(
        {
            "user": "analiza",
            "assistant": "listo",
            "attachment_refs": [invalid, foreign.to_dict()],
        }
    )

    reloaded = SessionManager.create_for_project(
        context,
        default_mode="programacion",
        max_messages=20,
        summary_max_chars=1_000,
    ).session
    messages, _ = reloaded.memory.snapshot()

    assert messages[0] == {"role": "user", "content": "analiza"}
    assert messages[1] == {"role": "assistant", "content": "listo"}
