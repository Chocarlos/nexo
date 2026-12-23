"""Three-way delegation checks against a private staging snapshot."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.agent_profiles import default_agent_profile_registry
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.execution_capabilities import capability_scope
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.llm_providers.base import ModelProvider, ToolCall
from nexo.patch_record import hash_paths
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.subagent_staging import (
    StagedSubAgentProposal,
    integrate_staged_proposal,
    reconcile_staged_proposals,
    run_implementer_in_staging,
)
from nexo.subagents import SubAgentTask
from nexo.tool_registry_views import ScopedToolRegistryView
from nexo.tools import AgentToolRegistry
from nexo.turn_tools_seam import maybe_run_turn_tool_loop

_PATH = "feature.py"
_DIRTY = b"# local edit\r\nFIRST = 1\r\n\r\nLAST = 2\r\n"


def _stage(
    root: Path,
    task_id: str,
    transform: Callable[[bytes], bytes],
    *,
    during: Callable[[Path], None] | None = None,
    path: str = _PATH,
) -> StagedSubAgentProposal:
    profile = default_agent_profile_registry().get("debugger")
    task = SubAgentTask.from_profile(
        profile, parent_job_id="parent", task_id=task_id, objective="Editar constante", workspace_scope=(path,)
    )

    def execute(_task, _context, _allowed, view: ScopedToolRegistryView) -> dict:
        workspace = view.project_context.profile.root_path
        assert not (workspace / ".git").exists()
        target = workspace / path
        target.write_bytes(transform(target.read_bytes()))
        if during is not None:
            during(workspace)
        return {"summary": "Cambio en staging"}

    result = run_implementer_in_staging(task, project_root=root, parent_registry=SimpleNamespace(), execute_fn=execute)
    assert result.status == "completed", result.to_dict()
    assert result.staged_proposal is not None
    return StagedSubAgentProposal.from_dict(result.staged_proposal)


def test_reconcile_disjoint_edits_on_dirty_non_git_tree_and_apply_once(tmp_path: Path) -> None:
    target = tmp_path / _PATH
    target.write_bytes(_DIRTY)
    left = _stage(tmp_path, "left", lambda data: data.replace(b"FIRST = 1", b"FIRST = 3"))
    right = _stage(tmp_path, "right", lambda data: data.replace(b"LAST = 2", b"LAST = 4"))
    assert left.base_file_hashes == {_PATH: hashlib.sha256(_DIRTY).hexdigest()}
    result = reconcile_staged_proposals((left, right), project_root=tmp_path)
    assert not result.has_conflicts
    (proposal,) = result.accepted_proposals
    assert proposal.dependencies == ("left", "right")
    assert proposal.tests_executed == ()
    assert target.read_bytes() == _DIRTY

    patcher = RepoPatcher(ProjectContextManager(tmp_path, ".nexo_data"))
    args = {
        "project_root": tmp_path,
        "patcher": patcher,
        "permission_mode": PermissionMode.ASK,
        "parent_reviewed": True,
    }
    assert integrate_staged_proposal(proposal, **args).status == "awaiting_approval"
    assert (
        integrate_staged_proposal(proposal, **args, approved=True, approved_digest=left.proposal_digest).status
        == "blocked"
    )
    assert (
        integrate_staged_proposal(proposal, **args, approved=True, approved_digest=proposal.proposal_digest).status
        == "applied"
    )
    assert target.read_bytes() == _DIRTY.replace(b"FIRST = 1", b"FIRST = 3").replace(b"LAST = 2", b"LAST = 4")
    assert (
        integrate_staged_proposal(proposal, **args, approved=True, approved_digest=proposal.proposal_digest).reason
        == "stale_base_file_hash"
    )


def test_conflict_returns_to_parent_and_preserves_repo_metadata_and_pending_patch(tmp_path: Path) -> None:
    target = tmp_path / _PATH
    target.write_bytes(_DIRTY)
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "hooks").mkdir()
    fixed = {
        git / "config": b"[core]\n\trepositoryformatversion = 0\n",
        git / "refs" / "heads" / "local": b"f\n",
        git / "hooks" / "pre-commit": b"hook",
        tmp_path / "pending.json": b'{"status":"awaiting_approval"}',
    }
    for path, content in fixed.items():
        path.write_bytes(content)
    a = _stage(tmp_path, "a", lambda data: data.replace(b"LAST = 2", b"LAST = 3"))
    b = _stage(tmp_path, "b", lambda data: data.replace(b"LAST = 2", b"LAST = 4"))
    result = reconcile_staged_proposals((a, b), project_root=tmp_path)
    assert result.conflicting_files == (_PATH,)
    assert result.accepted_proposals == ()
    assert target.read_bytes() == _DIRTY
    assert all(path.read_bytes() == content for path, content in fixed.items())


def test_dispatch_captures_base_before_a_concurrent_edit(tmp_path: Path) -> None:
    target = tmp_path / _PATH
    target.write_bytes(_DIRTY)
    changed = _DIRTY + b"# changed after dispatch\r\n"
    captured: list[Path] = []

    def edit_parent(staging_root: Path) -> None:
        captured.append(staging_root)
        target.write_bytes(changed)

    proposal = _stage(tmp_path, "child", lambda data: data.replace(b"LAST = 2", b"LAST = 3"), during=edit_parent)
    assert proposal.base_file_hashes == {_PATH: hashlib.sha256(_DIRTY).hexdigest()}
    assert captured and not captured[0].exists()
    assert reconcile_staged_proposals((proposal,), project_root=tmp_path).stale_subagents == ("child",)
    patcher = RepoPatcher(ProjectContextManager(tmp_path, ".nexo_data"))
    result = integrate_staged_proposal(
        proposal,
        project_root=tmp_path,
        patcher=patcher,
        parent_reviewed=True,
        permission_mode=PermissionMode.ACCEPT_EDITS,
    )
    assert result.reason == "stale_base_file_hash"
    assert target.read_bytes() == changed


def test_second_target_drift_rolls_back_first_target_byte_for_byte(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_bytes(b"FIRST = 1\r\n")
    second.write_bytes(b"LAST = 2\n")
    paths = (first.name, second.name)
    proposal = StagedSubAgentProposal(
        subagent_id="child",
        objective="Editar constantes",
        affected_files=paths,
        proposed_patch={
            "changes": [
                {"path": first.name, "content": "FIRST = 3\r\n", "operation": "replace"},
                {"path": second.name, "content": "LAST = 4\n", "operation": "replace"},
            ]
        },
        base_file_hashes=hash_paths(tmp_path, paths),
        technical_justification="Cambio compuesto.",
    )
    patcher = RepoPatcher(ProjectContextManager(tmp_path, ".nexo_data"))
    original = patcher._apply_change

    def alongside(change, **kwargs):
        if change.path == second.name:
            second.write_bytes(b"LAST = 5\n")
        return original(change, **kwargs)

    monkeypatch.setattr(patcher, "_apply_change", alongside)
    result = integrate_staged_proposal(
        proposal,
        project_root=tmp_path,
        patcher=patcher,
        parent_reviewed=True,
        permission_mode=PermissionMode.ACCEPT_EDITS,
    )
    assert result.reason == "stale_or_locked_base"
    assert first.read_bytes() == b"FIRST = 1\r\n"
    assert second.read_bytes() == b"LAST = 5\n"


def test_manifest_rejects_unlisted_patch_paths(tmp_path: Path) -> None:
    (tmp_path / _PATH).write_bytes(_DIRTY)
    proposal = _stage(tmp_path, "child", lambda data: data.replace(b"FIRST = 1", b"FIRST = 3"))
    injected = replace(proposal, affected_files=(), base_file_hashes={})
    assert reconcile_staged_proposals((injected,), project_root=tmp_path).stale_subagents == ("child",)
    patcher = RepoPatcher(ProjectContextManager(tmp_path, ".nexo_data"))
    assert (
        integrate_staged_proposal(
            injected,
            project_root=tmp_path,
            patcher=patcher,
            parent_reviewed=True,
            permission_mode=PermissionMode.AUTOMATIC,
        ).status
        == "blocked"
    )
    assert (tmp_path / _PATH).read_bytes() == _DIRTY


def test_nested_git_workspace_cannot_be_copied_or_proposed(tmp_path: Path) -> None:
    nested = tmp_path / "vendor" / "dependency"
    nested.mkdir(parents=True)
    marker = nested / ".git"
    marker.write_text("gitdir: ../../.git/modules/dependency\n", encoding="utf-8")
    target = nested / _PATH
    target.write_bytes(_DIRTY)
    path = target.relative_to(tmp_path).as_posix()
    task = SubAgentTask.from_profile(
        default_agent_profile_registry().get("debugger"),
        parent_job_id="parent",
        task_id="child",
        objective="Editar el submódulo",
        workspace_scope=(path,),
    )

    def child(_task, _preview, _allowed, view: ScopedToolRegistryView) -> dict:
        assert not (view.project_context.profile.root_path / "vendor" / "dependency").exists()
        return {"proposed_patch": {"changes": [{"path": path, "content": "VALUE = 2\n"}]}}

    result = run_implementer_in_staging(
        task, project_root=tmp_path, parent_registry=SimpleNamespace(), execute_fn=child
    )
    assert result.status == "blocked"
    assert result.blocked_reason == "workspace_scope_violation"
    assert target.read_bytes() == _DIRTY
    assert marker.read_text(encoding="utf-8") == "gitdir: ../../.git/modules/dependency\n"


def test_copy_backend_handles_long_paths_without_repo_metadata(tmp_path: Path) -> None:
    target = tmp_path.joinpath(*("part" * 12 + str(index) for index in range(7)), _PATH)
    try:
        target.parent.mkdir(parents=True)
        target.write_bytes(_DIRTY)
    except OSError:
        if os.name != "nt":
            pytest.skip("El sistema de archivos de la prueba no soporta esta ruta.")
        extended = Path("\\\\?\\" + str(target))
        extended.parent.mkdir(parents=True, exist_ok=True)
        extended.write_bytes(_DIRTY)
        try:
            rel = target.relative_to(tmp_path).as_posix()
            task = SubAgentTask.from_profile(
                default_agent_profile_registry().get("debugger"),
                parent_job_id="parent",
                task_id="child",
                objective="Editar ruta larga",
                workspace_scope=(rel,),
            )

            def reject_dispatch(*_args) -> dict:
                pytest.fail("Una copia incompleta no puede iniciar el subagente.")

            result = run_implementer_in_staging(
                task,
                project_root=tmp_path,
                parent_registry=SimpleNamespace(),
                execute_fn=reject_dispatch,
            )
            assert result.blocked_reason == "staging_manifest_unavailable"
            assert extended.read_bytes() == _DIRTY
        finally:
            extended.unlink()
            root = Path("\\\\?\\" + str(tmp_path))
            for directory in extended.parents:
                if directory == root:
                    break
                directory.rmdir()
        return
    relative = target.relative_to(tmp_path).as_posix()
    proposal = _stage(tmp_path, "child", lambda data: data.replace(b"FIRST = 1", b"FIRST = 3"), path=relative)
    assert proposal.affected_files == (relative,)
    assert proposal.base_file_hashes == {relative: hashlib.sha256(_DIRTY).hexdigest()}
    assert target.read_bytes() == _DIRTY


def test_native_dispatch_requires_accepted_receipt_and_operator_digest(tmp_path: Path) -> None:
    target = tmp_path / _PATH
    target.write_bytes(_DIRTY)
    context = ProjectContextManager(tmp_path, ".nexo_data")
    data = context.profile.data_dir
    scopes = ConversationScopeStore(data)
    scope = scopes.create("test").open_as_project(tmp_path, data_root=data)
    scopes.save(scope)
    resolver = FilesystemScopeResolver(context, conversation_scope=scope, scope_store=scopes)
    patcher = RepoPatcher(context)
    shell = SafeShellRunner(project_root=tmp_path, timeout_seconds=10)
    registry = AgentToolRegistry(
        project_context=context,
        inventory=ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=4000),
        patcher=patcher,
        shell_runner=shell,
        filesystem_scope_resolver=resolver,
    )
    runtime = AgentRuntime(
        job_store=JobStore(data / "jobs"), executor=JobExecutor(), project_root=tmp_path, data_dir=data
    )
    runtime.executor.action_executor = SimpleNamespace(  # type: ignore[assignment]
        patcher=patcher,
        tool_registry=registry,
        shell_runner=shell,
        permission_scope_resolver=resolver,
    )
    job = runtime.start_turn_job(
        kind="task",
        objective=f"Implementa el cambio en {_PATH}",
        input_query=f"Implementa el cambio en {_PATH}",
        mission_mode="BUILD",
        expected_actions=("propose_patch",),
        affected_paths=(_PATH,),
    )
    left_content = _DIRTY.replace(b"FIRST = 1", b"FIRST = 4")
    right_content = _DIRTY.replace(b"LAST = 2", b"LAST = 3")
    new_content = left_content.replace(b"LAST = 2", b"LAST = 3")

    class Provider(ModelProvider):
        name = "fake"

        def supports_tools(self) -> bool:
            return True

    class Caller:
        _registry_lock = nullcontext()
        providers = {"local_fast": Provider()}
        last_call_result = None
        parent_steps = 0

        def call_model(self, messages, *_args, **_kwargs):
            content = left_content if "constante inicial" in str(messages) else right_content
            return SimpleNamespace(
                response=json.dumps(
                    {
                        "summary": "Implementación aislada",
                        "delivery_state": "delivered",
                        "proposed_patch": {"changes": [{"path": _PATH, "content": content.decode("utf-8")}]},
                    }
                ),
                tool_calls=(),
                finish_reason="stop",
                prompt_tokens=15,
                output_tokens=8,
            )

        def parent_call(self, *_args, **_kwargs):
            self.parent_steps += 1
            calls = (
                (
                    ToolCall(
                        id="stage",
                        name="delegate_subagents",
                        arguments=json.dumps(
                            {
                                "objective": "Implementa el cambio",
                                "tasks": [
                                    {
                                        "role": "debugger",
                                        "workspace_scope": [_PATH],
                                        "objective": "Edita la constante inicial",
                                    },
                                    {
                                        "role": "debugger",
                                        "workspace_scope": [_PATH],
                                        "objective": "Edita la constante final",
                                    },
                                ],
                            }
                        ),
                    ),
                )
                if self.parent_steps == 1
                else ()
            )
            self.last_call_result = SimpleNamespace(
                response="Propuesta delegada",
                tool_calls=calls,
                finish_reason="tool_calls" if calls else "stop",
                prompt_tokens=8,
                output_tokens=4,
            )
            return self.last_call_result.response

    caller = Caller()
    runtime.model_caller = caller
    flow = SimpleNamespace(
        tool_registry=registry,
        model_caller=caller,
        current_job_id=job.job_id,
        subagent_dispatch=runtime.run_subagents_for_job,
        _call_model=caller.parent_call,
    )
    with capability_scope("BUILD"):
        outcome = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": job.input_query}],
            alias="local_fast",
            reasoning_effort=None,
            effective_mode="programacion",
        )
    assert outcome is not None and outcome.steps[0].status == "ok"
    assert target.read_bytes() == _DIRTY
    (delegation,) = runtime.subagent_receipts(job.job_id)
    assert len(delegation["tasks"]) == 3
    (receipt,) = [row for row in delegation["tasks"] if row["role"] == "parent"]
    assert all(row["delivery_state"] == "not_delivered" for row in delegation["tasks"] if row["role"] != "parent")
    delegation_id = receipt["delegation_id"]
    task_id = receipt["task_id"]
    assert receipt["parent_verdict"] == "pending"
    args = f"{job.job_id} {delegation_id} {task_id}"

    plugin = BuiltinCommandPlugin()
    command_context = SimpleNamespace(
        agent_runtime=runtime,
        tool_registry=registry,
        project_context=context,
        pending_action=None,
        pending_patch=None,
    )
    blocked = plugin.handle(f"/mission subagent-apply {args}", command_context)
    assert "accepted_delegation_receipt_required" in blocked.user_message
    decisions = {
        requirement: {"verdict": "accepted", "reason": "Revisado por el padre."}
        for requirement in receipt["missing_requirement_ids"]
    }
    reviewed = plugin.handle(f"/mission subagent-review {args} {json.dumps(decisions)}", command_context)
    assert json.loads(reviewed.user_message)["accredited"] is True
    assert not runtime.workspace_locks.conflicting_write_locks((_PATH,), exclude_job_id=job.job_id)
    pending = plugin.handle(f"/mission subagent-apply {args}", command_context)
    preview = json.loads(pending.user_message)
    assert preview["status"] == "awaiting_approval", preview
    assert target.read_bytes() == _DIRTY
    applied = plugin.handle(f"/mission subagent-apply {args} {preview['proposal_digest']}", command_context)
    assert json.loads(applied.user_message)["status"] == "applied", (preview, applied.user_message)
    assert target.read_bytes() == new_content
    repeated = plugin.handle(f"/mission subagent-apply {args} {preview['proposal_digest']}", command_context)
    assert json.loads(repeated.user_message)["reason"] == "proposal_already_integrated"
    assert runtime.get_job(job.job_id).pending_patch == job.pending_patch
