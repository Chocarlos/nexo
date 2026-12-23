"""Pruebas P3.3: vista unificada /hooks, gobernanza, redaccion y contrato de registro."""

from __future__ import annotations

import json
from pathlib import Path

from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.conversation_scope import PermissionMode
from nexo.hooks import HookRegistry, HookRunner
from tests.test_builtin_commands import _make_context
from tests.test_file_mutation_workspace_fences import Env


def test_hooks_command_and_governance_rows_surface_full_metadata_without_token_leak(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    project = env.context
    script = project.profile.root_path / "hooks" / "inspect_secret.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    secret = "ghp_1234567890abcdef1234567890abcdef1234"
    script.write_text(f"import sys\nprint('salida TOKEN={secret}')\nsys.exit(1)\n", encoding="utf-8")

    context = _make_context(
        project_context=project,
        tool_registry=env.registry,
        conversation_scope=env.registry.filesystem_scope_resolver.conversation_scope,
    )
    plugin = BuiltinCommandPlugin()
    reg = plugin.handle(
        "/hooks register PostToolUse hooks/inspect_secret.py --id gov-1 --matcher read_* --on-failure block",
        context,
    )
    assert reg.handled and reg.user_message and "Token estricto:" in reg.user_message
    token = (
        [line for line in reg.user_message.splitlines() if "Token estricto:" in line][0]
        .split("Token estricto:", 1)[1]
        .strip()
    )

    # El token estricto no se expone en rows ni puede aprobarse con origen no humano.
    rows_pending = HookRegistry(project).governance_rows()
    assert len(rows_pending) == 1
    assert rows_pending[0]["origin"] == "human"
    assert rows_pending[0]["authorization"] == {"policy": "confirm_strict", "approved": False, "requires_human": True}
    assert rows_pending[0]["on_failure"] == "block"
    assert token not in json.dumps(rows_pending)

    denied_agent = HookRegistry(project).approve_registration("gov-1", confirmation_token=token, origin="agent")
    assert denied_agent.status == "blocked" and denied_agent.reason == "human_approval_required"

    approved = plugin.handle(f"/hooks approve gov-1 {token}", context)
    assert approved.handled and approved.user_message and "aprobado" in approved.user_message.lower()

    outcome = HookRunner(project).run_event("PostToolUse", tool_name="read_file")
    assert outcome.blocked is True and outcome.blocked_reason == "hook_on_failure_block_exit_1"

    listed = plugin.handle("/hooks list", context)
    assert listed.handled and listed.user_message
    assert "origen=human" in listed.user_message
    assert "fase=PostToolUse" in listed.user_message
    assert "autorizacion=confirm_strict" in listed.user_message
    assert "on_failure=block" in listed.user_message
    assert "ultimo_resultado=blocked (hook_on_failure_block_exit_1)" in listed.user_message
    assert secret not in listed.user_message

    denied_revoke = HookRegistry(project).revoke("gov-1", origin="agent")
    assert denied_revoke.status == "blocked" and denied_revoke.reason == "human_approval_required"

    revoked = plugin.handle("/hooks revoke gov-1", context)
    assert revoked.handled and revoked.user_message and "revocado" in revoked.user_message.lower()
    rows_after = HookRegistry(project).governance_rows()
    assert rows_after[0]["status"] == "revoked"
    assert rows_after[0]["authorization"]["approved"] is False
