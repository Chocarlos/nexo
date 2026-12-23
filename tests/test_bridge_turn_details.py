"""Contrato y flujo real de observacion/restauracion, sin proveedor externo."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from nexo.bridge.session import BridgeSession
from nexo.bridge.tool_approval import approval_risk_payload
from nexo.bridge.turn_details import TurnObserver
from nexo.conversation_scope import ConversationScope
from nexo.event_bus import AgentEvent, EventBus
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.patch_record import PatchRecordStore
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry


class Engine:
    pending_patch = None
    pending_plan = None
    pending_action = None
    agent_runtime = None

    def __init__(self, tmp_path):
        self.project_context = ProjectContextManager(tmp_path, ".nexo_data")
        self.event_bus = EventBus()
        self.patcher = RepoPatcher(
            self.project_context, record_store=PatchRecordStore.for_data_dir(self.project_context.profile.data_dir)
        )
        inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        inventory.refresh()
        self.tool_registry = AgentToolRegistry(
            project_context=self.project_context,
            inventory=inventory,
            patcher=self.patcher,
            shell_runner=SafeShellRunner(tmp_path, timeout_seconds=10),
        )
        self.ledger = ToolEvidenceLedger.for_data_dir(self.project_context.profile.data_dir, event_bus=self.event_bus)
        self.last_pipeline_run = None
        self.response_cycle = SimpleNamespace(current_job_id="")
        self.mode = None
        self.calls = 0

    def process(self, text, progress_callback=None, stream_callback=None, *, mission_mode=None):
        self.mode = mission_mode
        self.calls += 1
        if text == "patch":
            patch = PendingPatch(
                changes=(
                    ProposedFileChange(path="app.py", content="value = 2\n", language="python", operation="replace"),
                )
            )
            pre = self.patcher.pre_hashes_for(patch)
            result = self.patcher.apply(patch)
            self.patcher.record_apply(patch, result, pre_hashes=pre)
        self.ledger.record_tool_result(tool_name="read_file", status="ok", ok=True, artifacts={"path": "app.py"})
        return "hecho"


def test_risk_from_pending_patch_and_durable_command_is_honest(tmp_path):
    engine = Engine(tmp_path)
    patch = PendingPatch(changes=(ProposedFileChange("app.py", "value = 1\n", "python", "replace"),))
    actual = engine.patcher.assess(patch)
    payload = approval_risk_payload(patch.to_dict(), engine)
    assert payload["risk_class"] == actual.risk_class.value
    assert payload["risk_level"] in {"low", "medium", "high"}
    assert (
        approval_risk_payload({"risk_class": "FILE_DELETE", "confirmation_policy": "confirm_strict"}, engine)[
            "risk_level"
        ]
        == "high"
    )
    assert approval_risk_payload({"risk_class": "made_up", "confirmation_policy": "confirm"}, engine) == {}
    assert approval_risk_payload({}, engine) == {}


def drive(session, **request):
    session.handle({"conversation_id": session.conversation_id, **request})
    session.wait(10)
    assert session._worker is None


def test_live_tools_are_correlated_and_other_worker_is_excluded(tmp_path):
    engine = Engine(tmp_path)
    emitted = []
    observer = TurnObserver(engine, "a", "t1", emitted.append)
    event = AgentEvent("tool_evidence_recorded", "test", {"tool_name": "foreign", "status": "ok"})
    worker = threading.Thread(target=engine.event_bus.emit, args=(event,))
    worker.start()
    worker.join(2)
    assert not worker.is_alive()
    engine.ledger.record_tool_result(tool_name="read_file", status="ok", ok=True, artifacts={"path": "app.py"})
    details = observer.finish()
    assert [item["name"] for item in emitted] == ["read_file"]
    assert emitted[0]["turn_id"] == "t1" and emitted[0]["conversation_id"] == "a"
    assert details["context_paths"] == ["app.py"]
    engine.event_bus.emit(event)
    assert len(emitted) == 1


def test_real_tool_evidence_publishes_sanitized_args_and_measured_duration(tmp_path):
    (tmp_path / "app.py").write_text("value = 1", encoding="utf-8")
    engine = Engine(tmp_path)
    engine.tool_registry.tool_evidence_ledger = engine.ledger
    emitted = []
    observer = TurnObserver(engine, "a", "t1", emitted.append)
    result = engine.tool_registry.execute("read_file", path="app.py")
    assert result.status == "ok"
    observer.finish()
    payload = emitted[0]["result"]
    assert payload["args"]["path"] == "app.py"
    assert type(payload["duration_ms"]) is int and payload["duration_ms"] >= 0
    assert engine.ledger.recent()[0].duration_ms == payload["duration_ms"]


def test_all_observed_layers_and_context_budget_come_from_current_job(tmp_path):
    engine = Engine(tmp_path)
    observer = TurnObserver(engine, "a", "t1", lambda event: None)
    engine.last_pipeline_run = SimpleNamespace(plan=SimpleNamespace(steps=["leer"]), executed_read_targets=["app.py"])
    engine.response_cycle.current_job_id = "new-job"
    engine.agent_runtime = SimpleNamespace(
        get_job=lambda job_id: SimpleNamespace(
            artifacts={
                "mission_mode": "BUILD",
                "model_name": "local-model",
                "validation_status": "PASS",
                "persistent_job_bridge": {"prepass_action_adapter": "nexo.action_bridge"},
                "project_instruction_path": "AGENTS.md",
                "context_used_tokens": 100,
                "context_limit_tokens": 1000,
            }
        )
    )
    details = observer.finish()
    assert {layer["id"] for layer in details["layers"]} == {
        "turn",
        "context",
        "model",
        "prepass",
        "memory",
        "validation",
    }
    assert details["context_used_tokens"] == 100 and details["context_limit_tokens"] == 1000
    # Los textos fijos viajan como codigo estable: el renderer los traduce (es/en).
    codes = {layer["id"]: layer.get("code") for layer in details["layers"]}
    assert codes["turn"] == "plan" and codes["context"] == "used" and codes["memory"] == "instructions"
    assert "code" not in next(layer for layer in details["layers"] if layer["id"] == "model")


@pytest.mark.parametrize("mode", ["EXPLORE", "PLAN", "BUILD", "REVIEW", "DEBUG", "AUTONOMOUS"])
def test_chat_forwards_typed_mode_to_engine(tmp_path, mode):
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="hello", mission_mode=mode)
    assert engine.mode == mode
    assert len([event for event in emitted if event["type"] == "turn.details"]) == 1


@pytest.mark.parametrize("mode", ["admin", "", None, True, ["BUILD"]])
def test_invalid_mode_never_starts_engine(tmp_path, mode):
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="hello", mission_mode=mode)
    assert engine.calls == 0
    assert any(event["type"] == "error" for event in emitted)


def test_applied_patch_reaches_details_and_restore_requires_runtime_approval(tmp_path):
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="patch")
    details = next(event["details"] for event in emitted if event["type"] == "turn.details")
    patch_id = details["patch_id"]
    assert patch_id and details["rollback_available"]
    assert details["changed_paths"] == ["app.py"]
    assert "-value = 1" in details["diff"] and "+value = 2" in details["diff"]
    assert {layer["id"] for layer in details["layers"]} >= {"context", "changes", "evidence", "security"}
    by_id = {layer["id"]: layer for layer in details["layers"]}
    assert by_id["changes"]["code"] == "applied"
    assert by_id["evidence"]["code"] == "tool_results" and by_id["evidence"]["count"] >= 1
    assert not (engine.project_context.profile.data_dir / "patch_records" / "snapshots").exists()
    drive(
        session,
        type="tool.run",
        id="restore-request",
        name="restore_patch",
        args={"patch_id": patch_id, "approved": True},
    )
    gate = next(event for event in reversed(emitted) if event["type"] == "tool.result")
    assert gate["result"]["requires_approval"]
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    session.handle(
        {
            "type": "tool.run",
            "conversation_id": "a",
            "id": "restore-approved",
            "name": "restore_patch",
            "args": {"patch_id": patch_id},
            "approval_id": gate["result"]["approval_id"],
            "turn_id": gate["turn_id"],
        }
    )
    session.wait(10)
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    result = next(event for event in reversed(emitted) if event["type"] == "tool.result")
    assert result["result"]["status"] == "ok"


def test_foreign_snapshot_is_rejected_before_execution(tmp_path):
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="b")
    drive(session, type="tool.run", name="restore_patch", args={"patch_id": "patch_foreign"})
    assert any("ajeno" in event.get("message", "") for event in emitted)
    assert not any(event["type"] == "tool.result" for event in emitted)


def test_second_turn_does_not_reuse_patch_or_pipeline(tmp_path):
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append)
    drive(session, type="chat", text="patch")
    drive(session, type="chat", text="hello")
    details = [event["details"] for event in emitted if event["type"] == "turn.details"][-1]
    assert details["patch_id"] is None and details["diff"] is None and not details["rollback_available"]


def test_multiple_patches_restore_first_preimage_of_every_file(tmp_path):
    (tmp_path / "app.py").write_text("original\n", encoding="utf-8")
    engine = Engine(tmp_path)
    observer = TurnObserver(engine, "a", "t", lambda event: None)
    for path, content in (("app.py", "intermediate\n"), ("new.py", "created\n"), ("app.py", "final\n")):
        patch = PendingPatch(
            changes=(ProposedFileChange(path=path, content=content, language="python", operation="replace"),)
        )
        pre = engine.patcher.pre_hashes_for(patch)
        engine.patcher.record_apply(patch, engine.patcher.apply(patch), pre_hashes=pre)
    details = observer.finish()
    assert details["changed_paths"] == ["app.py", "new.py"]
    assert details["rollback_available"]
    assert "-original" in details["diff"] and "+final" in details["diff"]
    assert "intermediate" not in details["diff"]
    restored, reason = engine.patcher.restore_patch_by_id(details["patch_id"])
    assert restored and not reason
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "original\n"
    assert not (tmp_path / "new.py").exists()


@pytest.mark.parametrize("disposition", ["approve", "cancel", "world_moved", "wrong_token"])
def test_real_strict_restore_gate_and_terminal_invariants(tmp_path, disposition):
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="patch")
    pid = next(event["details"]["patch_id"] for event in emitted if event["type"] == "turn.details")
    engine.tool_registry.filesystem_scope_resolver = FilesystemScopeResolver(
        engine.project_context, ConversationScope("a", tmp_path / "scratch", primary_working_directory=tmp_path)
    )
    drive(session, type="tool.run", id="r", name="restore_patch", args={"patch_id": pid})
    gate = next(event for event in reversed(emitted) if event["type"] == "tool.result")
    token = gate["result"]["confirmation_token"]
    assert gate["result"]["confirm_strict"] is True
    assert token == f"restore {pid}"
    if disposition == "cancel":
        drive(session, type="cancel", turn_id=gate["turn_id"])
    if disposition == "world_moved":
        (tmp_path / "app.py").write_text("user edit\n", encoding="utf-8")
    approved = {
        "type": "tool.run",
        "id": "r2",
        "name": "restore_patch",
        "args": {"patch_id": pid},
        "approval_id": gate["result"]["approval_id"],
        "turn_id": gate["turn_id"],
        "confirmation_token": token if disposition != "wrong_token" else "wrong",
    }
    drive(session, **approved)
    expected = (
        "value = 1\n" if disposition == "approve" else "user edit\n" if disposition == "world_moved" else "value = 2\n"
    )
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == expected
    if disposition == "approve":
        assert next(event for event in reversed(emitted) if event["type"] == "tool.result")["result"]["status"] == "ok"
        # Un replay del gate consumido nunca restaura una nueva edicion del usuario.
        (tmp_path / "app.py").write_text("later\n", encoding="utf-8")
        drive(session, **approved)
        assert (tmp_path / "app.py").read_text(encoding="utf-8") == "later\n"
    elif disposition == "world_moved":
        result = next(event for event in reversed(emitted) if event["type"] == "tool.result")["result"]
        assert result["status"] == "blocked" and "world_moved" in result["output"]


def test_finished_observer_rejects_copied_callback_and_redacts_live_evidence(tmp_path):
    engine = Engine(tmp_path)
    emitted = []
    observer = TurnObserver(engine, "a", "t", emitted.append)
    event = AgentEvent(
        "tool_evidence_recorded",
        "test",
        {"tool_name": "read_file", "status": "ok", "path": "app.py"},
        ephemeral_payload={"evidence": {"output_excerpt": "Authorization: Basic YTpi"}},
    )
    observer.on_evidence(event)
    assert "YTpi" not in str(emitted)
    observer.finish()
    observer.on_evidence(event)
    assert len(emitted) == 1


def test_desktop_restore_in_automatic_requires_server_grant(tmp_path):
    from nexo.conversation_scope import PermissionMode

    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    engine = Engine(tmp_path)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="patch")
    pid = next(event["details"]["patch_id"] for event in emitted if event["type"] == "turn.details")
    scope = ConversationScope("a", tmp_path / "scratch", primary_working_directory=tmp_path)
    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    engine.tool_registry.filesystem_scope_resolver = FilesystemScopeResolver(engine.project_context, scope)
    drive(session, type="tool.run", id="prepare", name="restore_patch", args={"patch_id": pid, "approved": True})
    gate = next(event for event in reversed(emitted) if event["type"] == "tool.result")
    assert gate["result"]["requires_approval"]
    assert (tmp_path / "app.py").read_text() == "value = 2\n"
    drive(
        session,
        type="tool.run",
        id="commit",
        name="restore_patch",
        args={"patch_id": pid},
        approval_id=gate["result"]["approval_id"],
        turn_id=gate["turn_id"],
        confirmation_token=gate["result"]["confirmation_token"],
    )
    assert (tmp_path / "app.py").read_text() == "value = 1\n"
    assert not session._tool_approvals
    session.close()
