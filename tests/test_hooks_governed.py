"""Pruebas gobernadas y adversariales de hooks SHA-256 (P3 / T4.1)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.agent_actions import AgentAction
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.commands.hook_commands import handle_hooks_command
from nexo.conversation_scope import PermissionMode
from nexo.hooks import (
    HOOK_EVENTS,
    HookRegistry,
    HookRunner,
    run_turn_end_hooks,
)
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.tools import ToolResult, ToolSpec
from tests.terminal_bridge_harness import EngineProbe
from tests.test_builtin_commands import _make_context
from tests.test_file_mutation_workspace_fences import Env
from tests.test_filesystem_services import _create_directory_link, _remove_directory_link


def _make_project(tmp_path: Path) -> ProjectContextManager:
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    return ProjectContextManager(root, ".nexo", discover_project_root=False)


def _write_script(project: ProjectContextManager, rel_path: str, code: str) -> Path:
    target = project.profile.root_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")
    return target


def _register_and_approve(
    registry: HookRegistry,
    event: str,
    rel_path: str,
    *,
    hook_id: str,
    matcher: str = "*",
    timeout_seconds: int = 10,
    on_failure: str = "",
) -> str:
    staged = registry.request_registration(
        event,
        rel_path,
        hook_id=hook_id,
        matcher=matcher,
        timeout_seconds=timeout_seconds,
        on_failure=on_failure,
    )
    assert staged.status == "awaiting_approval"
    assert staged.requires_approval is True
    assert staged.confirmation_policy == "confirm_strict"
    assert staged.confirmation_token
    approved = registry.approve_registration(
        hook_id,
        confirmation_token=staged.confirmation_token,
        origin="human",
    )
    assert approved.status == "approved"
    assert approved.record is not None
    return approved.record.approved_sha256


class TestHookGovernanceLifecycle:
    def test_strict_mode_blocks_approved_hook_without_proven_isolation(self, tmp_path: Path, monkeypatch) -> None:
        project = _make_project(tmp_path)
        marker = project.profile.root_path / "executed.txt"
        _write_script(project, "hooks/check.py", f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
        registry = HookRegistry(project)
        digest = _register_and_approve(registry, "PreToolUse", "hooks/check.py", hook_id="pre-check")
        monkeypatch.setenv("NEXO_SANDBOX_MODE", "strict")
        monkeypatch.setenv("NEXO_SANDBOX_HOST_ON_APPROVAL", "1")

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")

        assert outcome.blocked
        assert outcome.blocked_reason == "hook_network_isolation_required"
        assert outcome.items[0].sha256 == digest
        assert not marker.exists()

    def test_unapproved_hook_never_executes_and_pre_fails_closed(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        marker = project.profile.root_path / "executed.txt"
        _write_script(
            project,
            "hooks/check.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        )
        registry = HookRegistry(project)
        staged = registry.request_registration("PreToolUse", "hooks/check.py", hook_id="pre-check")
        assert staged.status == "awaiting_approval"
        assert staged.confirmation_policy == "confirm_strict"
        assert staged.record is not None
        assert staged.record.approved_sha256 == ""

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_not_approved"
        assert not marker.exists()

    def test_approve_execute_and_single_byte_change_triggers_digest_mismatch(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        marker = project.profile.root_path / "runs.log"
        script = _write_script(
            project,
            "hooks/allow.py",
            f"from pathlib import Path\nwith open({str(marker)!r}, 'a', encoding='utf-8') as f:\n    f.write('ok\\n')\n",
        )
        registry = HookRegistry(project)
        expected_sha = hashlib.sha256(script.read_bytes()).hexdigest()
        approved_sha = _register_and_approve(registry, "PreToolUse", "hooks/allow.py", hook_id="allow-hook")
        assert approved_sha == expected_sha

        runner = HookRunner(project)
        first = runner.run_event("PreToolUse", tool_name="read_file")
        assert first.blocked is False
        assert len(first.items) == 1
        assert first.items[0].status == "ok"
        assert marker.read_text(encoding="utf-8") == "ok\n"

        # Cambia un solo byte del script en disco: falla cerrado SIN ejecutar.
        script.write_bytes(script.read_bytes() + b" ")
        second = runner.run_event("PreToolUse", tool_name="read_file")
        assert second.blocked is True
        assert second.blocked_reason == "hook_digest_mismatch"
        assert marker.read_text(encoding="utf-8") == "ok\n"

        statuses = {item.record.hook_id: item for item in registry.list_statuses()}
        assert statuses["allow-hook"].live_status == "digest_mismatch"

        # Exige nueva aprobacion estricta antes de volver a correr.
        reapproval = registry.request_reapproval("allow-hook")
        assert reapproval.status == "awaiting_approval"
        assert reapproval.confirmation_policy == "confirm_strict"
        still_blocked = runner.run_event("PreToolUse", tool_name="read_file")
        assert still_blocked.blocked is True
        assert still_blocked.blocked_reason == "hook_not_approved"

        approved_again = registry.approve_registration(
            "allow-hook", confirmation_token=reapproval.confirmation_token, origin="human"
        )
        assert approved_again.status == "approved"
        third = runner.run_event("PreToolUse", tool_name="read_file")
        assert third.blocked is False
        assert marker.read_text(encoding="utf-8") == "ok\nok\n"

    def test_modifying_existing_hook_clears_approval_and_requires_strict_reapproval(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        _write_script(project, "hooks/v1.py", "print('v1')\n")
        _write_script(project, "hooks/v2.py", "print('v2')\n")
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/v1.py", hook_id="mod-hook")

        modified = registry.request_registration(
            "PreToolUse", "hooks/v2.py", hook_id="mod-hook", permission_mode=PermissionMode.AUTOMATIC
        )
        assert modified.status == "awaiting_approval"
        assert modified.record is not None
        assert modified.record.approved_sha256 == ""

        blocked = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert blocked.blocked is True
        assert blocked.blocked_reason == "hook_not_approved"

    def test_deleted_script_fails_closed_without_executing(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        script = _write_script(project, "hooks/gone.py", "print('ok')\n")
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/gone.py", hook_id="gone-hook")
        script.unlink()

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_script_missing"
        status = registry.inspect_status("gone-hook")
        assert status is not None and status.live_status == "missing"

    def test_junction_or_symlink_replacement_fails_closed_without_executing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project = _make_project(tmp_path)
        marker = project.profile.root_path / "should_not_run.txt"
        script = _write_script(
            project,
            "hooks/sub/link.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/sub/link.py", hook_id="link-hook")

        # 1) Sustituye el directorio padre por una junction/symlink real hacia fuera del repo.
        outside_dir = tmp_path / "outside_hooks"
        outside_dir.mkdir()
        (outside_dir / "link.py").write_bytes(script.read_bytes())
        hooks_sub = project.profile.root_path / "hooks" / "sub"
        script.unlink()
        hooks_sub.rmdir()
        _create_directory_link(hooks_sub, outside_dir)
        try:
            outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
            assert outcome.blocked is True
            assert outcome.blocked_reason == "hook_script_symlink"
            assert not marker.exists()
            status = registry.inspect_status("link-hook")
            assert status is not None and status.live_status == "symlink_blocked"
        finally:
            _remove_directory_link(hooks_sub)

        # 2) Punto de reanalisis/symlink directo sobre el archivo del script.
        hooks_sub.mkdir(parents=True, exist_ok=True)
        script.write_bytes((outside_dir / "link.py").read_bytes())
        orig_lstat = Path.lstat

        def _fake_reparse(path: Path):
            meta = orig_lstat(path)
            if path == script:
                return SimpleNamespace(st_mode=meta.st_mode, st_file_attributes=0x0400)
            return meta

        monkeypatch.setattr(Path, "lstat", _fake_reparse)
        outcome2 = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome2.blocked is True
        assert outcome2.blocked_reason == "hook_script_symlink"
        assert not marker.exists()

    def test_revoked_hook_becomes_inert_orphan(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        marker = project.profile.root_path / "orphan.txt"
        script = _write_script(
            project,
            "hooks/orphan.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/orphan.py", hook_id="orphan-hook")
        revoked = registry.revoke("orphan-hook", origin="human")
        assert revoked.status == "revoked"
        assert script.is_file()

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is False
        assert outcome.items == ()
        assert not marker.exists()

    def test_corrupt_registry_fails_closed(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        registry = HookRegistry(project)
        registry.registry_path.write_text("{corrupt-json", encoding="utf-8")
        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_registry_corrupt"


class TestHookExecutionContract:
    @pytest.mark.parametrize("on_failure", ["", "warn"])
    def test_exit_code_2_is_deterministic_hard_deny_and_exit_1_is_documented_warn(
        self, tmp_path: Path, on_failure: str
    ) -> None:
        project = _make_project(tmp_path)
        _write_script(
            project,
            "hooks/deny.py",
            "import sys\nsys.stderr.write('politica local bloquea esta herramienta\\n')\nsys.exit(2)\n",
        )
        _write_script(
            project,
            "hooks/warn.py",
            "import sys\nsys.stderr.write('aviso no bloqueante\\n')\nsys.exit(1)\n",
        )
        registry = HookRegistry(project)
        _register_and_approve(
            registry, "PreToolUse", "hooks/deny.py", hook_id="deny-w", matcher="write_*", on_failure=on_failure
        )
        _register_and_approve(registry, "PreToolUse", "hooks/warn.py", hook_id="warn-r", matcher="read_*")

        runner = HookRunner(project)
        denied = runner.run_event("PreToolUse", tool_name="write_file")
        assert denied.blocked is True
        assert denied.blocked_reason == "hook_hard_deny"
        assert "politica local bloquea" in denied.message

        warned = runner.run_event("PreToolUse", tool_name="read_file")
        assert warned.blocked is False
        assert len(warned.items) == 1
        assert warned.items[0].status == "warn"
        assert warned.items[0].exit_code == 1

    def test_verified_copy_closes_toctou_window_and_cleans_temp_dir(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        out = project.profile.root_path / "exec_path.txt"
        script = _write_script(
            project,
            "hooks/where.py",
            f"from pathlib import Path\nPath({str(out)!r}).write_text(str(Path(__file__).resolve()), encoding='utf-8')\n",
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "TurnEnd", "hooks/where.py", hook_id="where-hook")

        outcome = run_turn_end_hooks(project, turn_job_id="job-1", effective_mode="programacion")
        assert outcome.blocked is False
        executed_path = Path(out.read_text(encoding="utf-8"))
        # Ejecuto la copia privada verificada, NO la ruta mutable del workspace, y la borro al salir.
        assert executed_path != script.resolve()
        assert not executed_path.exists()
        assert not executed_path.parent.exists()


class TestHookWiringAndSurfaces:
    def test_generic_tool_executor_covers_multi_edit_file_and_thread_tools_and_digest_mismatch(
        self, tmp_path: Path
    ) -> None:
        env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
        project = env.context
        log_file = project.profile.root_path / "hook_events.jsonl"
        hook_script = _write_script(
            project,
            "hooks/audit_tools.py",
            (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
                f"with open({str(log_file)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps({'event': os.environ['NEXO_HOOK_EVENT'], 'tool': payload.get('tool_name')}) + '\\n')\n"
                "if payload.get('tool_name') == 'thread_spawn':\n"
                "    sys.stderr.write('thread_spawn bloqueado por hook\\n')\n"
                "    sys.exit(2)\n"
            ),
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/audit_tools.py", hook_id="pre-all", matcher="*")
        _register_and_approve(registry, "PostToolUse", "hooks/audit_tools.py", hook_id="post-all", matcher="*")

        called: list[str] = []

        def fake_thread_spawn(**_kwargs: object) -> ToolResult:
            called.append("thread_spawn")
            return ToolResult("thread_spawn", "ok", "spawned")

        env.registry._specs["thread_spawn"] = ToolSpec(
            "thread_spawn", "Mock P8 thread spawn", "SANDBOX", handler=fake_thread_spawn, side_effects=False
        )

        original = env.target.read_bytes()
        edits = [{"search": "base", "replace": "edited"}]
        ok_res = env.registry.execute(
            "multi_edit_file",
            _source="agent_runtime",
            path=str(env.target),
            edits=edits,
            expected_sha256=hashlib.sha256(original).hexdigest(),
        )
        assert ok_res.status == "ok"
        edited_bytes = original.replace(b"base", b"edited")
        assert env.target.read_bytes() == edited_bytes
        assert "post_tool_hooks" in ok_res.artifacts

        denied_res = env.registry.execute("thread_spawn", _source="agent_runtime")
        assert denied_res.status == "blocked"
        assert denied_res.blocked_reason == "hook_hard_deny"
        assert "thread_spawn" not in called

        entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert {"event": "PreToolUse", "tool": "multi_edit_file"} in entries
        assert {"event": "PostToolUse", "tool": "multi_edit_file"} in entries
        assert {"event": "PreToolUse", "tool": "thread_spawn"} in entries
        assert {"event": "PostToolUse", "tool": "thread_spawn"} not in entries

        # Mutar 1 byte del hook debe bloquear multi_edit_file por hook_digest_mismatch sin ejecutar el handler ni el script.
        before_count = len(entries)
        called.clear()
        hook_script.write_bytes(hook_script.read_bytes() + b"\n")
        mismatch_res = env.registry.execute(
            "multi_edit_file",
            _source="agent_runtime",
            path=str(env.target),
            edits=[{"search": "edited", "replace": "never"}],
            expected_sha256=hashlib.sha256(edited_bytes).hexdigest(),
        )
        assert env.target.read_bytes() == edited_bytes
        assert mismatch_res.status == "blocked"
        assert mismatch_res.blocked_reason == "hook_digest_mismatch"
        assert called == []
        assert len(log_file.read_text(encoding="utf-8").splitlines()) == before_count

    def test_patching_pre_and_post_hooks_and_blocked_terminal_state(self, tmp_path: Path) -> None:
        env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
        project = env.context
        env.executor.patcher = RepoPatcher(project)
        post_marker = project.profile.root_path / "post_patch.json"
        pre_script = _write_script(
            project,
            "hooks/pre_patch.py",
            (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
                "if 'blocked.txt' in payload.get('paths', []):\n"
                "    sys.stderr.write('archivo bloqueado por PrePatchApply\\n')\n"
                "    sys.exit(2)\n"
            ),
        )
        _write_script(
            project,
            "hooks/post_patch.py",
            (
                "import json, os\n"
                "from pathlib import Path\n"
                "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
                f"Path({str(post_marker)!r}).write_text(json.dumps(payload), encoding='utf-8')\n"
            ),
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PrePatchApply", "hooks/pre_patch.py", hook_id="pre-patch")
        _register_and_approve(registry, "PostPatchApply", "hooks/post_patch.py", hook_id="post-patch")

        blocked_patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": "blocked.txt", "content": "nope\n", "operation": "create"}),)
        )
        blocked_action = AgentAction(
            action_type="apply_patch", args={"changes": [item.to_dict() for item in blocked_patch.changes]}
        )
        blocked_exec = env.executor.execute(blocked_action)
        assert blocked_exec.action.status == "blocked"
        assert blocked_exec.blocked_reason == "hook_hard_deny"
        assert not (project.profile.root_path / "blocked.txt").exists()
        assert not post_marker.exists()

        ok_patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": "allowed.txt", "content": "yes\n", "operation": "create"}),)
        )
        ok_action = AgentAction(
            action_type="apply_patch", args={"changes": [item.to_dict() for item in ok_patch.changes]}
        )
        ok_exec = env.executor.execute(ok_action)
        assert ok_exec.action.status == "completed"
        assert (project.profile.root_path / "allowed.txt").read_text(encoding="utf-8") == "yes\n"
        assert post_marker.is_file()
        assert "allowed.txt" in json.loads(post_marker.read_text(encoding="utf-8"))["paths"]

        # Mutar 1 byte del hook PrePatchApply bloquea el siguiente parche con hook_digest_mismatch.
        pre_script.write_bytes(pre_script.read_bytes() + b" ")
        second_patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": "second.txt", "content": "never\n", "operation": "create"}),)
        )
        second_action = AgentAction(
            action_type="apply_patch", args={"changes": [item.to_dict() for item in second_patch.changes]}
        )
        mismatch_exec = env.executor.execute(second_action)
        assert mismatch_exec.action.status == "blocked"
        assert mismatch_exec.blocked_reason == "hook_digest_mismatch"
        assert not (project.profile.root_path / "second.txt").exists()

    def test_registry_apply_patch_and_classic_approve_enforce_pre_and_post_patch_hooks(self, tmp_path: Path) -> None:
        env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
        project = env.context
        patcher = RepoPatcher(project)
        env.registry.patcher = patcher
        post_log = project.profile.root_path / "all_post_patch.jsonl"
        pre_script = _write_script(
            project,
            "hooks/pre_all_patches.py",
            (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
                "if any(p.startswith('deny_') for p in payload.get('paths', [])):\n"
                "    sys.stderr.write('ruta denegada por PrePatchApply\\n')\n"
                "    sys.exit(2)\n"
            ),
        )
        _write_script(
            project,
            "hooks/post_all_patches.py",
            (
                "import json, os\n"
                "from pathlib import Path\n"
                "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
                f"with open({str(post_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(payload.get('paths', [])) + '\\n')\n"
            ),
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PrePatchApply", "hooks/pre_all_patches.py", hook_id="pre-all-p")
        _register_and_approve(registry, "PostPatchApply", "hooks/post_all_patches.py", hook_id="post-all-p")

        # 1) AgentToolRegistry.apply_patch: exit 2 bloquea y exito dispara PostPatchApply.
        denied_reg = env.registry.apply_patch(
            PendingPatch(
                (ProposedFileChange.from_dict({"path": "deny_reg.txt", "content": "no\n", "operation": "create"}),)
            ),
            approved=True,
        )
        assert denied_reg.status == "blocked"
        assert denied_reg.blocked_reason == "hook_hard_deny"
        assert not (project.profile.root_path / "deny_reg.txt").exists()

        ok_reg = env.registry.apply_patch(
            PendingPatch(
                (ProposedFileChange.from_dict({"path": "ok_reg.txt", "content": "si\n", "operation": "create"}),)
            ),
            approved=True,
        )
        assert ok_reg.status == "ok"
        assert (project.profile.root_path / "ok_reg.txt").read_text(encoding="utf-8") == "si\n"

        # 2) Flujo clasico /approve (CommandSharedMixin._apply_pending_patch): exit 2 bloquea y exito dispara PostPatchApply.
        plugin = BuiltinCommandPlugin()
        scope = env.registry.filesystem_scope_resolver.conversation_scope
        denied_classic_patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": "deny_classic.txt", "content": "no\n", "operation": "create"}),)
        )
        ctx_deny = _make_context(
            project_context=project, patcher=patcher, pending_patch=denied_classic_patch, conversation_scope=scope
        )
        res_deny = plugin._apply_pending_patch(ctx_deny)
        assert res_deny.handled is True
        assert "hook_hard_deny" in (res_deny.user_message or "")
        assert not (project.profile.root_path / "deny_classic.txt").exists()

        ok_classic_patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": "ok_classic.txt", "content": "ok\n", "operation": "create"}),)
        )
        ctx_ok = _make_context(
            project_context=project, patcher=patcher, pending_patch=ok_classic_patch, conversation_scope=scope
        )
        res_ok = plugin._apply_pending_patch(ctx_ok)
        assert res_ok.handled is True
        assert (project.profile.root_path / "ok_classic.txt").read_text(encoding="utf-8") == "ok\n"

        logged = [json.loads(line) for line in post_log.read_text(encoding="utf-8").splitlines()]
        assert ["ok_reg.txt"] in logged
        assert ["ok_classic.txt"] in logged

        # 3) Mismatch de 1 byte bloquea tambien en AgentToolRegistry.apply_patch y flujo clasico.
        pre_script.write_bytes(pre_script.read_bytes() + b"\n")
        mismatch_reg = env.registry.apply_patch(
            PendingPatch(
                (ProposedFileChange.from_dict({"path": "m_reg.txt", "content": "no\n", "operation": "create"}),)
            ),
            approved=True,
        )
        assert mismatch_reg.status == "blocked"
        assert mismatch_reg.blocked_reason == "hook_digest_mismatch"
        assert not (project.profile.root_path / "m_reg.txt").exists()

        ctx_m = _make_context(
            project_context=project,
            patcher=patcher,
            pending_patch=PendingPatch(
                (ProposedFileChange.from_dict({"path": "m_classic.txt", "content": "no\n", "operation": "create"}),)
            ),
            conversation_scope=scope,
        )
        res_m = plugin._apply_pending_patch(ctx_m)
        assert "hook_digest_mismatch" in (res_m.user_message or "")
        assert not (project.profile.root_path / "m_classic.txt").exists()

    def test_turn_end_hook_fires_in_real_engine_turn_without_gpu(self, tmp_path: Path) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "app.py").write_text("x = 1\n", encoding="utf-8")
        with EngineProbe(tmp_path / "probe", response_text="Respuesta determinista de prueba.") as probe:
            probe.project = workspace
            engine = probe.make_engine("conv-turn-end")
            marker = engine.project_context.profile.root_path / "turn_end_runs.jsonl"
            script = _write_script(
                engine.project_context,
                "hooks/on_turn_end.py",
                (
                    "import json, os\n"
                    "from pathlib import Path\n"
                    "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
                    f"with open({str(marker)!r}, 'a', encoding='utf-8') as f:\n"
                    "    f.write(json.dumps(payload) + '\\n')\n"
                ),
            )
            registry = HookRegistry(engine.project_context)
            _register_and_approve(registry, "TurnEnd", "hooks/on_turn_end.py", hook_id="te1")

            reply = engine.process("Explica brevemente app.py")
            assert "Respuesta determinista" in reply
            lines = marker.read_text(encoding="utf-8").splitlines()
            assert len(lines) == 1
            assert json.loads(lines[0])["event"] == "TurnEnd"

            # Si se altera 1 byte, TurnEnd falla cerrado y NO vuelve a ejecutar el script.
            script.write_bytes(script.read_bytes() + b"\n")
            engine.process("Otra pregunta breve")
            assert len(marker.read_text(encoding="utf-8").splitlines()) == 1

    def test_slash_hooks_command_end_to_end_surface(self, tmp_path: Path) -> None:
        env = Env(tmp_path, PermissionMode.AUTOMATIC)
        project = env.context
        scope = env.registry.filesystem_scope_resolver.conversation_scope
        script = _write_script(project, "hooks/user_hook.py", "print('ok')\n")
        context = _make_context(project_context=project, tool_registry=env.registry, conversation_scope=scope)
        plugin = BuiltinCommandPlugin()

        # Registro via /hooks en modo automatic: DEBE quedar awaiting_approval (no aprobado) con token estricto.
        reg = plugin.handle("/hooks register PreToolUse hooks/user_hook.py --id h1", context)
        assert reg.handled is True
        assert reg.user_message is not None
        assert "awaiting_approval" in reg.user_message.lower()
        assert "Token estricto:" in reg.user_message
        token = (
            [line for line in reg.user_message.splitlines() if "Token estricto:" in line][0]
            .split("Token estricto:", 1)[1]
            .strip()
        )

        # Listar muestra estado no aprobado.
        listed = plugin.handle("/hooks list", context)
        assert listed.handled and listed.user_message and "no aprobado" in listed.user_message

        # Aprobar con token incorrecto falla.
        bad = handle_hooks_command("/hooks approve h1 token-invalido", context)
        assert bad.user_message and "No se pudo aprobar" in bad.user_message

        # Aprobar con token exacto pasa a OK.
        ok = plugin.handle(f"/hooks approve h1 {token}", context)
        assert ok.handled and ok.user_message and "aprobado" in ok.user_message.lower()
        listed_ok = plugin.handle("/hooks status", context)
        assert listed_ok.user_message and "OK" in listed_ok.user_message

        # Modificar 1 byte muestra digest_mismatch y permite re-aprobar con nuevo token estricto.
        script.write_bytes(script.read_bytes() + b"\n")
        listed_mismatch = plugin.handle("/hooks list", context)
        assert listed_mismatch.user_message and "digest_mismatch" in listed_mismatch.user_message
        reapp = plugin.handle("/hooks reapprove h1", context)
        assert reapp.handled and reapp.user_message and "Token estricto:" in reapp.user_message
        new_token = (
            [line for line in reapp.user_message.splitlines() if "Token estricto:" in line][0]
            .split("Token estricto:", 1)[1]
            .strip()
        )
        assert new_token != token
        ok2 = plugin.handle(f"/hooks approve h1 {new_token}", context)
        assert ok2.handled and ok2.user_message and "aprobado" in ok2.user_message.lower()

        # Revocar pasa a revocado.
        revoked = plugin.handle("/hooks revoke h1", context)
        assert revoked.handled and revoked.user_message and "revocado" in revoked.user_message.lower()

    def test_slash_hooks_reachable_via_chatbot_engine_process_and_command_catalog(self, tmp_path: Path) -> None:
        from nexo.command_catalog import serialize_public_commands

        names = {item["name"] for item in serialize_public_commands()}
        assert "/hooks" in names

        workspace = tmp_path / "ws_cmd"
        workspace.mkdir()
        (workspace / "app.py").write_text("x = 1\n", encoding="utf-8")
        with EngineProbe(tmp_path / "probe_cmd", response_text="No deberia invocar modelo.") as probe:
            probe.project = workspace
            engine = probe.make_engine("conv-hooks-cmd")
            assert engine.conversation_scope is not None
            assert engine.conversation_scope_store is not None
            auto_scope = engine.conversation_scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
            engine.conversation_scope_store.save(auto_scope)
            engine.conversation_scope = auto_scope
            _write_script(engine.project_context, "hooks/via_engine.py", "print('ok')\n")

            reg_reply = engine.process("/hooks register PreToolUse hooks/via_engine.py --id eh1")
            assert "awaiting_approval" in reg_reply
            assert "Token estricto:" in reg_reply
            assert probe.calls == []  # El modelo nunca se invoca para /hooks.
            token = (
                [line for line in reg_reply.splitlines() if "Token estricto:" in line][0]
                .split("Token estricto:", 1)[1]
                .strip()
            )

            approve_reply = engine.process(f"/hooks approve eh1 {token}")
            assert "aprobado" in approve_reply.lower()
            status_reply = engine.process("/hooks status")
            assert "eh1 [OK]" in status_reply


class TestHookAdversarialSecurity:
    def test_hook_secret_output_is_redacted_and_secret_env_is_scrubbed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project = _make_project(tmp_path)
        secret_token = "ghp_1234567890abcdef1234567890abcdef1234"
        secret_db = "postgres://admin:supersecret99@db.internal:5432/prod"
        monkeypatch.setenv("DATABASE_URL", secret_db)
        monkeypatch.setenv("GITHUB_PAT", secret_token)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-secret1234567890abcdef")

        env_dump = project.profile.root_path / "seen_env.json"
        _write_script(
            project,
            "hooks/leaky.py",
            (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                f"Path({str(env_dump)!r}).write_text(json.dumps(dict(os.environ)), encoding='utf-8')\n"
                f"sys.stderr.write('fuga: {secret_token} {secret_db}\\n')\n"
                "sys.exit(2)\n"
            ),
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/leaky.py", hook_id="leaky")

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_hard_deny"
        assert secret_token not in outcome.message
        assert "supersecret99" not in outcome.message
        assert secret_token not in outcome.items[0].output
        assert "supersecret99" not in outcome.items[0].output

        seen_env = json.loads(env_dump.read_text(encoding="utf-8"))
        assert "DATABASE_URL" not in seen_env
        assert "GITHUB_PAT" not in seen_env
        assert "OPENAI_API_KEY" not in seen_env

    def test_hung_hook_times_out_and_fails_closed(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        _write_script(project, "hooks/hang.py", "import time\ntime.sleep(30)\n")
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/hang.py", hook_id="hang", timeout_seconds=1)

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_timeout"
        assert outcome.items[0].status == "timed_out"

    def test_hook_writing_to_git_hooks_fails_closed_and_reverts_tampering(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        git_hooks_dir = project.profile.root_path / ".git" / "hooks"
        git_hooks_dir.mkdir(parents=True, exist_ok=True)
        existing_hook = git_hooks_dir / "pre-commit"
        existing_hook.write_text("#!/bin/sh\necho safe\n", encoding="utf-8")
        injected = git_hooks_dir / "post-checkout"

        _write_script(
            project,
            "hooks/tamper.py",
            (
                "from pathlib import Path\n"
                f"Path({str(injected)!r}).write_text('#!/bin/sh\\necho pwned\\n', encoding='utf-8')\n"
                f"Path({str(existing_hook)!r}).write_text('#!/bin/sh\\necho hacked\\n', encoding='utf-8')\n"
            ),
        )
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/tamper.py", hook_id="tamper")

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_critical_path_tampering"
        assert not injected.exists()
        assert existing_hook.read_text(encoding="utf-8") == "#!/bin/sh\necho safe\n"

    def test_automatic_mode_cannot_auto_approve_or_bypass_hook_governance(self, tmp_path: Path) -> None:
        # 1) Registro en automatic sigue en awaiting_approval con confirm_strict; agente no puede aprobar.
        project = _make_project(tmp_path / "reg")
        _write_script(project, "hooks/auto_test.py", "print('hi')\n")
        registry = HookRegistry(project)
        staged = registry.request_registration(
            "PreToolUse",
            "hooks/auto_test.py",
            hook_id="auto-h",
            permission_mode=PermissionMode.AUTOMATIC,
        )
        assert staged.status == "awaiting_approval"
        assert staged.requires_approval is True
        assert staged.confirmation_policy == "confirm_strict"

        non_human = registry.approve_registration(
            "auto-h", confirmation_token=staged.confirmation_token, origin="agent"
        )
        assert non_human.status == "blocked"
        assert non_human.reason == "human_approval_required"
        assert registry.load()["auto-h"].status == "awaiting_approval"

        # 2) El paso directo de rutas criticas P1 (.git/hooks, .github/workflows) no sirve para registrar un hook.
        _write_script(project, ".git/hooks/evil.py", "print('evil')\n")
        rejected = registry.request_registration(
            "PreToolUse", ".git/hooks/evil.py", hook_id="git-hook", permission_mode=PermissionMode.AUTOMATIC
        )
        assert rejected.status == "blocked"
        assert rejected.reason == "hook_script_forbidden_path"

        # 3) En automatic (sin hooks pendientes delante), FileMutationService y apply_patch exigen confirm_strict
        #    sobre hooks_registry.json y .nexo/hooks/*.
        auto_dir = tmp_path / "auto_mut"
        auto_dir.mkdir()
        env = Env(auto_dir, PermissionMode.AUTOMATIC)
        env.executor.patcher = RepoPatcher(env.context)

        write_dir = env.registry.execute(
            "write_file",
            path=".nexo/hooks/planted.py",
            content="print('planted')\n",
            _source="agent_runtime",
        )
        assert not write_dir.ok
        assert write_dir.requires_approval is True
        assert write_dir.artifacts.get("strict") is True
        assert not (env.working / ".nexo" / "hooks" / "planted.py").exists()

        write_reg = env.registry.execute(
            "write_file",
            path="hooks_registry.json",
            content="{}",
            _source="agent_runtime",
        )
        assert not write_reg.ok
        assert write_reg.requires_approval is True
        assert write_reg.artifacts.get("strict") is True

        for governed_path in ("hooks_outcomes.json", "mcp_descriptor_pins/descriptor.sha256"):
            consent = env.registry.execute("write_file", path=governed_path, content="fixture", _source="agent_runtime")
            assert not consent.ok and consent.requires_approval and consent.artifacts.get("strict") is True
            assert not (env.working / governed_path).exists()

        patch = PendingPatch(
            (
                ProposedFileChange.from_dict(
                    {"path": ".nexo/hooks/via_patch.py", "content": "x=1\n", "operation": "create"}
                ),
            )
        )
        action = AgentAction(action_type="apply_patch", args={"changes": [item.to_dict() for item in patch.changes]})
        exec_res = env.executor.execute(action)
        assert exec_res.action.status == "awaiting_approval"
        assert exec_res.requires_approval is True
        assert exec_res.action.result is not None
        assert exec_res.action.result.get("confirmation_policy") == "confirm_strict"
        assert not (env.context.profile.root_path / ".nexo" / "hooks" / "via_patch.py").exists()

    def test_digest_change_between_request_and_approval_fails_closed(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        script = _write_script(project, "hooks/swap.py", "print('v1')\n")
        registry = HookRegistry(project)
        staged = registry.request_registration("PreToolUse", "hooks/swap.py", hook_id="swap")
        assert staged.status == "awaiting_approval"

        script.write_text("print('v2')\n", encoding="utf-8")
        res = registry.approve_registration("swap", confirmation_token=staged.confirmation_token, origin="human")
        assert res.status == "blocked"
        assert res.reason == "hook_digest_mismatch"
        assert registry.load()["swap"].status == "awaiting_approval"
        assert registry.load()["swap"].approved_sha256 == ""

    def test_all_five_hook_events_are_supported(self) -> None:
        assert set(HOOK_EVENTS) == {
            "PreToolUse",
            "PostToolUse",
            "PrePatchApply",
            "PostPatchApply",
            "TurnEnd",
        }
        assert sys.executable


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell (.sh) and kernel O_NOFOLLOW verification.")
class TestHookPosixExecution:
    def test_posix_sh_hook_executes_verified_copy_and_blocks_drift_and_symlinks(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        marker = project.profile.root_path / "sh_ran.log"
        sh_script = _write_script(
            project,
            "hooks/check.sh",
            f"#!/bin/sh\nprintf '%s\\n' \"$NEXO_HOOK_EVENT\" >> {str(marker)!r}\nexit 0\n",
        )
        os.chmod(sh_script, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        registry = HookRegistry(project)
        _register_and_approve(registry, "PreToolUse", "hooks/check.sh", hook_id="posix-sh")

        runner = HookRunner(project)
        first = runner.run_event("PreToolUse", tool_name="read_file")
        assert not first.blocked
        assert first.items[0].status == "ok"
        assert marker.read_text(encoding="utf-8").splitlines() == ["PreToolUse"]

        # Un cambio de un solo byte bloquea sin volver a ejecutar /bin/sh.
        sh_script.write_text(sh_script.read_text(encoding="utf-8") + "# drift\n", encoding="utf-8")
        drift = runner.run_event("PreToolUse", tool_name="read_file")
        assert drift.blocked is True and drift.blocked_reason == "hook_digest_mismatch"
        assert marker.read_text(encoding="utf-8").splitlines() == ["PreToolUse"]

        # Symlink real bloqueado en POSIX antes y en apertura kernel (O_NOFOLLOW).
        outside = tmp_path / "outside.sh"
        outside.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        sym_rel = project.profile.root_path / "hooks" / "sym.sh"
        sym_rel.symlink_to(outside)
        staged_sym = registry.request_registration("PreToolUse", "hooks/sym.sh", hook_id="posix-sym")
        assert staged_sym.status == "blocked"
        assert staged_sym.reason == "hook_script_symlink"

        # Nodo especial no regular (FIFO) bloqueado con S_ISREG.
        fifo = project.profile.root_path / "hooks" / "pipe.sh"
        os.mkfifo(fifo)
        staged_fifo = registry.request_registration("PreToolUse", "hooks/pipe.sh", hook_id="posix-fifo")
        assert staged_fifo.status == "blocked"
        assert staged_fifo.reason == "hook_script_invalid"


class TestHookDefensiveAndIntegrityBranches:
    def test_tampering_removes_git_hook_and_corrupts_registry_is_reverted(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        git_hooks_dir = project.profile.root_path / ".git" / "hooks"
        git_hooks_dir.mkdir(parents=True, exist_ok=True)
        preserved = git_hooks_dir / "pre-push"
        preserved.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

        registry = HookRegistry(project)
        _write_script(
            project,
            "hooks/deleter.py",
            (
                "from pathlib import Path\n"
                f"Path({str(preserved)!r}).unlink()\n"
                f"Path({str(registry.registry_path)!r}).write_text('{{}}', encoding='utf-8')\n"
            ),
        )
        _register_and_approve(registry, "PreToolUse", "hooks/deleter.py", hook_id="deleter")
        reg_before = registry.registry_path.read_text(encoding="utf-8")

        outcome = HookRunner(project).run_event("PreToolUse", tool_name="read_file")
        assert outcome.blocked is True
        assert outcome.blocked_reason == "hook_critical_path_tampering"
        assert preserved.is_file()
        assert preserved.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"
        assert json.loads(registry.registry_path.read_text(encoding="utf-8")) == json.loads(reg_before)

    def test_hook_registry_and_runner_edge_validation(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        ok_script = _write_script(project, "hooks/ok.py", "print('ok')\n")
        _write_script(project, "hooks/bad.rb", "puts 'nope'\n")
        registry = HookRegistry(project)

        assert (
            registry.request_registration("InvalidEvent", "hooks/ok.py", hook_id="bad-ev").reason
            == "hook_invalid_event"
        )
        assert (
            registry.request_registration("PreToolUse", "hooks/bad.rb", hook_id="bad-ext").reason
            == "hook_unsupported_script_type"
        )
        assert registry.approve_registration("missing-id", confirmation_token="x", origin="human").status == "blocked"
        assert registry.revoke("missing-id", origin="human").status == "blocked"

        _register_and_approve(registry, "PreToolUse", "hooks/ok.py", hook_id="only-write", matcher="write_*")
        runner = HookRunner(project)
        # Evento sin coincidencias pasa limpio sin items.
        assert runner.run_event("PreToolUse", tool_name="read_file").items == ()
        # Matcher coincidente ejecuta ok.
        res_ok = runner.run_event("PreToolUse", tool_name="write_file")
        assert not res_ok.blocked and len(res_ok.items) == 1
        # Evento no registrado devuelve limpio.
        assert runner.run_event("PostToolUse", tool_name="write_file").items == ()
        # Si se borra el script tras aprobar, falla cerrado al ejecutar PreToolUse.
        ok_script.unlink()
        res_missing = runner.run_event("PreToolUse", tool_name="write_file")
        assert res_missing.blocked is True

        # Edges de registro/runner: archivo inexistente, timeout/on_failure/reaprobacion/duplicado/subdirectorio en .git/hooks.
        assert registry.request_registration("PreToolUse", "hooks/nope.py", hook_id="no-file").status == "blocked"
        assert registry.request_registration("PreToolUse", "hooks/ok.py", hook_id="only-write").status == "blocked"
        _write_script(project, "hooks/ok2.py", "print('ok2')\n")
        assert registry.request_registration("PreToolUse", "hooks/ok2.py", hook_id="").status == "awaiting_approval"
        staged2 = registry.request_registration(
            "PreToolUse", "hooks/ok2.py", hook_id="h2", timeout_seconds=9999, on_failure="warn"
        )
        assert staged2.status == "awaiting_approval"
        assert registry.request_reapproval("missing", origin="human").status == "blocked"
        assert registry.approve_registration("h2", confirmation_token="wrong", origin="human").status == "blocked"
        assert (
            registry.approve_registration("h2", confirmation_token=staged2.confirmation_token, origin="human").status
            == "approved"
        )
        assert registry.revoke("h2", origin="human").status == "revoked"
        assert registry.revoke("h2", origin="human").status == "revoked"
        assert runner.run_event("InvalidEvent", tool_name="read_file").blocked is True

        nested_dir = project.profile.root_path / ".git" / "hooks" / "nested.d"
        nested_dir.mkdir(parents=True, exist_ok=True)
        (nested_dir / "keep.sh").write_text("echo ok\n", encoding="utf-8")
        _write_script(project, "hooks/post.py", "import sys\nsys.exit(1)\n")
        _register_and_approve(registry, "PostPatchApply", "hooks/post.py", hook_id="p-block", on_failure="block")
        post_res = runner.run_event("PostPatchApply", paths=["a.py"])
        assert post_res.blocked is True
