from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nexo.activity import ActivityLogger
from nexo.agent_actions import AgentAction
from nexo.commands.mcp_commands import handle_mcp_command
from nexo.conversation_scope import PermissionMode
from nexo.mcp_adapter import McpAdapter
from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.patch_record import PatchRecordStore
from nexo.patch_snapshot_store import PatchSnapshotStore
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.permission_policy import AUTOMATIC_CRITICAL_MUTATION
from tests.terminal_bridge_harness import EngineProbe
from tests.test_builtin_commands import _make_context
from tests.test_file_mutation_workspace_fences import Env
from tests.test_headless_turn import EDIT_OBJECTIVE
from tests.test_native_tool_ask_approval import _edit_script, _Rig, _wait
from tests.test_native_tool_ask_approval import _offline as _offline

CRITICAL_PATHS = (".git/hooks/fixture.txt", ".git/config", ".git/info/fixture.txt", ".github/workflows/fixture.yml")
OTHER_PATHS = (".env", "ordinary.txt")


def _audit_entries(env: Env) -> list[dict]:
    path = env.context.profile.log_file
    if not path.is_file():
        return []
    return [
        json.loads(line.split("] INFO: ", 1)[1])
        for line in path.read_text(encoding="utf-8").splitlines()
        if AUTOMATIC_CRITICAL_MUTATION in line
    ]


@pytest.mark.parametrize("mode", list(PermissionMode))
@pytest.mark.parametrize("relative", CRITICAL_PATHS + OTHER_PATHS)
@pytest.mark.parametrize("tool", ["write_file", "apply_file_diff", "registry_patch", "executor_patch"])
def test_mutation_decision_by_mode_and_path(tmp_path: Path, mode: PermissionMode, relative: str, tool: str) -> None:
    env = Env(tmp_path, mode)
    env.registry.patcher = env.executor.patcher = RepoPatcher(env.context)
    target = (env.context.profile.root_path if tool.endswith("_patch") else env.working) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    critical = relative in CRITICAL_PATHS
    expected_strict = critical and mode is not PermissionMode.AUTOMATIC
    if tool == "apply_file_diff":
        target.write_text("base\n", encoding="utf-8")
        result = env.registry.execute(
            tool,
            path=relative,
            diff="@@ -1 +1 @@\n-base\n+fixture\n",
            _source="agent_runtime",
        )
        strict = result.artifacts["strict"]
        allowed = result.ok
    elif tool == "write_file":
        result = env.registry.execute(tool, path=relative, content="fixture\n", _source="agent_runtime")
        strict = result.artifacts["strict"]
        allowed = result.ok
    else:
        patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": relative, "content": "fixture\n", "operation": "create"}),)
        )
        expected_strict |= relative == ".env"
        if tool == "registry_patch":
            result = env.registry.execute("apply_patch", pending_patch=patch, _source="agent_runtime")
            strict = result.artifacts.get("confirmation_policy") == "confirm_strict"
            allowed = result.ok
        else:
            action = AgentAction(
                action_type="apply_patch", args={"changes": [item.to_dict() for item in patch.changes]}
            )
            execution = env.executor.execute(action)
            assert execution.action.result is not None
            strict = execution.action.result.get("confirmation_policy") == "confirm_strict"
            allowed = execution.action.status == "completed"
            if not allowed:
                assert execution.action.status == "awaiting_approval"
    assert strict == expected_strict
    assert allowed == (mode is not PermissionMode.ASK and not expected_strict)
    if allowed:
        assert target.read_text(encoding="utf-8") == "fixture\n"
    elif tool == "apply_file_diff":
        assert target.read_text(encoding="utf-8") == "base\n"
    else:
        assert not target.exists()
    entries = _audit_entries(env)
    if critical and mode is PermissionMode.AUTOMATIC:
        assert entries == [
            {
                "action": "apply_patch" if tool.endswith("_patch") else tool,
                "paths": [relative],
                "mode": "automatic",
                "reason": AUTOMATIC_CRITICAL_MUTATION,
            }
        ]
    else:
        assert not entries


@pytest.mark.parametrize("mode", list(PermissionMode))
@pytest.mark.parametrize("relative", CRITICAL_PATHS + OTHER_PATHS)
@pytest.mark.parametrize("tool", ["move_path", "rename_path", "delete_path"])
def test_move_rename_and_delete_matrix(tmp_path: Path, mode: PermissionMode, relative: str, tool: str) -> None:
    env = Env(tmp_path, mode)
    target = env.working / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("fixture\n", encoding="utf-8")
    arguments = {
        "move_path": {"source": str(target), "destination": str(env.working / "destination.txt")},
        "rename_path": {"path": str(target), "new_name": "destination.txt"},
        "delete_path": {"path": str(target)},
    }
    result = env.registry.execute(tool, _source="agent_runtime", **arguments[tool])
    critical = relative in CRITICAL_PATHS
    strict = mode is not PermissionMode.AUTOMATIC and (critical or tool == "delete_path")
    allowed = mode is not PermissionMode.ASK and not strict
    assert result.artifacts["strict"] == strict
    assert result.ok == allowed
    assert result.requires_approval == (not allowed)
    assert target.exists() == (not allowed)
    if not allowed:
        assert target.read_text(encoding="utf-8") == "fixture\n"
    elif tool == "move_path":
        assert (env.working / "destination.txt").read_text(encoding="utf-8") == "fixture\n"
    elif tool == "rename_path":
        assert (target.parent / "destination.txt").read_text(encoding="utf-8") == "fixture\n"
    entries = _audit_entries(env)
    assert bool(entries) == (critical and mode is PermissionMode.AUTOMATIC)
    if entries:
        expected = Path(relative).parts
        assert any(Path(item).parts[-len(expected) :] == expected for item in entries[0]["paths"])


def test_mcp_host_confirmation_uses_typed_token_and_survives_broker_restart(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    approvals_dir = env.context.profile.data_dir / "mcp_approvals"
    broker = McpApprovalBroker(approvals_dir=approvals_dir)
    adapter = McpAdapter(tool_registry=env.registry, enabled=True, broker=broker)
    context = _make_context(project_context=env.context, tool_registry=env.registry)
    relative = CRITICAL_PATHS[0]
    arguments = {"path": relative, "content": "fixture\n"}
    request = adapter.call_tool("write_file", args=arguments)
    assert request.status == "approval_required" and request.confirmation_policy == "confirm_strict"
    assert request.approval_id
    listing = handle_mcp_command("/mcp approvals", context)
    assert listing.user_message and "Token estricto: mcp write_file" in listing.user_message
    for token in ("", "incorrecto"):
        denied = handle_mcp_command(f"/mcp approve {request.approval_id} {token}", context)
        assert denied.user_message and "No se pudo aprobar" in denied.user_message
        assert not (env.working / relative).exists()
    accepted = handle_mcp_command(f"/mcp approve {request.approval_id} mcp write_file", context)
    assert accepted.user_message and "aprobada" in accepted.user_message
    restarted = McpAdapter(
        tool_registry=env.registry, enabled=True, broker=McpApprovalBroker(approvals_dir=approvals_dir)
    )
    result = restarted.call_tool("write_file", args=arguments, approval_id=request.approval_id)
    assert result.status == "ok"
    assert (env.working / relative).read_text(encoding="utf-8") == "fixture\n"
    retry = adapter.call_tool("write_file", args=arguments, approval_id=request.approval_id)
    assert retry.status == "approval_required"


@pytest.mark.parametrize("tool", ["rollback_patch", "restore_patch"])
@pytest.mark.parametrize("mode", list(PermissionMode))
def test_patch_restoration_has_the_required_approval_or_audit(tmp_path: Path, tool: str, mode: PermissionMode) -> None:
    env = Env(tmp_path, mode)
    profile = env.context.profile
    patcher = RepoPatcher(
        env.context,
        record_store=PatchRecordStore.for_data_dir(profile.data_dir),
        snapshot_store=PatchSnapshotStore.for_data_dir(profile.data_dir),
    )
    env.registry.patcher = patcher
    relative = CRITICAL_PATHS[3]
    target = profile.root_path / relative
    target.parent.mkdir(parents=True)
    target.write_text("fixture: previous\n", encoding="utf-8")
    patch = PendingPatch(
        (ProposedFileChange.from_dict({"path": relative, "content": "fixture: edited\n", "operation": "replace"}),)
    )
    env.registry._last_snapshot = patcher.snapshot(patch)
    pre_hashes = patcher.pre_hashes_for(patch)
    applied = patcher.apply(patch)
    record = patcher.record_apply(patch, applied, pre_hashes=pre_hashes)
    assert record is not None
    args = {"patch_id": record.patch_id} if tool == "restore_patch" else {}
    result = env.registry.execute(tool, _source="agent_runtime", **args)
    if mode is PermissionMode.AUTOMATIC:
        assert result.ok
        assert target.read_text(encoding="utf-8") == "fixture: previous\n"
        assert _audit_entries(env)[0]["action"] == tool
    else:
        assert result.requires_approval and result.artifacts["confirmation_policy"] == "confirm_strict"
        assert target.read_text(encoding="utf-8") == "fixture: edited\n"
        assert not _audit_entries(env)


@pytest.mark.parametrize("private_path", [".env", ".git/hooks/.env", ".git/objects/fixture.txt"])
def test_automatic_preserves_strict_approval_for_mixed_patch(tmp_path: Path, private_path: str) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    env.registry.patcher = RepoPatcher(env.context)
    changes = tuple(
        ProposedFileChange.from_dict({"path": relative, "content": "fixture\n", "operation": "create"})
        for relative in (CRITICAL_PATHS[0], private_path)
    )
    result = env.registry.execute("apply_patch", pending_patch=PendingPatch(changes), _source="agent_runtime")
    assert result.requires_approval
    assert result.artifacts["confirmation_policy"] == "confirm_strict"
    assert all(not (env.context.profile.root_path / change.path).exists() for change in changes)
    assert not _audit_entries(env)


def test_patch_rechecks_persisted_mode_and_audits_application(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.ASK)
    env.executor.patcher = RepoPatcher(env.context)
    path = CRITICAL_PATHS[1]
    action = AgentAction(
        action_type="apply_patch",
        args={"changes": [{"path": path, "content": "fixture\n", "operation": "create"}]},
    )
    waiting = env.executor.execute(action)
    assert waiting.action.status == "awaiting_approval"
    resolver = env.registry.filesystem_scope_resolver
    scope = resolver.conversation_scope
    assert scope is not None
    store = env.registry.conversation_scope_store
    assert store is not None
    store.save(scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True))
    completed = env.executor.execute(action)
    assert completed.action.status == "completed"
    assert _audit_entries(env)[0]["paths"] == [path]


def test_automatic_critical_write_fails_closed_if_activity_cannot_be_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    relative = CRITICAL_PATHS[3]

    def unwritable_log(*args: object) -> None:
        raise OSError("simulated log failure")

    monkeypatch.setattr(ActivityLogger, "info", unwritable_log)
    result = env.registry.execute("write_file", path=relative, content="fixture", _source="agent_runtime")
    assert result.status == "failed"
    assert not (env.working / relative).exists()


@pytest.mark.usefixtures("_offline")
def test_native_strict_approval_survives_restart_and_requires_the_typed_token(tmp_path: Path) -> None:
    relative = CRITICAL_PATHS[3]
    diff = "@@ -1 +1 @@\n-fixture: before\n+fixture: after\n"
    first = _Rig(tmp_path, scripts=_edit_script(relative, diff))
    try:
        target = first.root / relative
        target.parent.mkdir(parents=True)
        target.write_text("fixture: before\n", encoding="utf-8")
        approval = first.ask_edit()
        assert approval["confirm_strict"]
        assert first.job(approval).status == "awaiting_approval"
    finally:
        first.close()

    restored = _Rig(tmp_path, conductor=True)
    try:
        _wait(lambda: restored.of_type("approval"))
        pending = restored.of_type("approval")[-1]
        assert pending["confirm_strict"]
        token = pending["confirmation_token"]
        assert token
        restored.decide_expecting_error("approve", pending)
        assert target.read_text(encoding="utf-8") == "fixture: before\n"
        assert restored.job(approval).status == "awaiting_approval"
        restored.turn(
            {
                "type": "approve",
                "turn_id": pending["turn_id"],
                "job_id": pending["job_id"],
                "token": token,
            }
        )
        assert target.read_text(encoding="utf-8") == "fixture: after\n", (
            restored.of_type("error"),
            restored.of_type("turn.end"),
            restored.job(approval).status,
            restored.job(approval).final_result,
        )
        assert restored.job(approval).status == "completed"
    finally:
        restored.close()


@pytest.mark.usefixtures("_offline")
def test_native_automatic_applies_and_records_critical_edit(tmp_path: Path) -> None:
    relative = CRITICAL_PATHS[3]
    rig = _Rig(tmp_path, scripts=_edit_script(relative, "@@ -1 +1 @@\n-fixture: before\n+fixture: after\n"))
    try:
        target = rig.root / relative
        target.parent.mkdir(parents=True)
        target.write_text("fixture: before\n", encoding="utf-8")
        rig.store.save(rig.scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True))
        rig.turn({"type": "chat", "text": "Aplica la edicion de prueba al archivo indicado."})
        assert rig.of_type("turn.end")[-1]["status"] == "ok"
        assert not rig.of_type("approval")
        assert target.read_text(encoding="utf-8") == "fixture: after\n"
        log = rig.engine.activity_logger.log_file.read_text(encoding="utf-8")
        assert AUTOMATIC_CRITICAL_MUTATION in log and relative in log
    finally:
        rig.close()


@pytest.mark.parametrize("switch_to_automatic", [False, True])
def test_scripted_provider_rechecks_permissions_during_real_turn(tmp_path: Path, switch_to_automatic: bool) -> None:
    relative = CRITICAL_PATHS[0]
    scripts = _edit_script(relative, "@@ -1 +1 @@\n-fixture: before\n+fixture: after\n")
    with EngineProbe(tmp_path, scripts=scripts, gate_first=True) as probe:
        engine = probe.make_engine("scope-p1")
        target = probe.project / relative
        target.parent.mkdir(parents=True)
        target.write_text("fixture: before\n", encoding="utf-8")
        store = engine.conversation_scope_store
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(engine.process, EDIT_OBJECTIVE)
            try:
                assert probe.entered.wait(10)
                scope = store.load("scope-p1")
                assert scope.permission_mode is PermissionMode.ASK
                if switch_to_automatic:
                    store.save(scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True))
            finally:
                probe.release.set()
            future.result(timeout=20)
        text = target.read_text(encoding="utf-8")
        if switch_to_automatic:
            assert text == "fixture: after\n"
            assert AUTOMATIC_CRITICAL_MUTATION in engine.activity_logger.log_file.read_text(encoding="utf-8")
        else:
            assert text == "fixture: before\n"
            pending = engine.agent_runtime.pending_approvals()
            assert any(job.artifacts["pending_action"]["confirmation_policy"] == "confirm_strict" for job in pending)


@pytest.mark.parametrize("mode", list(PermissionMode))
@pytest.mark.usefixtures("_offline")
def test_classic_approval_uses_effective_critical_patch_policy(tmp_path: Path, mode: PermissionMode) -> None:
    relative = CRITICAL_PATHS[3]
    rig = _Rig(tmp_path)
    try:
        rig.store.save(rig.scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC))
        pending = PendingPatch(
            (ProposedFileChange.from_dict({"path": relative, "content": "fixture: approved\n", "operation": "create"}),)
        )
        decision = rig.engine.patcher.assess(pending)
        assert decision.confirmation_policy == "confirm_strict"
        rig.engine.pending_patch = pending.with_confirmation(
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )
        target = rig.root / relative
        response = rig.engine.process("/approve")
        if mode is not PermissionMode.AUTOMATIC:
            assert "confirmacion estricta" in response and not target.exists()
            response = rig.engine.process(relative)
        assert "Patch aplicado correctamente" in response
        assert target.read_text(encoding="utf-8") == "fixture: approved\n"
        assert (AUTOMATIC_CRITICAL_MUTATION in rig.engine.activity_logger.log_file.read_text(encoding="utf-8")) == (
            mode is PermissionMode.AUTOMATIC
        )
    finally:
        rig.close()
