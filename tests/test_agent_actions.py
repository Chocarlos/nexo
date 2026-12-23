from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.agent_actions import ActionExecutor, AgentAction, AgentActionParser
from nexo.approval_grants import ApprovalGrant
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import PendingAction, SafeShellRunner, ShellExecutionResult
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry
from tests.py310_compat import enter_context


class FakeShellRunner:
    def __init__(
        self,
        *,
        requires_confirmation: bool = False,
        returncode: int = 0,
        stdout: str = "ok",
        stderr: str = "",
        untrusted_without_real_isolation: bool = False,
    ) -> None:
        self.requires_confirmation = requires_confirmation
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self._untrusted_without_real_isolation = untrusted_without_real_isolation
        self.prepared_commands: list[str] = []
        self.executed = False

    def untrusted_without_real_isolation(self) -> bool:
        return self._untrusted_without_real_isolation

    def prepare_command(self, command: str) -> PendingAction:
        self.prepared_commands.append(command)
        return PendingAction(
            description="fake",
            argv=["git", "status"],
            cwd=".",
            requires_confirmation=self.requires_confirmation,
            risk_class="READ_ONLY" if not self.requires_confirmation else "WRITE",
            confirmation_policy="" if not self.requires_confirmation else "confirm",
            confirmation_token="" if not self.requires_confirmation else "CONFIRM",
        )

    def execute(self, action: PendingAction) -> ShellExecutionResult:
        self.executed = True
        return ShellExecutionResult(
            command_text=" ".join(action.argv),
            stdout=self.stdout,
            stderr=self.stderr,
            returncode=self.returncode,
        )


class AgentActionTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"agent-actions-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "sample.py").write_text("print('ok')\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_agent_action_parse_json_fenced(self) -> None:
        actions = AgentActionParser().parse(
            """```json
{"actions": [{"action_type": "read_file", "args": {"path": "sample.py"}}]}
```"""
        )

        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].action_type, "read_file")
        self.assertEqual(actions[0].args["path"], "sample.py")

    def test_unknown_action_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            AgentActionParser().parse('{"action_type": "delete_everything"}')

    def test_read_file_action_uses_project_context(self) -> None:
        executor = ActionExecutor(project_context=self.context)
        result = executor.execute(AgentAction(action_type="read_file", args={"path": "sample.py"}))

        self.assertTrue(result.completed)
        self.assertIn("print('ok')", result.action.result["content"])
        self.assertIn(str(self.context.profile.root_path), result.action.result["path"])

    def test_run_safe_command_uses_shell_runner(self) -> None:
        fake_shell = FakeShellRunner()
        executor = ActionExecutor(project_context=self.context, shell_runner=fake_shell)  # type: ignore[arg-type]

        result = executor.execute(AgentAction(action_type="run_safe_command", args={"command": "git status"}))

        self.assertTrue(result.completed)
        self.assertEqual(fake_shell.prepared_commands, ["git status"])
        self.assertTrue(fake_shell.executed)
        self.assertEqual(result.action.result["returncode"], 0)

    def test_nonzero_safe_command_is_failed_and_invalid_evidence(self) -> None:
        ledger = ToolEvidenceLedger.for_data_dir(self.context.profile.data_dir)
        fake_shell = FakeShellRunner(returncode=1, stdout="useful stdout", stderr="useful stderr")
        executor = ActionExecutor(
            project_context=self.context,
            shell_runner=fake_shell,  # type: ignore[arg-type]
            tool_evidence_ledger=ledger,
        )

        result = executor.execute(
            AgentAction(action_type="run_safe_command", args={"command": "git status"}),
            job_id="job-failed-command",
        )

        self.assertEqual(result.action.status, "failed")
        self.assertEqual(result.action.result["outcome"], "fail")
        self.assertEqual(result.action.result["stdout"], "useful stdout")
        self.assertEqual(result.action.result["stderr"], "useful stderr")
        evidence = ledger.recent(job_id="job-failed-command")[-1]
        self.assertFalse(evidence.ok)
        self.assertEqual(evidence.status, "failed")
        self.assertEqual(evidence.outcome, "fail")
        self.assertIn("useful stdout", evidence.output_excerpt)
        self.assertIn("useful stderr", evidence.output_excerpt)

    def test_ledger_rejects_completed_status_for_nonzero_returncode(self) -> None:
        ledger = ToolEvidenceLedger.for_data_dir(self.context.profile.data_dir)

        evidence = ledger.record_tool_result(
            tool_name="run_safe_command",
            action_type="run_safe_command",
            status="completed",
            ok=True,
            artifacts={"command": "git status", "returncode": 1},
            output="useful output",
            job_id="job-ledger",
        )

        self.assertEqual(evidence.status, "failed")
        self.assertFalse(evidence.ok)
        self.assertFalse(evidence.authorizes_operational_claim)

    def test_nonzero_automatic_command_is_failed_and_keeps_output(self) -> None:
        store = ConversationScopeStore(self.root / "automatic-scope")
        scope = store.create("runtime-automatic").with_primary_working_directory(self.root)
        scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
        store.save(scope)
        resolver = FilesystemScopeResolver(self.context, scope)
        service = MagicMock()
        service.run_command.return_value = SimpleNamespace(
            ok=False,
            status="failed",
            command="git status",
            output="useful stdout\nuseful stderr",
            returncode=1,
            requires_approval=False,
            artifacts={},
        )
        ledger = ToolEvidenceLedger.for_data_dir(self.context.profile.data_dir)
        executor = ActionExecutor(
            project_context=self.context,
            shell_runner=FakeShellRunner(),
            permission_scope_resolver=resolver,
            run_command_service=service,
            tool_evidence_ledger=ledger,
        )

        result = executor.execute(
            AgentAction(action_type="run_safe_command", args={"command": "git status"}),
            job_id="job-automatic-failed",
        )

        self.assertEqual(result.action.status, "failed")
        self.assertEqual(result.action.result["execution_status"], "failed")
        self.assertEqual(result.action.result["outcome"], "fail")
        self.assertIn("useful stdout", result.action.result["stdout"])
        evidence = ledger.recent(job_id="job-automatic-failed")[-1]
        self.assertFalse(evidence.ok)
        self.assertEqual(evidence.status, "failed")
        service.run_command.assert_called_once_with("git status", approved=False)

    def test_reporting_claims_require_evidence_and_valid_claims_continue(self) -> None:
        ledger = ToolEvidenceLedger.for_data_dir(self.context.profile.data_dir)
        executor = ActionExecutor(project_context=self.context, tool_evidence_ledger=ledger)

        blocked = executor.execute(
            AgentAction(action_type="final_report", args={"body": "He leido README.md."}),
            job_id="job-report",
        )
        self.assertEqual(blocked.action.status, "blocked")
        self.assertNotIn("He leido README.md.", blocked.action.result["report"])

        read = executor.execute(
            AgentAction(action_type="read_file", args={"path": "sample.py"}),
            job_id="job-report",
        )
        self.assertTrue(read.completed)
        allowed = executor.execute(
            AgentAction(action_type="final_report", args={"body": "He leido sample.py."}),
            job_id="job-report",
        )
        self.assertEqual(allowed.action.status, "completed")
        self.assertEqual(allowed.action.result["report"], "He leido sample.py.")

        close_blocked = executor.execute(
            AgentAction(action_type="close_job", args={"final_result": "He modificado chatbot/core.py."}),
            job_id="job-report",
        )
        self.assertEqual(close_blocked.action.status, "blocked")
        self.assertNotIn("He modificado chatbot/core.py.", close_blocked.action.result["final_result"])

        ledger.record_tool_result(
            tool_name="run_tests",
            action_type="run_tests",
            status="completed",
            ok=True,
            outcome="pass",
            artifacts={"returncode": 0},
            job_id="job-report",
        )
        close_allowed = executor.execute(
            AgentAction(action_type="close_job", args={"final_result": "He ejecutado tests; tests pasaron."}),
            job_id="job-report",
        )
        self.assertEqual(close_allowed.action.status, "completed")
        self.assertEqual(close_allowed.action.result["final_result"], "He ejecutado tests; tests pasaron.")

    def test_sensitive_action_requires_approval(self) -> None:
        fake_shell = FakeShellRunner(requires_confirmation=True)
        executor = ActionExecutor(project_context=self.context, shell_runner=fake_shell)  # type: ignore[arg-type]

        result = executor.execute(AgentAction(action_type="run_safe_command", args={"command": "python sample.py"}))

        self.assertTrue(result.requires_approval)
        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertIsNotNone(result.pending_action)
        self.assertFalse(fake_shell.executed)

    def test_real_shell_runner_blocks_dangerous_command_action(self) -> None:
        executor = ActionExecutor(
            project_context=self.context,
            shell_runner=SafeShellRunner(self.context.profile.root_path, timeout_seconds=5),
        )

        result = executor.execute(AgentAction(action_type="run_safe_command", args={"command": "git status && whoami"}))

        self.assertEqual(result.action.status, "failed")
        self.assertIn("operadores de shell", result.blocked_reason)

    def test_handler_exception_redacts_error_surfaces(self) -> None:
        secret = "sk-abcdefghijklmnop1234567890"
        executor = ActionExecutor(project_context=self.context)
        executor._execute_read_file = MagicMock(side_effect=RuntimeError(f"api_key={secret}"))  # type: ignore[method-assign]

        result = executor.execute(AgentAction(action_type="read_file", args={"path": "sample.py"}))

        self.assertEqual(result.action.status, "failed")
        self.assertIn("api_key=[REDACTED]", result.blocked_reason)
        self.assertNotIn(secret, result.blocked_reason)
        self.assertNotIn(secret, result.message)
        self.assertNotIn(secret, result.action.result["error"])

    def test_clone_for_workspace_rebuilds_all_workspace_bound_collaborators(self) -> None:
        other = Path(enter_context(self, tempfile.TemporaryDirectory()))
        inventory = MagicMock(max_file_chars=1234, max_index_files=50)
        shell_runner = SafeShellRunner(self.context.profile.root_path, timeout_seconds=5)
        patcher = MagicMock()
        patcher.risk_policy.risk_profile = "safe_auto"
        verifier = MagicMock()
        permission_resolver = MagicMock()
        permission_resolver.conversation_scope = ConversationScopeStore(self.root / "clone-scopes").create("clone")
        executor = ActionExecutor(
            project_context=self.context,
            inventory=inventory,
            shell_runner=shell_runner,
            patcher=patcher,
            verifier=verifier,
            permission_scope_resolver=permission_resolver,
        )

        cloned = executor.clone_for_workspace(other)

        self.assertEqual(cloned.project_context.profile.root_path, other.resolve())
        self.assertIsNotNone(cloned.inventory)
        self.assertIsNotNone(cloned.shell_runner)
        self.assertIsNotNone(cloned.patcher)
        self.assertIsNotNone(cloned.verifier)
        self.assertIsNotNone(cloned.permission_scope_resolver)
        self.assertIsNotNone(cloned.run_command_service)

    def _filesystem_executor(self, mode: PermissionMode) -> tuple[ActionExecutor, ConversationScopeStore]:
        store = ConversationScopeStore(self.root / "scope-data")
        scope = store.create(f"runtime-{mode.value}").with_primary_working_directory(self.root)
        scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
        store.save(scope)
        resolver = FilesystemScopeResolver(self.context, scope)
        registry = AgentToolRegistry(
            project_context=self.context,
            inventory=MagicMock(),
            patcher=MagicMock(),
            shell_runner=SafeShellRunner(self.root, timeout_seconds=5),
            filesystem_scope_resolver=resolver,
            conversation_scope_store=store,
        )
        return (
            ActionExecutor(
                project_context=self.context,
                permission_scope_resolver=resolver,
                tool_registry=registry,
            ),
            store,
        )

    def test_runtime_filesystem_action_requires_bound_grant_in_ask_mode(self) -> None:
        executor, _ = self._filesystem_executor(PermissionMode.ASK)
        action = AgentAction(
            action_type="write_file",
            args={"path": "runtime.txt", "content": "runtime-ok\n", "approved": True},
            risk_class="READ_ONLY",
            requires_confirmation=True,
        )

        pending = executor.execute(action, job_id="job-runtime")

        self.assertEqual(action.risk_class, "FILE_WRITE")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(pending.action.status, "awaiting_approval")
        self.assertFalse((self.root / "runtime.txt").exists())
        metadata = pending.action.result or {}
        grant = ApprovalGrant.create(
            job_id="job-runtime",
            action_id=action.action_id,
            action_type=action.action_type,
            args={"path": "runtime.txt", "content": "runtime-ok\n"},
            risk_class=str(metadata["risk_class"]),
            confirmation_policy=str(metadata["confirmation_policy"]),
        )

        completed = executor.execute(
            action,
            job_id="job-runtime",
            approval_grant=grant.to_dict(),
        )

        self.assertTrue(completed.completed)
        self.assertEqual((self.root / "runtime.txt").read_text(encoding="utf-8"), "runtime-ok\n")

    def test_runtime_filesystem_action_obeys_automatic_bypass(self) -> None:
        executor, _ = self._filesystem_executor(PermissionMode.AUTOMATIC)
        action = AgentAction(
            action_type="write_file",
            args={"path": "automatic.txt", "content": "automatic-ok\n"},
            requires_confirmation=True,
        )

        result = executor.execute(action, job_id="job-automatic")

        self.assertTrue(result.completed)
        self.assertTrue(action.requires_confirmation)
        self.assertEqual((self.root / "automatic.txt").read_text(encoding="utf-8"), "automatic-ok\n")

    def test_runtime_delete_derives_strict_risk_server_side(self) -> None:
        target = self.root / "delete-me.txt"
        target.write_text("temporary", encoding="utf-8")
        executor, _ = self._filesystem_executor(PermissionMode.ACCEPT_EDITS)
        action = AgentAction(action_type="delete_path", args={"path": str(target)}, risk_class="READ_ONLY")

        pending = executor.execute(action, job_id="job-delete")

        metadata = pending.action.result or {}
        self.assertEqual(action.risk_class, "FILE_DELETE")
        self.assertEqual(metadata["confirmation_policy"], "confirm_strict")
        self.assertTrue(str(metadata["confirmation_token"]).startswith("delete_path "))
        self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
