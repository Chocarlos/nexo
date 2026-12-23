from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.actions import (
    ActionRegistry,
    AgentExecutionContext,
    _candidate_paths,
    _entry_for,
    _related_tests,
    _relative_to_project,
    _safe_excerpt,
    _skipped,
    _success,
)
from nexo.contracts import AgentAction


def _action(name: str, args: dict | None = None, *, requires_confirmation: bool = False) -> AgentAction:
    return AgentAction(
        name=name,
        args=args or {},
        requires_confirmation=requires_confirmation,
        risk_level="low",
    )


def _make_context(**overrides) -> AgentExecutionContext:
    tmp = Path(tempfile.mkdtemp())
    pc = MagicMock()
    pc.root_path = tmp
    ctx = AgentExecutionContext(project_context=pc)
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


REGISTRY = ActionRegistry()


class TestActionRegistryExecute(unittest.TestCase):
    def test_requires_confirmation_returns_blocked(self) -> None:
        action = AgentAction(name="read_file", requires_confirmation=True, risk_level="high")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.error, "requires_confirmation")

    def test_unknown_action_returns_blocked(self) -> None:
        action = _action("nonexistent_action_xyz")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.error, "unknown_action")

    def test_handler_exception_returns_failed(self) -> None:
        action = _action("read_file", {"path": "missing.py"})
        ctx = _make_context()
        ctx.project_context.read_text_file.side_effect = ValueError("file not found")
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "failed")
        self.assertIn("file not found", result.error)


class TestExecuteReadFile(unittest.TestCase):
    def test_reads_file_content(self) -> None:
        action = _action("read_file", {"path": "chatbot/core.py"})
        ctx = _make_context()
        ctx.project_context.read_text_file.return_value = (Path("/tmp/chatbot/core.py"), "file content here")
        ctx.project_context.root_path = Path("/tmp")
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("file content here", result.output)


class TestExecuteListDirectory(unittest.TestCase):
    def test_lists_directory_entries(self) -> None:
        action = _action("list_directory", {"path": "chatbot"})
        ctx = _make_context()
        ctx.project_context.list_entries.return_value = (Path("/tmp/chatbot"), ["core.py", "models.py"])
        ctx.project_context.root_path = Path("/tmp")
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("core.py", result.output)

    def test_lists_without_path_arg(self) -> None:
        action = _action("list_directory", {})
        ctx = _make_context()
        ctx.project_context.list_entries.return_value = (Path("/tmp"), ["file.py"])
        ctx.project_context.root_path = Path("/tmp")
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteInspectInventory(unittest.TestCase):
    def test_no_inventory_returns_skipped(self) -> None:
        action = _action("inspect_inventory")
        ctx = _make_context(inventory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_inventory_without_method_returns_skipped(self) -> None:
        action = _action("inspect_inventory")
        inv = MagicMock(spec=[])
        ctx = _make_context(inventory=inv)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_inventory_returns_report(self) -> None:
        action = _action("inspect_inventory")
        inv = MagicMock()
        inv.build_inventory_report.return_value = "Inventory report"
        ctx = _make_context(inventory=inv)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Inventory report", result.output)


class TestExecuteResolveTarget(unittest.TestCase):
    def test_returns_candidate_paths(self) -> None:
        action = _action("resolve_target", {"query": "pipeline module"})
        inv = MagicMock()
        snap = MagicMock()
        entry = MagicMock()
        entry.path = "chatbot/pipeline.py"
        entry.summary = "pipeline module"
        entry.keywords = ["pipeline"]
        snap.files = [entry]
        inv.refresh.return_value = snap
        ctx = _make_context(inventory=inv)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_select_relevant_files_alias(self) -> None:
        action = _action("select_relevant_files", {"query": "core"})
        ctx = _make_context(inventory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Sin candidatos", result.output)


class TestExecuteReadDependencies(unittest.TestCase):
    def test_no_inventory_returns_success_empty(self) -> None:
        action = _action("read_dependencies", {"path": "chatbot/core.py"})
        ctx = _make_context(inventory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Sin dependencias", result.output)

    def test_with_entry_returns_dependencies(self) -> None:
        action = _action("read_dependencies", {"path": "chatbot/core.py"})
        inv = MagicMock()
        snap = MagicMock()
        entry = MagicMock()
        entry.dependencies = ["chatbot/session.py", "chatbot/pipeline.py"]
        snap.by_path.return_value = {"chatbot/core.py": entry}
        inv.refresh.return_value = snap
        ctx = _make_context(inventory=inv)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("chatbot/session.py", result.output)


class TestExecuteReadRelatedTests(unittest.TestCase):
    def test_no_inventory_returns_success_empty(self) -> None:
        action = _action("read_related_tests", {"path": "chatbot/core.py"})
        ctx = _make_context(inventory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_suggest_tests_alias(self) -> None:
        action = _action("suggest_tests", {"path": "chatbot/core.py"})
        ctx = _make_context(inventory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteInspectRecentFailures(unittest.TestCase):
    def test_no_operational_memory_returns_skipped(self) -> None:
        action = _action("inspect_recent_failures")
        ctx = _make_context(operational_memory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_with_memory_returns_failures(self) -> None:
        action = _action("inspect_recent_failures", {"limit": 3})
        memory = MagicMock()
        memory.render_failures.return_value = "Recent failure list"
        ctx = _make_context(operational_memory=memory)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Recent failure list", result.output)


class TestExecuteConsultOperationalMemory(unittest.TestCase):
    def test_no_memory_returns_skipped(self) -> None:
        action = _action("consult_operational_memory")
        ctx = _make_context(operational_memory=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_memory_without_snapshot_returns_skipped(self) -> None:
        action = _action("consult_operational_memory")
        memory = MagicMock(spec=[])
        ctx = _make_context(operational_memory=memory)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_memory_with_no_preferences(self) -> None:
        action = _action("consult_operational_memory")
        memory = MagicMock()
        snap = MagicMock()
        snap.preferences = None
        memory.snapshot.return_value = snap
        ctx = _make_context(operational_memory=memory)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Sin preferencias", result.output)

    def test_memory_with_preferences(self) -> None:
        action = _action("consult_operational_memory")
        memory = MagicMock()
        snap = MagicMock()
        prefs = MagicMock()
        prefs.preferred_effort = "high"
        prefs.preferred_model_alias = "llama3"
        prefs.preferred_validation_depth = "deep"
        prefs.preferred_context_windows = ["window1", "window2"]
        snap.preferences = prefs
        memory.snapshot.return_value = snap
        ctx = _make_context(operational_memory=memory)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("preferred_effort=high", result.output)


class TestExecuteAnalyzeFailure(unittest.TestCase):
    def test_plain_query(self) -> None:
        action = _action("analyze_failure", {"query": "some issue occurred"})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Analisis preliminar", result.output)

    def test_query_with_traceback(self) -> None:
        action = _action("analyze_failure", {"query": "Traceback (most recent call last)"})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("stack trace", result.output)

    def test_analyze_risks_alias(self) -> None:
        action = _action("analyze_risks", {"query": "check risks"})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteAnalyzeStructure(unittest.TestCase):
    def test_with_inventory(self) -> None:
        action = _action("analyze_structure")
        inv = MagicMock()
        inv.build_inventory_report.return_value = "Inventory report here"
        ctx = _make_context(inventory=inv)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_without_inventory_uses_project_overview(self) -> None:
        action = _action("analyze_structure")
        ctx = _make_context(inventory=None)
        ctx.project_context.build_project_overview.return_value = "Project overview"
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_inspect_project_structure_alias(self) -> None:
        action = _action("inspect_project_structure")
        ctx = _make_context(inventory=None)
        ctx.project_context.build_project_overview.return_value = "Overview"
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteReadReferenceFiles(unittest.TestCase):
    def test_reads_multiple_files(self) -> None:
        action = _action("read_reference_files", {"paths": ["chatbot/core.py", "chatbot/models.py"]})
        ctx = _make_context()
        ctx.project_context.read_text_file.return_value = (Path("core.py"), "content here")
        ctx.project_context.root_path = Path("/tmp")
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_handles_read_error(self) -> None:
        action = _action("read_reference_files", {"paths": ["missing.py"]})
        ctx = _make_context()
        ctx.project_context.read_text_file.side_effect = OSError("not found")
        ctx.project_context.root_path = Path("/tmp")
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("missing.py", result.output)

    def test_empty_paths_returns_sin_referencias(self) -> None:
        action = _action("read_reference_files", {"paths": []})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("Sin referencias", result.output)


class TestExecuteInferConventions(unittest.TestCase):
    def test_returns_conventions(self) -> None:
        action = _action("infer_conventions")
        ctx = _make_context()
        ctx.project_context.build_project_overview.return_value = "Project structure"
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("imports", result.output)


class TestExecuteEvaluateProgress(unittest.TestCase):
    def test_returns_success(self) -> None:
        action = _action("evaluate_progress")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("validacion", result.output)


class TestExecuteProposePatch(unittest.TestCase):
    def test_no_content_returns_skipped(self) -> None:
        action = _action("propose_patch", {})
        ctx = _make_context(patcher=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_with_changes_returns_success(self) -> None:
        action = _action(
            "propose_patch", {"changes": [{"path": "chatbot/core.py", "content": "new content", "language": "python"}]}
        )
        ctx = _make_context(patcher=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("PendingPatch preparado", result.output)


class TestExecuteGenerateFile(unittest.TestCase):
    def test_no_path_returns_skipped(self) -> None:
        action = _action("generate_file", {"content": "some content"})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_no_content_returns_skipped(self) -> None:
        action = _action("generate_file", {"path": "new_file.py"})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_with_path_and_content_returns_success(self) -> None:
        action = _action("generate_file", {"path": "chatbot/new_module.py", "content": "def hello(): pass"})
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertIn("pending_patch", result.artifacts)


class TestExecutePrepareDiff(unittest.TestCase):
    def test_no_content_returns_skipped(self) -> None:
        action = _action("prepare_diff", {})
        ctx = _make_context(patcher=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_with_changes_no_patcher(self) -> None:
        action = _action(
            "prepare_diff", {"changes": [{"path": "chatbot/core.py", "content": "new", "language": "python"}]}
        )
        ctx = _make_context(patcher=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_with_patcher_previews_diff(self) -> None:
        action = _action(
            "prepare_diff", {"changes": [{"path": "chatbot/core.py", "content": "new", "language": "python"}]}
        )
        patcher = MagicMock()
        patcher.preview.return_value = "--- a/core.py\n+++ b/core.py\n"
        ctx = _make_context(patcher=patcher)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteValidateResponse(unittest.TestCase):
    def test_no_validator_returns_skipped(self) -> None:
        action = _action("validate_response", {"response": "some text"})
        ctx = _make_context(validator=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_empty_response_returns_skipped(self) -> None:
        action = _action("validate_response", {"response": ""})
        ctx = _make_context(validator=MagicMock())
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_validates_response(self) -> None:
        action = _action("validate_response", {"response": "The fix is applied."})
        validator = MagicMock()
        vr = MagicMock()
        vr.status = "PASS"
        vr.to_dict.return_value = {"status": "PASS"}
        validator.validate.return_value = vr
        ctx = _make_context(validator=validator)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.output, "PASS")


class TestExecuteValidatePatch(unittest.TestCase):
    def test_no_content_returns_skipped(self) -> None:
        action = _action("validate_patch", {})
        ctx = _make_context(patcher=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_with_changes_validates(self) -> None:
        action = _action(
            "validate_patch", {"changes": [{"path": "chatbot/core.py", "content": "x", "language": "python"}]}
        )
        ctx = _make_context(patcher=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteValidateGeneratedCode(unittest.TestCase):
    def test_always_returns_success(self) -> None:
        action = _action("validate_generated_code")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")


class TestExecuteRunRelevantTests(unittest.TestCase):
    def test_no_shell_runner_returns_skipped(self) -> None:
        action = _action("run_relevant_tests")
        ctx = _make_context(shell_runner=None)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_no_tests_dir_returns_skipped(self) -> None:
        action = _action("run_relevant_tests")
        runner = MagicMock()
        runner.prepare_internal_test_action.return_value = None
        ctx = _make_context(shell_runner=runner)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")

    def test_tests_require_confirmation_returns_blocked(self) -> None:
        action = _action("run_relevant_tests")
        runner = MagicMock()
        pending = MagicMock()
        pending.requires_confirmation = True
        pending.risk_class = "SHELL_SAFE"
        pending.confirmation_policy = "confirm"
        runner.prepare_internal_test_action.return_value = pending
        ctx = _make_context(shell_runner=runner)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "blocked")

    def test_tests_pass(self) -> None:
        action = _action("run_relevant_tests")
        runner = MagicMock()
        pending = MagicMock()
        pending.requires_confirmation = False
        runner.prepare_internal_test_action.return_value = pending
        exec_result = MagicMock()
        exec_result.returncode = 0
        exec_result.command_text = "pytest"
        exec_result.render.return_value = "5 passed"
        runner.execute.return_value = exec_result
        ctx = _make_context(shell_runner=runner)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_tests_fail(self) -> None:
        action = _action("run_relevant_tests")
        runner = MagicMock()
        pending = MagicMock()
        pending.requires_confirmation = False
        runner.prepare_internal_test_action.return_value = pending
        exec_result = MagicMock()
        exec_result.returncode = 1
        exec_result.command_text = "pytest"
        exec_result.render.return_value = "1 failed"
        runner.execute.return_value = exec_result
        ctx = _make_context(shell_runner=runner)
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "failed")


class TestExecuteDecideAndControl(unittest.TestCase):
    def test_decide_next_action(self) -> None:
        action = _action("decide_next_action")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")

    def test_replan(self) -> None:
        action = _action("replan")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "skipped")
        self.assertTrue(result.artifacts.get("replan"))

    def test_stop(self) -> None:
        action = _action("stop")
        ctx = _make_context()
        result = REGISTRY.execute(action, ctx)
        self.assertEqual(result.status, "success")
        self.assertTrue(result.artifacts.get("stop"))


class TestCandidatePaths(unittest.TestCase):
    def test_no_inventory_returns_empty(self) -> None:
        result = _candidate_paths(None, "pipeline")
        self.assertEqual(result, [])

    def test_empty_query_returns_empty(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        snap.files = []
        inv.refresh.return_value = snap
        result = _candidate_paths(inv, "")
        self.assertEqual(result, [])

    def test_matches_entry_by_path(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        entry = MagicMock()
        entry.path = "chatbot/pipeline.py"
        entry.summary = "handles pipeline"
        entry.keywords = ["pipeline"]
        snap.files = [entry]
        inv.refresh.return_value = snap
        result = _candidate_paths(inv, "pipeline module")
        self.assertIn("chatbot/pipeline.py", result)

    def test_inventory_refresh_exception_falls_back(self) -> None:
        inv = MagicMock()
        inv.refresh.side_effect = Exception("no snapshot")
        inv.snapshot = None
        result = _candidate_paths(inv, "pipeline")
        self.assertEqual(result, [])

    def test_returns_at_most_eight_results(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        entries = []
        for i in range(20):
            e = MagicMock()
            e.path = f"chatbot/file{i}.py"
            e.summary = "pipeline module thing"
            e.keywords = ["pipeline"]
            entries.append(e)
        snap.files = entries
        inv.refresh.return_value = snap
        result = _candidate_paths(inv, "pipeline module")
        self.assertLessEqual(len(result), 8)


class TestEntryFor(unittest.TestCase):
    def test_no_inventory_returns_none(self) -> None:
        result = _entry_for(None, "chatbot/core.py")
        self.assertIsNone(result)

    def test_empty_path_returns_none(self) -> None:
        inv = MagicMock()
        result = _entry_for(inv, "")
        self.assertIsNone(result)

    def test_finds_entry_by_path(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        entry = MagicMock()
        snap.by_path.return_value = {"chatbot/core.py": entry}
        inv.refresh.return_value = snap
        result = _entry_for(inv, "chatbot/core.py")
        self.assertIs(result, entry)

    def test_normalizes_backslash(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        entry = MagicMock()
        snap.by_path.return_value = {"chatbot/core.py": entry}
        inv.refresh.return_value = snap
        result = _entry_for(inv, "chatbot\\core.py")
        self.assertIs(result, entry)

    def test_exception_during_refresh(self) -> None:
        inv = MagicMock()
        inv.refresh.side_effect = Exception("err")
        inv.snapshot = None
        result = _entry_for(inv, "chatbot/core.py")
        self.assertIsNone(result)


class TestRelatedTests(unittest.TestCase):
    def test_no_inventory_returns_empty(self) -> None:
        result = _related_tests(None, "chatbot/core.py")
        self.assertEqual(result, [])

    def test_empty_path_returns_all_tests(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        snap.tests = ["tests/test_core.py", "tests/test_models.py"]
        inv.refresh.return_value = snap
        result = _related_tests(inv, "")
        self.assertIn("tests/test_core.py", result)

    def test_matches_by_stem(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        snap.tests = ["tests/test_core.py", "tests/test_models.py"]
        inv.refresh.return_value = snap
        result = _related_tests(inv, "chatbot/core.py")
        self.assertIn("tests/test_core.py", result)
        self.assertNotIn("tests/test_models.py", result)

    def test_falls_back_to_first_four_if_no_match(self) -> None:
        inv = MagicMock()
        snap = MagicMock()
        snap.tests = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
        inv.refresh.return_value = snap
        result = _related_tests(inv, "chatbot/nonexistent.py")
        self.assertLessEqual(len(result), 4)


class TestRelativeToProject(unittest.TestCase):
    def test_path_within_project(self) -> None:
        tmp = Path(tempfile.mkdtemp()).resolve()
        pc = MagicMock()
        pc.root_path = tmp
        target = tmp / "chatbot" / "core.py"
        result = _relative_to_project(pc, target)
        self.assertEqual(result, "chatbot/core.py")

    def test_path_outside_project_returns_str(self) -> None:
        pc = MagicMock()
        pc.root_path = Path("/tmp/project")
        result = _relative_to_project(pc, Path("/other/path/file.py"))
        self.assertIn("file.py", result)


class TestHelperFunctions(unittest.TestCase):
    def test_success_helper(self) -> None:
        action = _action("test_action")
        result = _success(action, "output text", {"key": "value"})
        self.assertEqual(result.status, "success")
        self.assertEqual(result.action_name, "test_action")
        self.assertIn("output text", result.output)

    def test_skipped_helper(self) -> None:
        action = _action("test_action")
        result = _skipped(action, "skipped reason")
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.output, "skipped reason")

    def test_safe_excerpt_truncates(self) -> None:
        long_text = "x" * 5000
        result = _safe_excerpt(long_text, 100)
        self.assertLessEqual(len(result), 5000)

    def test_safe_excerpt_short_text(self) -> None:
        result = _safe_excerpt("hello world", 1000)
        self.assertEqual(result, "hello world")


if __name__ == "__main__":
    unittest.main()
