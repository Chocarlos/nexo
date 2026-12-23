from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.mcp_adapter import McpAdapter
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry
from nexo.workspace_locks import WorkspaceLockManager

DIFF = "--- a/t.txt\n+++ b/t.txt\n@@ -1 +1 @@\n-base\n+nuevo\n"


class Env:
    def __init__(self, tmp_path: Path, mode: PermissionMode) -> None:
        self.working = tmp_path / "working"
        self.working.mkdir()
        store = ConversationScopeStore(tmp_path / "data")
        scope = store.create("conv-a02").with_primary_working_directory(self.working)
        scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
        store.save(scope)
        self.context = ProjectContextManager.from_conversation_scope(
            scope, store.conversation_dir(scope.conversation_id) / "runtime", ".chatbot_data"
        )
        resolver = FilesystemScopeResolver(self.context, scope)
        self.registry = AgentToolRegistry(
            project_context=self.context,
            inventory=MagicMock(),
            patcher=MagicMock(),
            shell_runner=SafeShellRunner(self.working, timeout_seconds=5),
            filesystem_scope_resolver=resolver,
            conversation_scope_store=store,
        )
        self.adapter = McpAdapter(tool_registry=self.registry, enabled=True)
        self.executor = ActionExecutor(
            project_context=self.context,
            permission_scope_resolver=resolver,
            tool_registry=self.registry,
        )
        # Mismo workspace_locks.json que usa el runtime del proyecto.
        self.locks = WorkspaceLockManager.for_data_dir(self.context.profile.data_dir)
        self.executor.workspace_locks = self.locks
        self.target = self.context.profile.root_path / "t.txt"
        self.target.write_text("base\n", encoding="utf-8")

    def lock(self, job_id: str, target: str = "t.txt"):
        result = self.locks.acquire(job_id=job_id, targets=(target,), mode="write")
        assert result.ok
        return result


OPERATIONS = {
    "write_file": lambda env: {"path": str(env.target), "content": "ajeno\n"},
    "apply_file_diff": lambda env: {"path": str(env.target), "diff": DIFF},
    "move_path": lambda env: {"source": str(env.target), "destination": str(env.target.with_name("m.txt"))},
    "rename_path": lambda env: {"path": str(env.target), "new_name": "r.txt"},
    "delete_path": lambda env: {"path": str(env.target)},
}


@pytest.mark.parametrize("tool", sorted(OPERATIONS))
def test_a02_mcp_rejects_foreign_owner_for_every_mutation(tmp_path: Path, tool: str) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    env.lock("job-a")

    result = env.adapter.call_tool(tool, args=OPERATIONS[tool](env))

    assert result.status != "ok", result
    assert env.target.read_text(encoding="utf-8") == "base\n"
    assert sorted(p.name for p in env.context.profile.root_path.iterdir() if p.is_file()) == ["t.txt"]


@pytest.mark.parametrize("tool", sorted(OPERATIONS))
def test_a02_user_grant_does_not_replace_ownership(tmp_path: Path, tool: str) -> None:
    env = Env(tmp_path, PermissionMode.ASK)
    env.lock("job-a")
    args = OPERATIONS[tool](env)

    # Aprobacion previa del usuario (previsualizar y luego aprobar) no sustituye al owner.
    first = env.registry.execute(tool, _source="agent_runtime", **args)
    second = env.registry.execute(tool, _source="agent_runtime", approved=True, **args)

    assert not first.ok and not second.ok, (first, second)
    assert env.target.read_text(encoding="utf-8") == "base\n"


def test_a02_foreign_job_action_executor_cannot_write_locked_target(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    env.lock("job-a")
    action = AgentAction(
        action_type="write_file",
        args={"path": str(env.target), "content": "job-b\n"},
        risk_class="FILE_WRITE",
    )

    result = env.executor.execute(action, job_id="job-b")

    assert result.action.status != "completed", result
    assert env.target.read_text(encoding="utf-8") == "base\n"


def test_a02_runtime_action_transmits_valid_fence_and_rejects_stale_fence(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    fence = env.lock("job-a")

    def action(content: str) -> AgentAction:
        return AgentAction(
            action_type="write_file",
            args={"path": str(env.target), "content": content},
            risk_class="FILE_WRITE",
        )

    ok = env.executor.execute(action("a1\n"), job_id="job-a", workspace_lock_result=fence, workspace_lock_required=True)
    assert ok.action.status == "completed", ok
    assert env.target.read_text(encoding="utf-8") == "a1\n"

    # El fence se pierde (lease vencida/liberada) y otro job toma el target.
    env.locks.release_job("job-a", lock_result=fence)
    env.lock("job-b")
    stale = env.executor.execute(
        action("a2\n"), job_id="job-a", workspace_lock_result=fence, workspace_lock_required=True
    )
    assert stale.action.status != "completed", stale
    assert env.target.read_text(encoding="utf-8") == "a1\n"


def test_a02_forged_job_context_from_mcp_is_ignored(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    env.lock("job-a")

    result = env.adapter.call_tool(
        "write_file",
        args={"path": str(env.target), "content": "forjado\n", "_job_id": "job-a"},
    )

    assert result.status != "ok", result
    assert env.target.read_text(encoding="utf-8") == "base\n"


def test_a02_bridge_shared_lock_authority_reaches_file_mutation(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from nexo.bridge.multiplexer import _bind_workspace_manager

    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    shared = WorkspaceLockManager.for_data_dir(tmp_path / "bridge-locks")
    _bind_workspace_manager(SimpleNamespace(tool_registry=env.registry), shared)
    assert env.registry.file_mutation_service.workspace_locks is shared

    # El runtime del bridge bloquea en el manager compartido; MCP debe verlo.
    assert shared.acquire(job_id="job-a", targets=("t.txt",), mode="write").ok
    result = env.adapter.call_tool("write_file", args={"path": str(env.target), "content": "x\n"})

    assert result.status != "ok", result
    assert env.target.read_text(encoding="utf-8") == "base\n"


def test_a02_injected_mutation_service_without_locks_inherits_registry_fences(tmp_path: Path) -> None:
    from nexo.file_mutation import FileMutationService

    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    resolver = env.registry.filesystem_scope_resolver
    # Un servicio inyectado sin gestor de locks no puede saltarse los fences del registro.
    registry = AgentToolRegistry(
        project_context=env.context,
        inventory=MagicMock(),
        patcher=MagicMock(),
        shell_runner=SafeShellRunner(env.working, timeout_seconds=5),
        filesystem_scope_resolver=resolver,
        file_mutation_service=FileMutationService(resolver),
    )
    assert registry.file_mutation_service.workspace_locks is registry.workspace_locks
    env.lock("job-ajeno")
    result = McpAdapter(tool_registry=registry, enabled=True).call_tool(
        "write_file", args=OPERATIONS["write_file"](env)
    )
    assert result.status != "ok", result
    assert env.target.read_text(encoding="utf-8") == "base\n"
