"""Composer approvals against the real registry and filesystem handlers."""

from __future__ import annotations

import pytest

from nexo.bridge.session import BridgeSession
from nexo.bridge.tool_approval import scope_change_path
from nexo.conversation_scope import PermissionMode
from nexo.core import ChatbotEngine


@pytest.fixture
def approval_session(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    project = tmp_path / "project"
    project.mkdir()
    target = project / "note.txt"
    target.write_text("original\n", encoding="utf-8")
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="approval-qa",
        data_root=tmp_path / "data",
        primary_working_directory=project,
        open_as_project=True,
        resume_jobs=False,
    )
    events = []
    session = BridgeSession(engine, events.append, conversation_id="approval-qa")

    def run(request):
        session.handle({"conversation_id": "approval-qa", **request})
        session.wait(5)
        errors = [event for event in events if event["type"] == "error"]
        assert not errors, errors
        return [event for event in events if event["type"] == "tool.result"][-1]

    return engine, target, run


@pytest.mark.parametrize(
    "mode,overwrite", [(PermissionMode.ASK, False), (PermissionMode.ASK, True), (PermissionMode.ACCEPT_EDITS, True)]
)
def test_real_write_handler_accepts_bound_approval_without_transport_token(approval_session, mode, overwrite):
    engine, target, run = approval_session
    if not overwrite:
        target = target.with_name("created.txt")
    engine.conversation_scope_store.update("approval-qa", lambda scope: scope.with_permission_mode(mode))
    request = {
        "type": "tool.run",
        "id": "first",
        "name": "write_file",
        "args": {"path": str(target), "content": "reviewed\n"},
    }
    first = run(request)
    grant = first["result"]
    assert grant["requires_approval"]
    assert grant["confirm_strict"] is overwrite
    assert target.read_text(encoding="utf-8") == "original\n" if overwrite else not target.exists()
    approved = run(
        {
            **request,
            "id": "approved",
            "approval_id": grant["approval_id"],
            "turn_id": first["turn_id"],
            "confirmation_token": grant["confirmation_token"],
        }
    )
    assert approved["result"]["status"] == "ok"
    assert target.read_text(encoding="utf-8") == "reviewed\n"
    replay = run(
        {
            **request,
            "id": "replay",
            "args": {**request["args"], "content": "unreviewed\n"},
            "approval_id": grant["approval_id"],
            "turn_id": first["turn_id"],
            "confirmation_token": grant["confirmation_token"],
        }
    )
    assert replay["result"]["requires_approval"]
    assert target.read_text(encoding="utf-8") == "reviewed\n"


@pytest.mark.parametrize("mismatch", ["token", "turn", "args"])
def test_real_strict_write_rejects_mismatched_grant(approval_session, mismatch):
    engine, target, run = approval_session
    engine.conversation_scope_store.update(
        "approval-qa", lambda scope: scope.with_permission_mode(PermissionMode.ACCEPT_EDITS)
    )
    request = {
        "type": "tool.run",
        "id": "first",
        "name": "write_file",
        "args": {"path": str(target), "content": "reviewed\n"},
    }
    first = run(request)
    grant = first["result"]
    approved = {
        **request,
        "id": "mismatch",
        "approval_id": grant["approval_id"],
        "turn_id": first["turn_id"],
        "confirmation_token": grant["confirmation_token"],
    }
    if mismatch == "token":
        approved["confirmation_token"] = "not-the-reviewed-token"
    elif mismatch == "turn":
        approved["turn_id"] = "other-operation"
    else:
        approved["args"] = {**request["args"], "content": "unreviewed\n", "approved": True}
    blocked = run(approved)
    assert blocked["result"]["requires_approval"]
    assert target.read_text(encoding="utf-8") == "original\n"


@pytest.mark.parametrize(
    "request_type,name",
    [
        ("working_directory.add", "add_working_directory"),
        ("project.open", "open_as_project"),
        ("tool.run", "add_working_directory"),
        ("tool.run", "open_as_project"),
    ],
)
def test_scope_change_needs_a_bound_decision_in_automatic(approval_session, request_type, name):
    engine, target, run = approval_session
    target_dir = target.parent.parent / "reviewed-directory"
    target_dir.mkdir()
    engine.conversation_scope_store.update(
        "approval-qa", lambda scope: scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    )
    request = {"type": request_type, "id": "prepare"}
    if request_type == "tool.run":
        request.update(name=name, args={"path": str(target_dir)})
    else:
        request["path"] = str(target_dir)

    first = run(request)
    assert first["result"]["requires_approval"] is True
    assert target_dir not in engine.conversation_scope.active_working_directories

    decision = {
        **request,
        "id": "decide",
        "approval_id": first["result"]["approval_id"],
        "turn_id": first["turn_id"],
    }
    assert run(decision)["result"]["status"] == "ok"
    assert target_dir in engine.conversation_scope.active_working_directories
    replay = run({**decision, "id": "replay"})["result"]
    assert replay["requires_approval"] is True
    assert replay["approval_id"] != decision["approval_id"]


def test_scope_folder_rejects_relative_technical_sensitive_and_link_paths(tmp_path, monkeypatch):
    base = tmp_path / "local"
    base.mkdir()
    target = base / "workspace"
    target.mkdir()
    sensitive = base / ".ssh"
    sensitive.mkdir()
    data = base / "data"
    data.mkdir()
    assert scope_change_path(str(target), data) == target.resolve()
    for path in (str(data), str(sensitive), "workspace", str(target / ".." / "workspace")):
        with pytest.raises(ValueError):
            scope_change_path(path, data)
    monkeypatch.setattr("nexo.bridge.tool_approval.is_link_or_reparse_point", lambda candidate: candidate == base)
    with pytest.raises(ValueError, match="enlace"):
        scope_change_path(str(target), data)
