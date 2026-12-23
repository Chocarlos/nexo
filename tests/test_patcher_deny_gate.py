"""Regresion: una politica de riesgo 'deny' es un bloqueo duro en TODAS las vías.

Antes, RepoPatcher.assess() ordenaba mal las decisiones 'deny' (colisionaban con
'auto_approve'), y ni tools.AgentToolRegistry.apply_patch ni
agent_actions.ActionExecutor._execute_apply_patch cortaban un patch denegado
cuando approved=True. Resultado: el perfil read_only/plan_safe NO bloqueaba
escrituras. Estas pruebas fijan el contrato 'deny = hard-block'.
"""

from __future__ import annotations

from pathlib import Path

from nexo.activity import ActivityLogger
from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.commands.base import CommandContext
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.inventory import ProjectInventory
from nexo.modes import DEFAULT_MODE
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.risk_policy import RiskClass, RiskDecision
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry, _safe_auto_patch_allowed
from nexo.validator import ResponseValidator

ORIGINAL = "print('hola')\n"


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    (root / "example.py").write_text(ORIGINAL, encoding="utf-8")
    return root


def _command_context(root: Path, pending: PendingPatch) -> CommandContext:
    context = ProjectContextManager(root, ".chatbot_data")
    inventory = ProjectInventory(
        project_context=context,
        index_file=context.profile.index_file,
        max_file_chars=8000,
    )
    inventory.refresh()
    return CommandContext(
        project_context=context,
        inventory=inventory,
        activity_logger=ActivityLogger(context.profile.log_file),
        shell_runner=SafeShellRunner(context.profile.root_path, timeout_seconds=20),
        patcher=RepoPatcher(context, risk_profile="read_only"),
        current_mode=DEFAULT_MODE,
        last_task_state=None,
        pending_action=None,
        pending_patch=pending,
        max_file_read_chars=4000,
        max_command_output_chars=2000,
    )


def test_assess_deny_dominates_mixed_changes(tmp_path: Path) -> None:
    # El bug original: mezclar un cambio denegado con uno mas laxo hacia que
    # assess() devolviera el laxo. La politica mas estricta (deny) debe ganar.
    root = _workspace(tmp_path)
    context = ProjectContextManager(root, ".chatbot_data")
    patcher = RepoPatcher(context, risk_profile="read_only")
    pending = PendingPatch(
        changes=(
            ProposedFileChange(path="nuevo.py", content="x = 1\n", operation="create"),
            ProposedFileChange(path="example.py", content="print('mod')\n"),
        )
    )
    decision = patcher.assess(pending)
    assert decision.confirmation_policy == "deny"


def test_safe_auto_patch_allowed_rejects_deny() -> None:
    decision = RiskDecision(risk_class=RiskClass.FILE_WRITE, confirmation_policy="deny")
    pending = PendingPatch(changes=(ProposedFileChange(path="x.py", content="x = 1\n"),))
    assert _safe_auto_patch_allowed(pending, decision) is False


def test_action_executor_blocks_denied_patch_even_when_approved(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    context = ProjectContextManager(root, ".chatbot_data")
    patcher = RepoPatcher(context, risk_profile="read_only")
    executor = ActionExecutor(project_context=context, patcher=patcher)
    action = AgentAction(
        action_type="apply_patch",
        args={"approved": True, "changes": [{"path": "example.py", "content": "print('hackeado')\n"}]},
    )
    result = executor.execute(action)
    assert result.action.status == "blocked"
    assert result.blocked_reason == "policy_denied"
    # El archivo NO fue modificado pese a approved=True.
    assert (root / "example.py").read_text(encoding="utf-8") == ORIGINAL


def test_tool_registry_blocks_denied_patch_even_when_approved(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    context = ProjectContextManager(root, ".chatbot_data")
    inventory = ProjectInventory(
        project_context=context,
        index_file=context.profile.index_file,
        max_file_chars=8000,
    )
    inventory.refresh()
    patcher = RepoPatcher(context, risk_profile="read_only")
    shell_runner = SafeShellRunner(context.profile.root_path, timeout_seconds=20)
    validator = ResponseValidator(project_context=context, inventory=inventory, patcher=patcher)
    verifier = PostPatchVerifier(
        inventory=inventory,
        validator=validator,
        shell_runner=shell_runner,
        activity_logger=ActivityLogger(context.profile.log_file),
    )
    registry = AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=patcher,
        shell_runner=shell_runner,
        verifier=verifier,
    )
    pending = PendingPatch(changes=(ProposedFileChange(path="example.py", content="print('hackeado')\n"),))
    result = registry.apply_patch(pending, approved=True)
    assert result.status == "blocked"
    assert result.blocked_reason == "policy_denied"
    assert (root / "example.py").read_text(encoding="utf-8") == ORIGINAL


def test_builtin_apply_blocks_denied_pending_patch(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    pending = PendingPatch(changes=(ProposedFileChange(path="example.py", content="print('hackeado')\n"),))
    context = _command_context(root, pending)

    result = BuiltinCommandPlugin()._apply_pending_patch(
        context, confirmation_token=pending.confirmation_token or "example.py"
    )

    assert result.handled is True
    assert "bloqueado" in (result.user_message or "").lower()
    assert (root / "example.py").read_text(encoding="utf-8") == ORIGINAL
