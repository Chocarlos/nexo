"""Extended tests for chatbot/agent_actions.py targeting previously-uncovered lines."""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.agent_actions import (
    ActionExecutor,
    AgentAction,
    AgentActionParser,
    _compatible_patch_changes,
    load_json_payload,
)
from nexo.approval_grants import ApprovalGrant
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.project_context import ProjectContextManager
from nexo.risk_policy import RiskClass, RiskDecision
from nexo.shell_runner import PendingAction, ShellExecutionResult
from nexo.workspace_locks import WorkspaceLockManager

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _valid_action_type() -> str:
    """Return a stable valid action type."""
    return "read_file"


def _make_tmp_workspace() -> Path:
    root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"ext-{uuid4().hex}"
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(parents=True, exist_ok=True)
    (root / "sample.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "other.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _make_executor(root: Path, **kwargs) -> ActionExecutor:
    ctx = ProjectContextManager(root, ".chatbot_data")
    return ActionExecutor(project_context=ctx, **kwargs)


def _make_pending_patch(path: str = "sample.py", content: str = "new\n") -> PendingPatch:
    change = ProposedFileChange(path=path, content=content)
    return PendingPatch(changes=(change,))


def _approval_grant_for(
    action: AgentAction,
    *,
    job_id: str = "job-test",
    risk_class: str = "FILE_WRITE",
    confirmation_policy: str = "confirm",
    confirmation_token: str = "",
) -> dict[str, object]:
    return ApprovalGrant.create(
        job_id=job_id,
        action_id=action.action_id,
        action_type=action.action_type,
        args=action.args,
        risk_class=risk_class,
        confirmation_policy=confirmation_policy,
        confirmation_token=confirmation_token,
    ).to_dict()


class _FakeShellRunner:
    def __init__(self) -> None:
        self.shell_executed = False

    def prepare_command(self, command: str) -> PendingAction:
        return PendingAction(
            description=command,
            argv=["python", "--version"],
            cwd=".",
            requires_confirmation=True,
            confirmation_policy="confirm",
        )

    def prepare_internal_test_action(self) -> PendingAction:
        return PendingAction(
            description="tests",
            argv=["python", "-m", "pytest", "-q"],
            cwd=".",
            requires_confirmation=True,
            confirmation_policy="confirm",
        )

    def execute(self, action: PendingAction) -> ShellExecutionResult:
        self.shell_executed = True
        return ShellExecutionResult(" ".join(action.argv), "ok", "", 0)


# ---------------------------------------------------------------------------
# AgentAction.__post_init__ error paths (lines 43, 45)
# ---------------------------------------------------------------------------


class TestAgentActionPostInit(unittest.TestCase):
    def test_invalid_action_type_raises_value_error(self) -> None:
        """Line 43: unknown action_type raises ValueError."""
        with self.assertRaises(ValueError) as cm:
            AgentAction(action_type="totally_unknown_xyz")
        self.assertIn("desconocida", str(cm.exception))

    def test_invalid_status_raises_value_error(self) -> None:
        """Line 45: invalid status raises ValueError."""
        with self.assertRaises(ValueError) as cm:
            AgentAction(action_type="read_file", status="not_a_real_status")
        self.assertIn("invalido", str(cm.exception))


# ---------------------------------------------------------------------------
# AgentAction.with_status (line 49)
# ---------------------------------------------------------------------------


class TestAgentActionWithStatus(unittest.TestCase):
    def test_with_status_invalid_raises_value_error(self) -> None:
        """Line 49: with_status raises ValueError for unknown status."""
        action = AgentAction(action_type="read_file")
        with self.assertRaises(ValueError) as cm:
            action.with_status("not_valid_status")
        self.assertIn("invalido", str(cm.exception))

    def test_with_status_valid_returns_new_action(self) -> None:
        action = AgentAction(action_type="read_file")
        updated = action.with_status("completed", result={"ok": True})
        self.assertEqual(updated.status, "completed")
        self.assertEqual(updated.result, {"ok": True})
        # original is unchanged (frozen dataclass)
        self.assertEqual(action.status, "pending")


# ---------------------------------------------------------------------------
# AgentActionParser.parse branches (lines 100, 106, 112, 114)
# ---------------------------------------------------------------------------


class TestAgentActionParserParse(unittest.TestCase):
    def test_parse_dict_with_actions_key(self) -> None:
        """Line 100: payload dict that has 'actions' key unpacks it."""
        text = json.dumps({"actions": [{"action_type": "read_file", "args": {"path": "f.py"}}]})
        actions = AgentActionParser().parse(text)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].action_type, "read_file")

    def test_parse_raw_dict_becomes_list(self) -> None:
        """Line 103-104: a raw dict (no 'actions' key) is wrapped in a list."""
        text = json.dumps({"action_type": "read_file", "args": {"path": "f.py"}})
        actions = AgentActionParser().parse(text)
        self.assertEqual(len(actions), 1)

    def test_parse_not_list_raises_value_error(self) -> None:
        """Line 106: non-list/non-dict raises ValueError."""
        text = json.dumps("just_a_string")
        with self.assertRaises(ValueError) as cm:
            AgentActionParser().parse(text)
        self.assertIn("lista JSON", str(cm.exception))

    def test_parse_integer_raises_value_error(self) -> None:
        """Line 106: integer top-level also raises ValueError."""
        text = json.dumps(42)
        with self.assertRaises(ValueError):
            AgentActionParser().parse(text)

    def test_parse_one_missing_action_type_raises_value_error(self) -> None:
        """Line 114: missing action_type raises ValueError."""
        text = json.dumps([{"args": {}}])
        with self.assertRaises(ValueError) as cm:
            AgentActionParser().parse(text)
        self.assertIn("action_type", str(cm.exception))

    def test_parse_one_non_dict_item_raises_value_error(self) -> None:
        """Line 112: each item must be a dict."""
        text = json.dumps(["not_a_dict"])
        with self.assertRaises(ValueError) as cm:
            AgentActionParser().parse(text)
        self.assertIn("objeto JSON", str(cm.exception))

    def test_read_file_with_paths_is_normalized_to_read_many_files(self) -> None:
        text = json.dumps({"action_type": "read_file", "args": {"paths": ["a.py", "b.py"]}})

        actions = AgentActionParser().parse(text)

        self.assertEqual(actions[0].action_type, "read_many_files")
        self.assertEqual(actions[0].args["paths"], ["a.py", "b.py"])

    def test_patch_actions_default_to_file_write_risk(self) -> None:
        text = json.dumps(
            {
                "action_type": "apply_patch",
                "args": {"changes": [{"path": "app.py", "content": "print(1)"}]},
            }
        )

        actions = AgentActionParser().parse(text)

        self.assertEqual(actions[0].risk_class, "FILE_WRITE")


# ---------------------------------------------------------------------------
# ActionExecutor.execute – unknown action_type hits blocked path (lines 152-153)
# ---------------------------------------------------------------------------


class TestActionExecutorUnknownAction(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _make_tmp_workspace()
        self.executor = _make_executor(self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_unknown_action_type_returns_blocked(self) -> None:
        """Lines 152-153: executor returns blocked for unknown action_type.

        We create an action with a valid type but then patch the executor
        so no handler exists for it, simulating the 'unknown action' branch.
        """
        action = AgentAction(action_type="read_file")
        # Set instance attribute to None so getattr returns None, triggering 'unknown' branch
        self.executor._execute_read_file = None  # type: ignore[method-assign]
        try:
            result = self.executor.execute(action)
            self.assertEqual(result.action.status, "blocked")
            self.assertEqual(result.action.result, {"error": "unknown_action"})
            self.assertIn("desconocida", result.message)
        finally:
            del self.executor._execute_read_file  # type: ignore[attr-defined]


class TestStrictApprovedValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _make_tmp_workspace()
        self.shell = _FakeShellRunner()
        self.executor = _make_executor(self.root, shell_runner=self.shell)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_run_safe_command_ignores_model_supplied_approved_before_execution(self) -> None:
        action = AgentAction(action_type="run_safe_command", args={"command": "python --version", "approved": "false"})

        result = self.executor.execute(action)

        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertEqual(result.action.result["reason"], "approval_grant_missing")
        self.assertFalse(self.shell.shell_executed)

    def test_run_tests_ignores_model_supplied_approved_before_execution(self) -> None:
        action = AgentAction(action_type="run_tests", args={"approved": "true"})

        result = self.executor.execute(action)

        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertEqual(result.action.result["reason"], "approval_grant_missing")
        self.assertFalse(self.shell.shell_executed)

    def test_requires_confirmation_from_dict_rejects_non_boolean(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires_confirmation debe ser booleano"):
            AgentAction.from_dict({"action_type": "read_file", "requires_confirmation": 1})

    def test_from_dict_rejects_non_dict_args(self) -> None:
        with self.assertRaisesRegex(ValueError, "args debe ser un objeto"):
            AgentAction.from_dict({"action_type": "read_file", "args": ["path"]})

    def test_from_dict_rejects_unknown_risk_class(self) -> None:
        with self.assertRaisesRegex(ValueError, "risk_class invalido"):
            AgentAction.from_dict({"action_type": "read_file", "risk_class": "low"})

    def test_from_dict_migrates_legacy_confirm_risk_without_approval(self) -> None:
        action = AgentAction.from_dict(
            {
                "action_type": "apply_patch",
                "risk_class": "CONFIRM",
                "args": {"approved": True, "changes": [{"path": "x.py", "content": "x"}]},
            }
        )

        self.assertEqual(action.risk_class, "FILE_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm")
        self.assertNotIn("approved", action.args)

    def test_from_dict_migrates_legacy_confirm_strict_risk_without_approval(self) -> None:
        action = AgentAction.from_dict(
            {
                "action_type": "run_safe_command",
                "risk_class": "CONFIRM_STRICT",
                "args": {"command": "pip install pkg", "confirmation_token": "pip install"},
            }
        )

        self.assertEqual(action.risk_class, "SHELL_SAFE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertNotIn("confirmation_token", action.args)


# ---------------------------------------------------------------------------
# _execute_read_many_files (lines 171-187)
# ---------------------------------------------------------------------------


class TestExecuteReadManyFiles(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _make_tmp_workspace()
        self.executor = _make_executor(self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_read_many_files_multiple_paths(self) -> None:
        """Lines 171-187: reads multiple files and returns combined content."""
        action = AgentAction(
            action_type="read_many_files",
            args={"paths": ["sample.py", "other.py"]},
        )
        result = self.executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertIn("sample.py", result.action.result["content"])
        self.assertIn("other.py", result.action.result["content"])
        self.assertEqual(len(result.action.result["paths"]), 2)

    def test_read_many_files_empty_paths_raises(self) -> None:
        """Lines 172-173: empty paths list raises ValueError (caught as failed)."""
        action = AgentAction(
            action_type="read_many_files",
            args={"paths": []},
        )
        result = self.executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_read_many_files_non_list_paths_raises(self) -> None:
        """Lines 172-173: non-list paths raises ValueError (caught as failed)."""
        action = AgentAction(
            action_type="read_many_files",
            args={"paths": "sample.py"},
        )
        result = self.executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_read_many_files_rejects_too_many_paths(self) -> None:
        action = AgentAction(
            action_type="read_many_files",
            args={"paths": [f"f{i}.py" for i in range(21)]},
        )

        result = self.executor.execute(action)

        self.assertEqual(result.action.status, "failed")
        self.assertIn("maximo 20", result.blocked_reason)

    def test_read_many_files_clamps_model_supplied_max_chars(self) -> None:
        ctx = MagicMock()
        ctx.read_text_file.return_value = (Path("a.py"), "content")
        executor = ActionExecutor(project_context=ctx, max_read_chars=123)
        action = AgentAction(
            action_type="read_many_files",
            args={"paths": ["a.py"], "max_chars": 999999999},
        )

        executor.execute(action)

        ctx.read_text_file.assert_called_once_with("a.py", max_chars=123)

    def test_read_many_files_applies_aggregate_limit(self) -> None:
        ctx = MagicMock()
        ctx.read_text_file.side_effect = [
            (Path("a.py"), "a" * 80),
            (Path("b.py"), "b" * 80),
        ]
        executor = ActionExecutor(project_context=ctx, max_read_chars=100)
        action = AgentAction(action_type="read_many_files", args={"paths": ["a.py", "b.py"]})

        result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")
        self.assertLessEqual(len(result.action.result["content"]), 130)
        self.assertIn("truncada", result.action.result["content"])

    def test_read_many_files_mock_project_context(self) -> None:
        """Lines 177, 181-182, 187: mocked project_context.read_text_file."""
        ctx = MagicMock()
        ctx.read_text_file.side_effect = [
            (Path("a.py"), "content_a"),
            (Path("b.py"), "content_b"),
        ]
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(
            action_type="read_many_files",
            args={"paths": ["a.py", "b.py"]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(ctx.read_text_file.call_count, 2)
        self.assertIn("content_a", result.action.result["content"])


class TestCompatiblePatchChanges(unittest.TestCase):
    def test_single_modification_object_is_accepted(self) -> None:
        changes = _compatible_patch_changes({"modifications": {"path": "sample.py", "content": "print('ok')\n"}})

        self.assertEqual(changes[0]["path"], "sample.py")
        self.assertEqual(changes[0]["content"], "print('ok')\n")
        self.assertEqual(changes[0]["operation"], "replace")

    def test_modifications_list_rejects_non_object_items(self) -> None:
        with self.assertRaisesRegex(ValueError, "cada item de modifications"):
            _compatible_patch_changes({"modifications": ["bad"]})


# ---------------------------------------------------------------------------
# _execute_list_dir (lines 190-196)
# ---------------------------------------------------------------------------


class TestExecuteListDir(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _make_tmp_workspace()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_list_dir_mock_project_context(self) -> None:
        """Lines 190-196: mocked list_entries."""
        ctx = MagicMock()
        ctx.list_entries.return_value = (Path("some/dir"), ["file1.py", "file2.py"])
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="list_dir", args={"path": "some/dir"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertIn("file1.py", result.action.result["entries"])
        ctx.list_entries.assert_called_once_with("some/dir")

    def test_list_dir_no_path(self) -> None:
        """Line 190: empty path becomes None."""
        ctx = MagicMock()
        ctx.list_entries.return_value = (Path("."), [])
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="list_dir", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        ctx.list_entries.assert_called_once_with(None)


# ---------------------------------------------------------------------------
# _execute_search_repo (lines 199-215, 218)
# ---------------------------------------------------------------------------


class TestExecuteSearchRepo(unittest.TestCase):
    def test_search_repo_no_inventory_raises(self) -> None:
        """Line 200: missing inventory raises ValueError (caught as failed)."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, inventory=None)
        action = AgentAction(action_type="search_repo", args={"query": "something"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")
        self.assertIn("Inventario", result.blocked_reason)

    def test_search_repo_with_mock_inventory_and_engine(self) -> None:
        """Lines 201-215: mocked inventory and RetrievalEngine."""
        ctx = MagicMock()
        inventory = MagicMock()

        mock_package = MagicMock()
        mock_package.selected_paths = ["chatbot/core.py"]
        mock_package.assembled_context = "some context"

        with patch("nexo.agent_actions.RetrievalEngine") as MockEngine:
            MockEngine.return_value.assemble.return_value = mock_package
            executor = ActionExecutor(project_context=ctx, inventory=inventory)
            action = AgentAction(
                action_type="search_repo",
                args={"query": "find something", "mode": "programacion", "max_chunks": 4},
            )
            result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")
        self.assertIn("chatbot/core.py", result.action.result["selected_paths"])
        self.assertEqual(result.action.result["context"], "some context")

    def test_retrieve_context_delegates_to_search_repo(self) -> None:
        """Line 218: retrieve_context delegates to _execute_search_repo."""
        ctx = MagicMock()
        inventory = MagicMock()
        mock_package = MagicMock()
        mock_package.selected_paths = []
        mock_package.assembled_context = ""

        with patch("nexo.agent_actions.RetrievalEngine") as MockEngine:
            MockEngine.return_value.assemble.return_value = mock_package
            executor = ActionExecutor(project_context=ctx, inventory=inventory)
            action = AgentAction(action_type="retrieve_context", args={"query": "hello"})
            result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")


# ---------------------------------------------------------------------------
# _execute_inspect_inventory (lines 221-225, 228)
# ---------------------------------------------------------------------------


class TestExecuteInspectInventory(unittest.TestCase):
    def test_inspect_inventory_no_inventory_raises(self) -> None:
        """Line 222: missing inventory raises ValueError."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, inventory=None)
        action = AgentAction(action_type="inspect_project", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_inspect_inventory_with_mock_inventory(self) -> None:
        """Lines 223-225: mocked inventory.build_inventory_report."""
        ctx = MagicMock()
        inventory = MagicMock()
        inventory.build_inventory_report.return_value = "Report content here"
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(action_type="inspect_project", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertIn("Report", result.action.result["report"])


# ---------------------------------------------------------------------------
# _execute_refresh_inventory (lines 231-241)
# ---------------------------------------------------------------------------


class TestExecuteRefreshInventory(unittest.TestCase):
    def test_refresh_inventory_no_inventory_raises(self) -> None:
        """Line 232: missing inventory raises ValueError."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, inventory=None)
        action = AgentAction(action_type="refresh_inventory", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_refresh_inventory_with_mock(self) -> None:
        """Lines 233-241: mocked inventory.refresh returns snapshot."""
        ctx = MagicMock()
        inventory = MagicMock()
        snapshot = MagicMock()
        snapshot.files = ["f1.py", "f2.py"]
        inventory.refresh.return_value = snapshot
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(
            action_type="refresh_inventory",
            args={"force": True, "paths": ["chatbot/core.py"]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["files"], 2)
        inventory.refresh.assert_called_once_with(force=True, paths=("chatbot/core.py",))

    def test_refresh_inventory_no_args(self) -> None:
        """Lines 234-236: defaults for force and paths."""
        ctx = MagicMock()
        inventory = MagicMock()
        snapshot = MagicMock()
        snapshot.files = []
        inventory.refresh.return_value = snapshot
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(action_type="refresh_inventory", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        inventory.refresh.assert_called_once_with(force=False, paths=())


# ---------------------------------------------------------------------------
# _execute_run_safe_command – requires_confirmation path (lines 248-263)
# ---------------------------------------------------------------------------


class TestExecuteRunSafeCommandConfirmation(unittest.TestCase):
    def test_requires_confirmation_returns_awaiting_approval(self) -> None:
        """Lines 248-263: pending action with requires_confirmation=True."""
        ctx = MagicMock()
        pending = PendingAction(
            description="risky",
            argv=["rm", "-rf", "/"],
            cwd=".",
            requires_confirmation=True,
            risk_class="WRITE",
            confirmation_policy="confirm",
            confirmation_token="CONFIRM_XYZ",
        )
        shell_runner = MagicMock()
        shell_runner.prepare_command.return_value = pending
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_safe_command", args={"command": "rm -rf /"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertTrue(result.requires_approval)
        self.assertIsNotNone(result.pending_action)
        self.assertEqual(result.action.result["risk_class"], "WRITE")
        self.assertEqual(result.action.result["confirmation_token"], "CONFIRM_XYZ")

    def test_run_read_only_command_delegates(self) -> None:
        """Line 277: run_read_only_command delegates to run_safe_command."""
        ctx = MagicMock()
        pending = PendingAction(
            description="safe",
            argv=["git", "status"],
            cwd=".",
            requires_confirmation=False,
            risk_class="READ_ONLY",
            confirmation_policy="",
            confirmation_token="",
        )
        result_mock = ShellExecutionResult(command_text="git status", stdout="ok", stderr="", returncode=0)
        shell_runner = MagicMock()
        shell_runner.prepare_command.return_value = pending
        shell_runner.execute.return_value = result_mock
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_read_only_command", args={"command": "git status"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")

    def test_run_safe_command_confirm_strict_requires_token_even_when_approved(self) -> None:
        ctx = MagicMock()
        pending = PendingAction(
            description="strict",
            argv=["pip", "install", "pkg"],
            cwd=".",
            requires_confirmation=False,
            risk_class="SHELL_BUILD_TOOL",
            confirmation_policy="confirm_strict",
            confirmation_token="pip install",
        )
        shell_runner = MagicMock()
        shell_runner.prepare_command.return_value = pending
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_safe_command", args={"command": "pip install pkg", "approved": True})

        result = executor.execute(action)

        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertEqual(result.action.result["reason"], "approval_grant_missing")
        shell_runner.execute.assert_not_called()


# ---------------------------------------------------------------------------
# _execute_apply_patch (lines 301-322)
# ---------------------------------------------------------------------------


class TestExecuteApplyPatch(unittest.TestCase):
    def test_apply_patch_without_approved_returns_awaiting(self) -> None:
        """Lines 303-309: apply_patch without approved=True returns awaiting_approval."""
        ctx = MagicMock()
        patcher = MagicMock()
        executor = ActionExecutor(project_context=ctx, patcher=patcher)
        action = AgentAction(
            action_type="apply_patch",
            args={"changes": [{"path": "x.py", "content": "new"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertTrue(result.requires_approval)
        self.assertEqual(result.action.result["reason"], "approval_grant_missing")

    def test_apply_patch_approved_without_verifier(self) -> None:
        """apply_patch with a trusted grant and no verifier."""
        ctx = MagicMock()
        patcher = MagicMock()
        apply_result = MagicMock()
        apply_result.applied_paths = ("x.py",)
        patcher.apply.return_value = apply_result
        patcher.extract.return_value = None
        patcher.assess.return_value = RiskDecision(RiskClass.FILE_WRITE, "confirm")
        executor = ActionExecutor(project_context=ctx, patcher=patcher, verifier=None)
        action = AgentAction(
            action_type="apply_patch",
            args={
                "approved": True,
                "changes": [{"path": "x.py", "content": "new content"}],
            },
        )
        grant = _approval_grant_for(action)
        result = executor.execute(action, job_id="job-test", approval_grant=grant)
        self.assertEqual(result.action.status, "completed")
        self.assertIsNone(result.action.result["verification_passed"])
        self.assertIn("x.py", result.action.result["applied_paths"])

    def test_apply_patch_runtime_blocks_without_workspace_fence(self) -> None:
        root = _make_tmp_workspace()
        try:
            ctx = ProjectContextManager(root, ".chatbot_data")
            patcher = MagicMock()
            patcher.assess.return_value = RiskDecision(RiskClass.FILE_WRITE, "confirm")
            workspace_locks = WorkspaceLockManager.for_data_dir(ctx.profile.data_dir)
            executor = ActionExecutor(project_context=ctx, patcher=patcher, workspace_locks=workspace_locks)
            action = AgentAction(
                action_type="apply_patch",
                args={
                    "approved": True,
                    "changes": [{"path": "x.py", "content": "value = 1\n"}],
                },
            )

            grant = _approval_grant_for(action, job_id="job-A")
            result = executor.execute(
                action,
                job_id="job-A",
                workspace_lock_required=True,
                approval_grant=grant,
            )

            self.assertEqual(result.action.status, "blocked")
            self.assertEqual(result.blocked_reason, "workspace_lock_fence_required")
            patcher.apply.assert_not_called()
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_apply_patch_runtime_blocks_when_job_scope_missing(self) -> None:
        root = _make_tmp_workspace()
        try:
            ctx = ProjectContextManager(root, ".chatbot_data")
            patcher = MagicMock()
            patcher.assess.return_value = RiskDecision(RiskClass.FILE_WRITE, "confirm")
            workspace_locks = WorkspaceLockManager.for_data_dir(ctx.profile.data_dir)
            executor = ActionExecutor(project_context=ctx, patcher=patcher, workspace_locks=workspace_locks)
            action = AgentAction(
                action_type="apply_patch",
                args={"approved": True, "changes": [{"path": "x.py", "content": "value = 1\n"}]},
            )

            grant = _approval_grant_for(action)
            result = executor.execute(action, job_id="job-test", workspace_lock_required=True, approval_grant=grant)

            self.assertEqual(result.action.status, "blocked")
            self.assertEqual(result.blocked_reason, "workspace_lock_fence_required")
            patcher.apply.assert_not_called()
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_apply_patch_runtime_allows_current_workspace_fence(self) -> None:
        root = _make_tmp_workspace()
        try:
            ctx = ProjectContextManager(root, ".chatbot_data")
            workspace_locks = WorkspaceLockManager.for_data_dir(ctx.profile.data_dir)
            lock_result = workspace_locks.acquire(job_id="job-A", targets=("x.py",), mode="write").to_dict()
            patcher = MagicMock()
            apply_result = MagicMock()
            apply_result.applied_paths = ("x.py",)
            patcher.apply.return_value = apply_result
            patcher.extract.return_value = None
            patcher.assess.return_value = RiskDecision(RiskClass.FILE_WRITE, "confirm")
            executor = ActionExecutor(project_context=ctx, patcher=patcher, workspace_locks=workspace_locks)
            action = AgentAction(
                action_type="apply_patch",
                args={
                    "approved": True,
                    "changes": [{"path": "x.py", "content": "value = 1\n"}],
                },
            )

            grant = _approval_grant_for(action, job_id="job-A")
            result = executor.execute(
                action,
                job_id="job-A",
                workspace_lock_required=True,
                workspace_lock_result=lock_result,
                approval_grant=grant,
            )

            self.assertEqual(result.action.status, "completed")
            patcher.apply.assert_called_once()
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_apply_patch_approved_with_verifier_passed(self) -> None:
        """Lines 313-315: apply_patch with verifier that passes."""
        ctx = MagicMock()
        patcher = MagicMock()
        apply_result = MagicMock()
        apply_result.applied_paths = ("x.py",)
        patcher.apply.return_value = apply_result
        patcher.extract.return_value = None
        patcher.assess.return_value = RiskDecision(RiskClass.FILE_WRITE, "confirm")
        verifier = MagicMock()
        verification = MagicMock()
        verification.passed = True
        verifier.verify.return_value = verification
        executor = ActionExecutor(project_context=ctx, patcher=patcher, verifier=verifier)
        action = AgentAction(
            action_type="apply_patch",
            args={
                "approved": True,
                "changes": [{"path": "x.py", "content": "new content"}],
            },
        )
        grant = _approval_grant_for(action)
        result = executor.execute(action, job_id="job-test", approval_grant=grant)
        self.assertEqual(result.action.status, "completed")
        self.assertTrue(result.action.result["verification_passed"])

    def test_apply_patch_verifier_failure_is_not_reported_as_success(self) -> None:
        ctx = MagicMock()
        patcher = MagicMock()
        apply_result = MagicMock()
        apply_result.applied_paths = ("x.py",)
        patcher.apply.return_value = apply_result
        patcher.extract.return_value = None
        patcher.assess.return_value = RiskDecision(RiskClass.FILE_WRITE, "confirm")
        patcher.record_apply.return_value = MagicMock(patch_id="patch-1")
        verifier = MagicMock()
        verification = MagicMock()
        verification.passed = False
        verifier.verify.return_value = verification
        executor = ActionExecutor(project_context=ctx, patcher=patcher, verifier=verifier)
        action = AgentAction(
            action_type="apply_patch",
            args={
                "approved": True,
                "changes": [{"path": "x.py", "content": "new content"}],
            },
        )

        grant = _approval_grant_for(action)
        result = executor.execute(action, job_id="job-test", approval_grant=grant)

        self.assertEqual(result.action.status, "failed")
        self.assertFalse(result.action.result["verification_passed"])
        self.assertEqual(result.blocked_reason, "verify_patch_failed")
        self.assertNotEqual(result.message, "Patch aplicado.")
        patcher.mark_record_validation.assert_called_once_with("FAIL")

    def test_apply_patch_no_patcher_raises(self) -> None:
        """Line 302: patcher is None raises ValueError (caught as failed)."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, patcher=None)
        action = AgentAction(
            action_type="apply_patch",
            args={"approved": True, "changes": [{"path": "x.py", "content": "x"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_apply_patch_rejects_python_replace_that_drops_public_symbol(self) -> None:
        root = _make_tmp_workspace()
        try:
            (root / "sample.py").write_text(
                "class OrderLine:\n    pass\n\n\ndef calculate_total():\n    return 1\n",
                encoding="utf-8",
            )
            ctx = ProjectContextManager(root, ".chatbot_data")
            patcher = MagicMock()
            executor = ActionExecutor(project_context=ctx, patcher=patcher)
            action = AgentAction(
                action_type="apply_patch",
                args={"changes": [{"path": "sample.py", "content": "def calculate_total():\n    return 1\n"}]},
            )

            result = executor.execute(action)

            self.assertEqual(result.action.status, "failed")
            self.assertIn("simbolos publicos", result.action.result["error"])
            patcher.assess.assert_not_called()
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_apply_patch_rejects_python_replace_that_drops_public_return(self) -> None:
        root = _make_tmp_workspace()
        try:
            (root / "sample.py").write_text("def build_report():\n    return {}\n", encoding="utf-8")
            ctx = ProjectContextManager(root, ".chatbot_data")
            patcher = MagicMock()
            executor = ActionExecutor(project_context=ctx, patcher=patcher)
            action = AgentAction(
                action_type="apply_patch",
                args={"changes": [{"path": "sample.py", "content": "def build_report():\n    pass\n"}]},
            )

            result = executor.execute(action)

            self.assertEqual(result.action.status, "failed")
            self.assertIn("elimina return", result.action.result["error"])
            patcher.assess.assert_not_called()
        finally:
            shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# _execute_run_tests (lines 325-341)
# ---------------------------------------------------------------------------


class TestExecuteRunTests(unittest.TestCase):
    def test_run_tests_no_shell_runner_raises(self) -> None:
        """Line 326: shell_runner is None raises ValueError (caught as failed)."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, shell_runner=None)
        action = AgentAction(action_type="run_tests", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_run_tests_no_tests_dir(self) -> None:
        """Lines 328-330: shell_runner.prepare_internal_test_action returns None."""
        ctx = MagicMock()
        shell_runner = MagicMock()
        shell_runner.prepare_internal_test_action.return_value = None
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_tests", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["status"], "SKIP")

    def test_run_tests_with_results(self) -> None:
        """Lines 331-341: tests run and return results."""
        ctx = MagicMock()
        pending = PendingAction(
            description="test run",
            argv=["python", "-m", "pytest"],
            cwd=".",
            requires_confirmation=False,
            risk_class="READ_ONLY",
            confirmation_policy="",
            confirmation_token="",
        )
        exec_result = ShellExecutionResult(
            command_text="python -m pytest",
            stdout="passed 5 tests",
            stderr="",
            returncode=0,
        )
        shell_runner = MagicMock()
        shell_runner.prepare_internal_test_action.return_value = pending
        shell_runner.execute.return_value = exec_result
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_tests", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertIn("passed 5 tests", result.action.result["stdout"])
        self.assertEqual(result.action.result["returncode"], 0)

    def test_run_tests_uses_explicit_safe_test_command(self) -> None:
        ctx = MagicMock()
        pending = PendingAction(
            description="sandbox harness",
            argv=["python", "pruebas-nexo/run_checks.py"],
            cwd=".",
            requires_confirmation=False,
            risk_class="SANDBOX",
            confirmation_policy="",
            confirmation_token="",
        )
        exec_result = ShellExecutionResult(
            command_text="python pruebas-nexo/run_checks.py",
            stdout="3 checks",
            stderr="",
            returncode=1,
        )
        shell_runner = MagicMock()
        shell_runner.prepare_test_command.return_value = pending
        shell_runner.execute.return_value = exec_result
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_tests", args={"command": "python pruebas-nexo/run_checks.py"})

        result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["command"], "python pruebas-nexo/run_checks.py")
        self.assertEqual(result.action.result["returncode"], 1)
        self.assertEqual(result.action.result["outcome"], "fail")
        shell_runner.prepare_test_command.assert_called_once_with("python pruebas-nexo/run_checks.py")
        shell_runner.prepare_internal_test_action.assert_not_called()

    def test_run_tests_requires_confirmation_before_shell_execution(self) -> None:
        ctx = MagicMock()
        pending = PendingAction(
            description="test run",
            argv=["python", "-m", "pytest"],
            cwd=".",
            requires_confirmation=True,
            risk_class="SANDBOX",
            confirmation_policy="confirm",
            confirmation_token="",
        )
        shell_runner = MagicMock()
        shell_runner.prepare_internal_test_action.return_value = pending
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_tests", args={})

        result = executor.execute(action)

        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertTrue(result.requires_approval)
        shell_runner.execute.assert_not_called()

    def test_run_tests_confirm_strict_requires_token_even_when_approved(self) -> None:
        ctx = MagicMock()
        pending = PendingAction(
            description="test run",
            argv=["python", "-m", "pytest"],
            cwd=".",
            requires_confirmation=False,
            risk_class="SANDBOX",
            confirmation_policy="confirm_strict",
            confirmation_token="run tests",
        )
        shell_runner = MagicMock()
        shell_runner.prepare_internal_test_action.return_value = pending
        executor = ActionExecutor(project_context=ctx, shell_runner=shell_runner)
        action = AgentAction(action_type="run_tests", args={"approved": True})

        result = executor.execute(action, job_id="job-test")

        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertEqual(result.action.result["reason"], "approval_grant_missing")
        shell_runner.execute.assert_not_called()


# ---------------------------------------------------------------------------
# _execute_expand_dependencies (lines 344-353)
# ---------------------------------------------------------------------------


class TestExecuteExpandDependencies(unittest.TestCase):
    def test_expand_dependencies_no_inventory_raises(self) -> None:
        """Line 345: missing inventory raises ValueError."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, inventory=None)
        action = AgentAction(action_type="expand_dependencies", args={"path": "chatbot/core.py"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_expand_dependencies_with_entry(self) -> None:
        """Lines 346-353: with inventory, returns dependencies list."""
        ctx = MagicMock()
        inventory = MagicMock()
        entry = MagicMock()
        entry.dependencies = ["nexo.utils", "os"]
        snapshot = MagicMock()
        snapshot.by_path.return_value = {"chatbot/core.py": entry}
        inventory.refresh.return_value = snapshot
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(action_type="expand_dependencies", args={"path": "chatbot/core.py"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertIn("nexo.utils", result.action.result["dependencies"])

    def test_expand_dependencies_path_not_in_inventory(self) -> None:
        """Line 348: path not found in inventory returns empty list."""
        ctx = MagicMock()
        inventory = MagicMock()
        snapshot = MagicMock()
        snapshot.by_path.return_value = {}
        inventory.refresh.return_value = snapshot
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(action_type="expand_dependencies", args={"path": "nonexistent.py"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["dependencies"], [])


# ---------------------------------------------------------------------------
# _execute_read_related_tests (lines 356-364)
# ---------------------------------------------------------------------------


class TestExecuteReadRelatedTests(unittest.TestCase):
    def test_read_related_tests_no_inventory_raises(self) -> None:
        """Line 357: missing inventory raises ValueError."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, inventory=None)
        action = AgentAction(action_type="read_related_tests", args={"path": "chatbot/core.py"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_read_related_tests_with_path_filter(self) -> None:
        """Lines 358-363: filters tests by stem."""
        ctx = MagicMock()
        inventory = MagicMock()
        snapshot = MagicMock()
        snapshot.tests = [
            "tests/test_core.py",
            "tests/test_utils.py",
            "tests/test_agent_actions.py",
        ]
        inventory.refresh.return_value = snapshot
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(action_type="read_related_tests", args={"path": "chatbot/core.py"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        paths = result.action.result["paths"]
        # "core" stem should match "test_core.py"
        self.assertTrue(any("core" in p for p in paths))

    def test_read_related_tests_no_path(self) -> None:
        """Lines 359-363: no path filter returns all tests (or first 4)."""
        ctx = MagicMock()
        inventory = MagicMock()
        snapshot = MagicMock()
        snapshot.tests = ["tests/test_a.py", "tests/test_b.py"]
        inventory.refresh.return_value = snapshot
        executor = ActionExecutor(project_context=ctx, inventory=inventory)
        action = AgentAction(action_type="read_related_tests", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(len(result.action.result["paths"]), 2)


# ---------------------------------------------------------------------------
# _execute_capture_observation (lines 367-372)
# ---------------------------------------------------------------------------


class TestExecuteCaptureObservation(unittest.TestCase):
    def test_capture_observation_returns_awaiting_approval(self) -> None:
        """Lines 367-368: always returns awaiting_approval."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="capture_observation", args={"observation": "something"})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertTrue(result.requires_approval)
        self.assertEqual(result.action.result["reason"], "local_observation_requires_approval")


# ---------------------------------------------------------------------------
# _execute_verify_patch (lines 374-392)
# ---------------------------------------------------------------------------


class TestExecuteVerifyPatch(unittest.TestCase):
    def test_verify_patch_no_verifier_raises(self) -> None:
        """Line 376: verifier is None raises ValueError (caught as failed)."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, verifier=None)
        action = AgentAction(action_type="verify_patch", args={"applied_paths": ["x.py"]})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_verify_patch_passed(self) -> None:
        """Lines 377-392: verifier.verify returns passed report."""
        ctx = MagicMock()
        verifier = MagicMock()
        report = MagicMock()
        report.passed = True
        report.structural.status = "PASS"
        report.semantic.status = "PASS"
        verifier.verify.return_value = report
        executor = ActionExecutor(project_context=ctx, verifier=verifier)
        action = AgentAction(action_type="verify_patch", args={"applied_paths": ["x.py"]})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertTrue(result.action.result["passed"])
        self.assertEqual(result.blocked_reason, "")

    def test_verify_patch_failed(self) -> None:
        """Lines 379-392: verifier.verify returns failed report."""
        ctx = MagicMock()
        verifier = MagicMock()
        report = MagicMock()
        report.passed = False
        report.structural.status = "REVISE"
        report.semantic.status = "SKIP"
        verifier.verify.return_value = report
        executor = ActionExecutor(project_context=ctx, verifier=verifier)
        action = AgentAction(action_type="verify_patch", args={"applied_paths": ["x.py"]})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")
        self.assertFalse(result.action.result["passed"])
        self.assertEqual(result.blocked_reason, "verify_patch_failed")

    def test_verify_patch_empty_paths(self) -> None:
        """Line 377: applied_paths defaults to empty tuple."""
        ctx = MagicMock()
        verifier = MagicMock()
        report = MagicMock()
        report.passed = True
        report.structural.status = "PASS"
        report.semantic.status = "PASS"
        verifier.verify.return_value = report
        executor = ActionExecutor(project_context=ctx, verifier=verifier)
        action = AgentAction(action_type="verify_patch", args={})
        result = executor.execute(action)
        verifier.verify.assert_called_once_with(applied_paths=())


# ---------------------------------------------------------------------------
# _execute_preview_patch (lines 394-400)
# ---------------------------------------------------------------------------


class TestExecutePreviewPatch(unittest.TestCase):
    def test_preview_patch_no_patcher_raises(self) -> None:
        """Line 395: patcher is None raises ValueError."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, patcher=None)
        action = AgentAction(
            action_type="preview_patch",
            args={"changes": [{"path": "x.py", "content": "new"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_preview_patch_with_mock_patcher(self) -> None:
        """Lines 397-400: patcher.preview returns string."""
        ctx = MagicMock()
        patcher = MagicMock()
        patcher.preview.return_value = "diff preview text"
        patcher.extract.return_value = None
        executor = ActionExecutor(project_context=ctx, patcher=patcher)
        action = AgentAction(
            action_type="preview_patch",
            args={"changes": [{"path": "x.py", "content": "new content"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["preview"], "diff preview text")
        self.assertIn("x.py", result.action.result["paths"])


# ---------------------------------------------------------------------------
# _execute_classify_patch_risk (lines 402-415)
# ---------------------------------------------------------------------------


class TestExecuteClassifyPatchRisk(unittest.TestCase):
    def test_classify_patch_risk_no_patcher_raises(self) -> None:
        """Line 403: patcher is None raises ValueError."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx, patcher=None)
        action = AgentAction(
            action_type="classify_patch_risk",
            args={"changes": [{"path": "x.py", "content": "new"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_classify_patch_risk_with_mock_patcher(self) -> None:
        """Lines 405-415: patcher.assess returns decision."""
        ctx = MagicMock()
        patcher = MagicMock()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "confirm"
        decision.confirmation_token = "TOK123"
        patcher.assess.return_value = decision
        patcher.extract.return_value = None
        executor = ActionExecutor(project_context=ctx, patcher=patcher)
        action = AgentAction(
            action_type="classify_patch_risk",
            args={"changes": [{"path": "x.py", "content": "new content"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["risk_class"], "FILE_WRITE")
        self.assertEqual(result.action.result["confirmation_policy"], "confirm")
        self.assertEqual(result.action.result["confirmation_token"], "TOK123")


# ---------------------------------------------------------------------------
# _execute_rollback_patch (line 418)
# ---------------------------------------------------------------------------


class TestExecuteRollbackPatch(unittest.TestCase):
    def test_rollback_patch_raises_value_error(self) -> None:
        """Line 418: always raises ValueError (caught as failed)."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="rollback_patch", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")
        self.assertIn("rollback_patch", result.blocked_reason)


# ---------------------------------------------------------------------------
# _execute_request_approval (line 421)
# ---------------------------------------------------------------------------


class TestExecuteRequestApproval(unittest.TestCase):
    def test_request_approval_returns_awaiting_approval(self) -> None:
        """Line 421: returns awaiting_approval with reason."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(
            action_type="request_approval",
            args={"reason": "Need user confirmation"},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "awaiting_approval")
        self.assertTrue(result.requires_approval)
        self.assertEqual(result.action.result["reason"], "Need user confirmation")

    def test_request_approval_no_reason(self) -> None:
        """Line 424: reason defaults to empty string."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="request_approval", args={})
        result = executor.execute(action)
        self.assertEqual(result.action.result["reason"], "")


# ---------------------------------------------------------------------------
# _execute_emit_report (lines 428-429)
# ---------------------------------------------------------------------------


class TestExecuteEmitReport(unittest.TestCase):
    def test_emit_report_returns_completed(self) -> None:
        """Lines 428-429: emit_report stores body in result."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(
            action_type="emit_report",
            args={"body": "This is the final report."},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["report"], "This is the final report.")

    def test_final_report_delegates_to_emit_report(self) -> None:
        """Line 432 (via final_report -> emit_report)."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="final_report", args={"body": "Final."})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["report"], "Final.")


# ---------------------------------------------------------------------------
# _execute_close_job (line 432)
# ---------------------------------------------------------------------------


class TestExecuteCloseJob(unittest.TestCase):
    def test_close_job_returns_completed(self) -> None:
        """Line 432: close_job stores final_result."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(
            action_type="close_job",
            args={"final_result": "Everything done."},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["final_result"], "Everything done.")

    def test_close_mission_delegates_to_close_job(self) -> None:
        """close_mission -> close_job."""
        ctx = MagicMock()
        executor = ActionExecutor(project_context=ctx)
        action = AgentAction(action_type="close_mission", args={"final_result": "Done."})
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        self.assertEqual(result.action.result["final_result"], "Done.")


# ---------------------------------------------------------------------------
# _patch_from_action branches (lines 442-462)
# ---------------------------------------------------------------------------


class TestPatchFromAction(unittest.TestCase):
    """Tests for _patch_from_action private method via propose_patch/preview_patch."""

    def _make_executor_with_patcher(self) -> tuple[ActionExecutor, MagicMock]:
        ctx = MagicMock()
        patcher = MagicMock()
        executor = ActionExecutor(project_context=ctx, patcher=patcher)
        return executor, patcher

    def test_from_raw_pending_patch_dict(self) -> None:
        """Lines 442-446: uses pending_patch dict when valid."""
        executor, patcher = self._make_executor_with_patcher()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        patcher.assess.return_value = decision
        patcher.extract.return_value = None

        pending_patch_dict = {
            "changes": [{"path": "x.py", "content": "hello"}],
            "source_excerpt": "excerpt",
            "origin_request": "req",
        }
        action = AgentAction(
            action_type="propose_patch",
            args={"pending_patch": pending_patch_dict},
        )
        result = executor.execute(action)
        # Should have used from_dict successfully
        self.assertEqual(result.action.status, "completed")

    def test_from_response_text(self) -> None:
        """Lines 447-451: extracts patch from response_text when pending_patch absent."""
        executor, patcher = self._make_executor_with_patcher()
        extracted = _make_pending_patch("extracted.py", "extracted content\n")
        patcher.extract.return_value = extracted
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        patcher.assess.return_value = decision

        action = AgentAction(
            action_type="propose_patch",
            args={"response_text": "```python\n# path: extracted.py\nextracted content\n```"},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        patcher.extract.assert_called_once()

    def test_from_changes_list(self) -> None:
        """Lines 452-455: builds PendingPatch from changes list."""
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        patcher.assess.return_value = decision

        action = AgentAction(
            action_type="propose_patch",
            args={"changes": [{"path": "new.py", "content": "new content\n"}]},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "completed")
        assessed_patch = patcher.assess.call_args.args[0]
        self.assertIsInstance(assessed_patch.changes, tuple)

    def test_from_changes_list_accepts_file_and_new_content_aliases(self) -> None:
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        patcher.assess.return_value = decision

        action = AgentAction(
            action_type="propose_patch",
            args={"changes": [{"file": "alias.py", "new_content": "x = 1\n"}]},
        )

        result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")
        assessed_patch = patcher.assess.call_args.args[0]
        self.assertEqual(assessed_patch.changes[0].path, "alias.py")
        self.assertEqual(assessed_patch.changes[0].content, "x = 1\n")

    def test_from_changes_list_rejects_pseudo_diff_without_full_content(self) -> None:
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None

        action = AgentAction(
            action_type="propose_patch",
            args={"changes": [{"file": "alias.py", "changes": [{"line": 1, "change": "do something"}]}]},
        )

        result = executor.execute(action)

        self.assertEqual(result.action.status, "failed")
        self.assertIn("content completo", result.blocked_reason)

    def test_from_deepseek_style_modifications_with_file_list(self) -> None:
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        patcher.assess.return_value = decision

        action = AgentAction(
            action_type="propose_patch",
            args={
                "files_to_modify": ["fixed.py"],
                "modifications": [{"content": "value = 1\n", "language": "python"}],
            },
        )

        result = executor.execute(action)

        self.assertEqual(result.action.status, "completed")
        assessed_patch = patcher.assess.call_args.args[0]
        self.assertEqual(assessed_patch.changes[0].path, "fixed.py")
        self.assertEqual(assessed_patch.changes[0].content, "value = 1\n")

    def test_modifications_without_full_content_fail_precisely(self) -> None:
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None

        action = AgentAction(
            action_type="propose_patch",
            args={
                "files_to_modify": ["fixed.py"],
                "modifications": [{"description": "cambia la funcion"}],
            },
        )

        result = executor.execute(action)

        self.assertEqual(result.action.status, "failed")
        self.assertIn("modifications requiere path/file y content", result.blocked_reason)

    def test_empty_changes_raises_value_error(self) -> None:
        """Lines 460-461: empty changes list raises ValueError (caught as failed)."""
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None

        action = AgentAction(
            action_type="propose_patch",
            args={"changes": []},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")
        self.assertIn("cambios", result.blocked_reason)

    def test_non_list_changes_raises_value_error(self) -> None:
        """Line 454: non-list changes raises ValueError (caught as failed)."""
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None

        action = AgentAction(
            action_type="propose_patch",
            args={"changes": "not_a_list"},
        )
        result = executor.execute(action)
        self.assertEqual(result.action.status, "failed")

    def test_non_dict_change_item_raises_value_error(self) -> None:
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None

        action = AgentAction(
            action_type="propose_patch",
            args={"changes": ["not-a-dict"]},
        )
        result = executor.execute(action)

        self.assertEqual(result.action.status, "failed")
        self.assertIn("cada cambio", result.blocked_reason)

    def test_pending_patch_dict_invalid_falls_through_to_changes(self) -> None:
        """Lines 443-446: invalid pending_patch dict (no changes) falls through."""
        executor, patcher = self._make_executor_with_patcher()
        patcher.extract.return_value = None
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        patcher.assess.return_value = decision

        # pending_patch dict with no changes -> from_dict returns None -> fall through to changes
        action = AgentAction(
            action_type="propose_patch",
            args={
                "pending_patch": {"changes": []},
                "changes": [{"path": "fallback.py", "content": "fallback\n"}],
            },
        )
        result = executor.execute(action)
        # Should succeed using the changes list
        self.assertEqual(result.action.status, "completed")


# ---------------------------------------------------------------------------
# load_json_payload (sanity, complements other tests)
# ---------------------------------------------------------------------------


class TestLoadJsonPayload(unittest.TestCase):
    def test_parses_fenced_json(self) -> None:
        payload = load_json_payload('```json\n{"key": "value"}\n```')
        self.assertEqual(payload, {"key": "value"})

    def test_parses_raw_json(self) -> None:
        payload = load_json_payload('{"key": "value"}')
        self.assertEqual(payload, {"key": "value"})

    def test_invalid_json_raises(self) -> None:
        with self.assertRaises(ValueError):
            load_json_payload("not json at all {{{")


if __name__ == "__main__":
    unittest.main()
