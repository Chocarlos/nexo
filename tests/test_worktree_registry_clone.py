from __future__ import annotations

from pathlib import Path

import pytest

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry


def make_executor(tmp_path: Path, *, sparse: bool = False):
    base, mission = tmp_path / "base", tmp_path / "mission"
    base.mkdir()
    mission.mkdir()
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("worktree-tools").with_primary_working_directory(base)
    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    store.save(scope)
    context = ProjectContextManager.from_conversation_scope(scope, tmp_path / "runtime", ".nexo_data")
    resolver = FilesystemScopeResolver(context, scope)
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=8000)
    patcher = RepoPatcher(context)
    runner = SafeShellRunner(base, timeout_seconds=10)
    ledger = ToolEvidenceLedger(tmp_path / "evidence.jsonl")
    registry = AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=patcher,
        shell_runner=runner,
        filesystem_scope_resolver=resolver,
        conversation_scope_store=store,
        tool_evidence_ledger=ledger,
        risk_profile="developer",
    )
    executor = ActionExecutor(
        project_context=context,
        tool_registry=registry,
        **(
            {}
            if sparse
            else {
                "inventory": inventory,
                "patcher": patcher,
                "shell_runner": runner,
                "permission_scope_resolver": resolver,
                "tool_evidence_ledger": ledger,
                "workspace_locks": registry.workspace_locks,
            }
        ),
    )
    return executor, store, scope, base, mission


@pytest.mark.parametrize("sparse", [False, True])
def test_clone_reconstructs_catalog_and_executes_tools_only_in_mission(tmp_path, sparse):
    executor, store, scope, base, mission = make_executor(tmp_path, sparse=sparse)
    clone = executor.clone_for_workspace(mission)
    assert clone.tool_registry is not None
    assert clone.tool_registry is not executor.tool_registry
    assert {spec.name for spec in clone.tool_registry.specs} == {spec.name for spec in executor.tool_registry.specs}
    assert clone.tool_registry.tool_evidence_ledger is executor.tool_registry.tool_evidence_ledger
    assert clone.tool_registry._risk_profile == "developer"
    assert clone.tool_registry.filesystem_scope_resolver.default_working_directory == mission
    written = clone.execute(
        AgentAction(action_type="write_file", args={"path": "mission_only.txt", "content": "own"}), job_id="job"
    )
    assert written.action.status == "completed", written
    assert (mission / "mission_only.txt").read_text() == "own"
    assert not (base / "mission_only.txt").exists()
    (base / "base_only.txt").write_text("base")
    searched = clone.execute(AgentAction(action_type="search_files", args={"query": "mission_only.txt"}), job_id="job")
    assert searched.action.status == "completed", searched
    assert "mission_only.txt" in str(searched.action.result)
    assert str(base / "base_only.txt") not in str(searched.action.result)
    assert store.load(scope.conversation_id).primary_working_directory == base
    (mission / "marker_script.py").write_text(
        "from pathlib import Path\nPath('command_marker.txt').write_text('own')\n"
    )
    command = clone.execute(
        AgentAction(action_type="run_command", args={"command": "python marker_script.py"}), job_id="job"
    )
    assert command.action.status == "completed", command
    assert (mission / "command_marker.txt").read_text() == "own"
    assert not (base / "command_marker.txt").exists()


def test_clone_refuses_file_paths_and_search_roots_in_base_even_in_automatic(tmp_path):
    executor, _, _, base, mission = make_executor(tmp_path)
    clone = executor.clone_for_workspace(mission)
    for action in (
        AgentAction(action_type="write_file", args={"path": str(base / "escape.txt"), "content": "no"}),
        AgentAction(action_type="search_files", args={"query": "anything", "roots": [str(base)]}),
    ):
        result = clone.execute(action, job_id="job")
        assert result.action.status != "completed", result
    assert not (base / "escape.txt").exists()


def test_clone_registry_rechecks_parent_permission_revocation(tmp_path):
    executor, store, scope, base, mission = make_executor(tmp_path)
    clone = executor.clone_for_workspace(mission)
    store.save(scope.with_permission_mode(PermissionMode.ASK))
    result = clone.execute(
        AgentAction(action_type="write_file", args={"path": "blocked.txt", "content": "no"}), job_id="job"
    )
    assert result.action.status == "awaiting_approval", result
    assert not (mission / "blocked.txt").exists()
    assert not (base / "blocked.txt").exists()


def test_clone_preserves_private_inventory_exclusions_and_scan_depth(tmp_path):
    executor, _, _, _, mission = make_executor(tmp_path)
    executor.project_context.ignored_dirs.add("private")
    executor.project_context.max_scan_depth = 2
    (mission / "private").mkdir()
    (mission / "private" / "secret.py").write_text("SYNTHETIC_SECRET = 'fixture'\n")
    (mission / "public.py").write_text("VALUE = 1\n")
    clone = executor.clone_for_workspace(mission)
    assert "private" in clone.project_context.ignored_dirs
    assert clone.project_context.max_scan_depth == 2
    snapshot = clone.inventory.refresh(force=True)
    paths = {entry.path for entry in snapshot.files}
    assert "public.py" in paths
    assert "private/secret.py" not in paths
    clone.project_context.ignored_dirs.add("clone-only")
    assert "clone-only" not in executor.project_context.ignored_dirs
