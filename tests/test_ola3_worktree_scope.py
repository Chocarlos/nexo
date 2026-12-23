"""Regresion A03: un comando real de mision escribe solo en su worktree."""

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner


def test_automatic_command_in_cloned_executor_uses_mission_root(tmp_path):
    base = tmp_path / "base"
    worktree = tmp_path / "mission"
    base.mkdir()
    worktree.mkdir()
    context = ProjectContextManager(base, ".nexo_data")
    scope = ConversationScope(
        "a",
        base / "scratch",
        primary_working_directory=base,
        additional_working_directories=(base,),
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    resolver = FilesystemScopeResolver(context, scope)
    executor = ActionExecutor(
        project_context=context,
        shell_runner=SafeShellRunner(base, timeout_seconds=10),
        permission_scope_resolver=resolver,
        run_command_service=RunCommandService(resolver),
    )
    cloned = executor.clone_for_workspace(worktree)
    for root in (base, worktree):
        (root / "marker_script.py").write_text("from pathlib import Path\nPath('marker.txt').write_text('mission')\n")
    command = "python marker_script.py"
    result = cloned.execute(AgentAction(action_type="run_safe_command", args={"command": command}), job_id="job1")
    assert result.action.status == "completed", result
    assert (worktree / "marker.txt").read_text() == "mission"
    assert not (base / "marker.txt").exists()
    assert cloned.permission_scope_resolver.conversation_scope.additional_working_directories == ()
    assert cloned.permission_scope_resolver.conversation_scope.scratch_directory.is_relative_to(worktree)
    assert resolver.conversation_scope is scope and resolver.default_working_directory == base
