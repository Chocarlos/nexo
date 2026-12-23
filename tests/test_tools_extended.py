from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nexo.action_contracts import ActionKind
from nexo.command_execution import CommandExecutionResult
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.file_extraction import FileExtractionResult
from nexo.file_mutation import FileMutationResult
from nexo.filesystem_scope import FilesystemLocation
from nexo.live_file_search import FileSearchResponse, FileSearchResult
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.platform_volumes import PlatformVolume
from nexo.shell_runner import PendingAction
from nexo.tools import (
    AgentToolRegistry,
    ToolResult,
    ToolSpec,
    _rel,
    _safe_auto_patch_allowed,
    _verification_artifact,
    legacy_action_kind,
)
from tests.py310_compat import enter_context


def _make_patch(path: str = "chatbot/core.py", content: str = "x = 1") -> PendingPatch:
    return PendingPatch(changes=(ProposedFileChange(path=path, content=content),))


def _make_registry(**overrides) -> AgentToolRegistry:
    ctx = MagicMock()
    ctx.profile.root_path = Path("/project")
    inventory = MagicMock()
    patcher = MagicMock()
    runner = MagicMock()
    defaults = {
        "project_context": ctx,
        "inventory": inventory,
        "patcher": patcher,
        "shell_runner": runner,
        "file_extraction_registry": MagicMock(),
    }
    defaults.update(overrides)
    return AgentToolRegistry(**defaults)


def _extraction(path: str, text: str) -> FileExtractionResult:
    return FileExtractionResult(
        path=Path(path),
        text=text,
        extractor="text",
        mime_type="text/plain",
    )


class TestLegacyActionKind(unittest.TestCase):
    def test_known_command_returns_kind(self) -> None:
        kind = legacy_action_kind("/open")
        self.assertIsInstance(kind, str)
        self.assertTrue(len(kind) > 0)

    def test_unknown_command_raises(self) -> None:
        with self.assertRaises(KeyError):
            legacy_action_kind("/totally_unknown_cmd")


class TestToolRegistryGet(unittest.TestCase):
    def test_get_known_spec(self) -> None:
        reg = _make_registry()
        spec = reg.get("read_file")
        self.assertIsInstance(spec, ToolSpec)
        self.assertEqual(spec.name, "read_file")

    def test_execute_unknown_tool(self) -> None:
        reg = _make_registry()
        result = reg.execute("nonexistent_tool")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "unknown_tool")

    def test_execute_known_tool_calls_handler(self) -> None:
        reg = _make_registry()
        reg.project_context.list_entries.return_value = (Path("/project"), ["core.py"])
        result = reg.execute("list_dir", path="")
        self.assertEqual(result.status, "ok")


class TestExecuteActionKind(unittest.TestCase):
    def test_unregistered_kind_raises(self) -> None:
        reg = _make_registry()
        with self.assertRaises((ValueError, KeyError)):
            reg.execute_action_kind("capture_observation")

    def test_registered_kind_executes(self) -> None:
        reg = _make_registry()
        reg.inventory.project_summary_text.return_value = "summary"
        reg.inventory.refresh.return_value = MagicMock(files=["a.py"])
        result = reg.execute_action_kind(ActionKind.INSPECT_PROJECT)
        self.assertIsInstance(result, ToolResult)


class TestInspectProject(unittest.TestCase):
    def test_returns_summary(self) -> None:
        reg = _make_registry()
        reg.inventory.project_summary_text.return_value = "inventory report"
        result = reg.inspect_project()
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.output, "inventory report")


class TestRefreshInventory(unittest.TestCase):
    def test_returns_file_count(self) -> None:
        reg = _make_registry()
        snapshot = MagicMock()
        snapshot.files = ["a.py", "b.py", "c.py"]
        reg.inventory.refresh.return_value = snapshot
        result = reg.refresh_inventory()
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.artifacts["files"], 3)


class TestSummarizeProject(unittest.TestCase):
    def test_returns_overview(self) -> None:
        reg = _make_registry()
        reg.project_context.build_project_overview.return_value = "Project: myapp"
        result = reg.summarize_project()
        self.assertEqual(result.status, "ok")
        self.assertIn("myapp", result.output)


class TestDetectProjectType(unittest.TestCase):
    def test_detects_python_project(self) -> None:
        reg = _make_registry()
        root = MagicMock()
        root.__truediv__ = lambda self, name: MagicMock(exists=lambda: name == "pyproject.toml")
        reg.project_context.profile.root_path = root
        result = reg.detect_project_type()
        self.assertEqual(result.status, "ok")

    def test_no_markers_returns_desconocido(self) -> None:
        reg = _make_registry()
        root = MagicMock()
        false_path = MagicMock()
        false_path.exists.return_value = False
        root.__truediv__ = lambda self, name: false_path
        reg.project_context.profile.root_path = root
        result = reg.detect_project_type()
        self.assertEqual(result.status, "ok")
        self.assertIn("desconocido", result.output)


class TestListDir(unittest.TestCase):
    def test_lists_dir(self) -> None:
        reg = _make_registry()
        reg.project_context.list_entries.return_value = (Path("/project/chatbot"), ["core.py", "session.py"])
        result = reg.list_dir("chatbot")
        self.assertEqual(result.status, "ok")
        self.assertIn("core.py", result.output)

    def test_empty_path(self) -> None:
        reg = _make_registry()
        reg.project_context.list_entries.return_value = (Path("/project"), ["chatbot"])
        result = reg.list_dir()
        self.assertEqual(result.status, "ok")
        reg.project_context.list_entries.assert_called_once_with(None)


class TestReadManyFiles(unittest.TestCase):
    def test_reads_multiple_files(self) -> None:
        reg = _make_registry()
        reg.file_extraction_registry.extract.side_effect = [
            _extraction("/project/a.py", "content_a"),
            _extraction("/project/b.py", "content_b"),
        ]
        result = reg.read_many_files(["a.py", "b.py"])
        self.assertEqual(result.status, "ok")
        self.assertIn("content_a", result.output)
        self.assertIn("content_b", result.output)

    def test_rejects_too_many_paths(self) -> None:
        reg = _make_registry()
        result = reg.read_many_files([f"f{i}.py" for i in range(21)])

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "too_many_paths")

    def test_coerces_json_array_string_paths(self) -> None:
        reg = _make_registry()
        reg.file_extraction_registry.extract.side_effect = [
            _extraction("/project/a.py", "content_a"),
            _extraction("/project/b.py", "content_b"),
        ]

        result = reg.read_many_files('["a.py", "b.py"]')

        self.assertEqual(result.status, "ok")
        self.assertIn("content_a", result.output)
        self.assertIn("content_b", result.output)
        self.assertEqual(reg.file_extraction_registry.extract.call_count, 2)

    def test_coerces_comma_separated_string_paths(self) -> None:
        reg = _make_registry()
        reg.file_extraction_registry.extract.side_effect = [
            _extraction("/project/a.py", "content_a"),
            _extraction("/project/b.py", "content_b"),
        ]

        result = reg.read_many_files("a.py, b.py")

        self.assertEqual(result.status, "ok")
        self.assertIn("content_a", result.output)
        self.assertIn("content_b", result.output)

    def test_truncates_aggregate_output_and_clamps_read_limit(self) -> None:
        reg = _make_registry()
        reg.max_read_chars = 100
        reg.file_extraction_registry.extract.side_effect = [
            _extraction("/project/a.py", "a" * 80),
            _extraction("/project/b.py", "b" * 80),
        ]

        result = reg.read_many_files(["a.py", "b.py"])

        self.assertEqual(result.status, "ok")
        self.assertIn("truncada", result.output)
        self.assertLessEqual(len(result.output), 130)
        self.assertEqual(reg.file_extraction_registry.extract.call_args_list[0].kwargs["max_chars"], 100)

    def test_read_file_clamps_invalid_max_chars_to_configured_limit(self) -> None:
        reg = _make_registry()
        reg.max_read_chars = 77
        reg.file_extraction_registry.extract.return_value = _extraction("/project/a.py", "content")

        result = reg.execute("read_file", path="a.py", max_chars="not-int")

        self.assertEqual(result.status, "ok")
        self.assertEqual(reg.file_extraction_registry.extract.call_args.kwargs["max_chars"], 77)


class TestSearchRepo(unittest.TestCase):
    def test_delegates_to_retrieve_context(self) -> None:
        reg = _make_registry()
        mock_package = MagicMock()
        mock_package.assembled_context = "some context"
        mock_package.selected_paths = ["chatbot/core.py"]
        mock_package.approx_tokens = 100
        with patch("nexo.tools.RetrievalEngine") as mock_cls:
            mock_engine = MagicMock()
            mock_engine.assemble.return_value = mock_package
            mock_cls.return_value = mock_engine
            result = reg.search_repo("pipeline stuff")
        self.assertEqual(result.status, "ok")
        self.assertIn("some context", result.output)


class TestConversationFilesystemTools(unittest.TestCase):
    def test_navigation_sensitive_read_roots_and_progressive_search(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        folder = root / "external"
        folder.mkdir()
        (folder / "child").mkdir()
        file_path = folder / ".env"
        file_path.write_text("TOKEN=secret\n", encoding="utf-8")
        resolver = MagicMock()
        resolver.conversation_scope = SimpleNamespace(permission_mode=PermissionMode.ASK)
        resolver.resolve.side_effect = [
            SimpleNamespace(
                location=FilesystemLocation.EXTERNAL,
                canonical_path=folder,
                link_kind="junction",
            ),
            SimpleNamespace(
                location=FilesystemLocation.EXTERNAL,
                canonical_path=file_path,
                link_kind="none",
            ),
            SimpleNamespace(
                location=FilesystemLocation.EXTERNAL,
                canonical_path=file_path,
                link_kind="none",
            ),
        ]
        extractor = MagicMock()
        extractor.extract.return_value = FileExtractionResult(
            path=file_path,
            text="TOKEN=[REDACTED]",
            extractor="text",
            mime_type="text/plain",
            degraded_reason="lectura parcial",
            sensitive_category="credentials",
        )
        event_bus = MagicMock()
        volume_provider = MagicMock()
        volume_provider.list_roots.return_value = (PlatformVolume(root, "temp", "fixed"),)
        result_path = FileSearchResult(file_path, 95.0, "name_path", root=root)
        response = FileSearchResponse(
            search_id="search-1",
            query="env",
            mode_used="name_path",
            results=(result_path,),
            completed=False,
            cancelled=False,
            cursor="search-1",
            scanned_entries=3,
            roots_examined=(root,),
            errors_by_root={},
            escalations=("name_path",),
            selected_result=result_path,
            selection_explanation="contexto activo",
        )
        search_service = MagicMock()
        search_service.search_files.return_value = response
        reg = _make_registry(
            filesystem_scope_resolver=resolver,
            file_extraction_registry=extractor,
            event_bus=event_bus,
            platform_volume_provider=volume_provider,
            live_file_search_service=search_service,
        )

        listed = reg.list_dir(str(folder))
        listed_file = reg.list_dir(str(file_path))
        roots = reg.list_roots(include_removable=True, include_network=True)
        read = reg.read_file(str(file_path))
        searched = reg.search_files("env", roots=[str(root)], time_budget=0.1)

        self.assertIn("[D] child", listed.output)
        self.assertEqual(listed_file.artifacts["entries"], [".env"])
        self.assertIn("[fixed]", roots.output)
        self.assertIn("lectura parcial", read.output)
        event_bus.emit.assert_called_once()
        self.assertEqual(searched.artifacts["cursor"], "search-1")
        self.assertEqual(Path(str(searched.artifacts["selected_result"]["path"])).name, ".env")

    def test_search_without_conversation_service_is_blocked(self) -> None:
        reg = _make_registry(live_file_search_service=None, conversation_scope_store=None)
        result = reg.search_files("needle")
        self.assertEqual(result.blocked_reason, "conversation_scope_required")

    def test_command_and_mutation_wrappers_preserve_policy_results(self) -> None:
        resolver = MagicMock()
        resolver.conversation_scope = SimpleNamespace(permission_mode=PermissionMode.ASK)
        commands = MagicMock()
        commands.run_command.side_effect = [
            CommandExecutionResult("cmd-1", "needs_approval", "pytest", ".", requires_approval=True, preview="p"),
            CommandExecutionResult("cmd-2", "ok", "echo ok", ".", output="ok", returncode=0),
            CommandExecutionResult("cmd-3", "failed", "echo bad", ".", output="bad", returncode=1),
        ]
        mutations = MagicMock()
        pending = FileMutationResult(
            "write_file",
            "needs_approval",
            "confirmar",
            preview="diff",
            requires_approval=True,
            strict=True,
        )
        ok_results = {
            "apply_file_diff": FileMutationResult("apply_file_diff", "ok", "diff applied"),
            "move_path": FileMutationResult("move_path", "ok", "moved"),
            "rename_path": FileMutationResult("rename_path", "ok", "renamed"),
            "delete_path": FileMutationResult("delete_path", "ok", "deleted"),
        }
        mutations.write_file.return_value = pending
        for name, value in ok_results.items():
            getattr(mutations, name).return_value = value
        shell_runner = MagicMock()
        shell_runner.timeout_seconds = 5
        shell_runner.prepare_internal_test_action.return_value = SimpleNamespace(argv=["pytest"], cwd=".")
        reg = _make_registry(
            filesystem_scope_resolver=resolver,
            run_command_service=commands,
            file_mutation_service=mutations,
            shell_runner=shell_runner,
        )

        tests_result = reg.run_tests()
        command_ok = reg.run_command(["echo", "ok"], approved=True)
        read_only_failed = reg.run_read_only_command("echo bad", approved=True)
        mutation_results = [
            reg.write_file("a.txt", "a"),
            reg.apply_file_diff("a.txt", "@@ -1 +1 @@\n-a\n+b"),
            reg.move_path("a.txt", "b.txt"),
            reg.rename_path("b.txt", "c.txt"),
            reg.delete_path("c.txt"),
        ]

        self.assertTrue(tests_result.requires_approval)
        self.assertTrue(command_ok.ok)
        self.assertEqual(read_only_failed.status, "failed")
        self.assertTrue(mutation_results[0].requires_approval)
        self.assertTrue(all(item.ok for item in mutation_results[1:]))

    def test_working_directory_policy_callbacks_and_persistent_updates(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        first = root / "first"
        second = root / "second"
        project = root / "project"
        for path in (first, second, project):
            path.mkdir()
        store = ConversationScopeStore(root / "data")
        scope = store.create("tools-scope")
        resolver = MagicMock()
        resolver.conversation_scope = scope
        reg = _make_registry(
            filesystem_scope_resolver=resolver,
            conversation_scope_store=store,
            live_file_search_service=MagicMock(),
        )

        pending = reg.add_working_directory(str(first))
        added = reg.add_working_directory(str(first), approved=True)
        resolver.conversation_scope = store.load("tools-scope")
        additional = reg.add_working_directory(str(second), approved=True)
        resolver.conversation_scope = store.load("tools-scope")
        opened = reg.open_as_project(str(project), approved=True)

        self.assertTrue(pending.requires_approval)
        self.assertTrue(added.ok and additional.ok and opened.ok)
        restored = store.load("tools-scope")
        self.assertEqual(restored.primary_working_directory, project.resolve())
        self.assertIn(second.resolve(), restored.additional_working_directories)

        callback = MagicMock(return_value="callback ok")
        resolver.conversation_scope = restored.with_permission_mode(
            PermissionMode.AUTOMATIC,
            warning_accepted=True,
        )
        callback_reg = _make_registry(
            filesystem_scope_resolver=resolver,
            conversation_scope_store=store,
            live_file_search_service=MagicMock(),
            add_working_directory_callback=callback,
        )
        automatic = callback_reg.add_working_directory(str(first))
        self.assertTrue(automatic.ok)
        callback.assert_called_once_with(first.resolve())

    def test_permission_modes_cover_patch_delete_rename_rollback_and_restore(self) -> None:
        root = Path(enter_context(self, TemporaryDirectory()))
        ctx = MagicMock()
        ctx.profile.root_path = root
        ctx.profile.data_dir.parent.name = ".chatbot_data"
        resolver = MagicMock()
        resolver.conversation_scope = SimpleNamespace(permission_mode=PermissionMode.AUTOMATIC)
        patcher = MagicMock()
        from nexo.agent_action_patching import assess_patch_permission
        from nexo.risk_policy import RiskClass, RiskDecision

        patcher.assess.return_value = RiskDecision(
            risk_class=RiskClass.FILE_WRITE,
            confirmation_policy="confirm",
            confirmation_token="",
            reason="",
        )
        patcher._canonicalize_patch.side_effect = lambda p: p
        patcher.project_context = ctx
        patcher.snapshot.return_value = SimpleNamespace(paths=("x.py",))
        patcher.apply.return_value = SimpleNamespace(applied_paths=["x.py"])
        patcher.restore.return_value = SimpleNamespace(applied_paths=["x.py"])
        patcher.restore_patch_by_id.return_value = (SimpleNamespace(applied_paths=["x.py"]), "")
        reg = _make_registry(project_context=ctx, patcher=patcher, filesystem_scope_resolver=resolver)
        create_patch = _make_patch("x.py")
        delete_patch = PendingPatch(changes=(ProposedFileChange(path="x.py", content="", operation="delete"),))
        rename_patch = PendingPatch(
            changes=(ProposedFileChange(path="x.py", content="", operation="rename", new_path="y.py"),)
        )

        self.assertTrue(reg.apply_patch(create_patch).ok)
        self.assertIsNotNone(assess_patch_permission(patcher, delete_patch, resolver)[1])
        self.assertIsNotNone(assess_patch_permission(patcher, rename_patch, resolver)[1])
        self.assertTrue(reg.rollback_patch().ok)
        self.assertTrue(reg.restore_patch(patch_id="patch-1").ok)

        resolver.conversation_scope = SimpleNamespace(permission_mode=PermissionMode.ASK)
        self.assertEqual(reg.rollback_patch().blocked_reason, "confirm_strict_token_required")
        self.assertEqual(
            reg.restore_patch(patch_id="patch-1").blocked_reason,
            "confirm_strict_token_required",
        )


class TestExpandDependencies(unittest.TestCase):
    def test_returns_dependencies(self) -> None:
        reg = _make_registry()
        snapshot = MagicMock()
        entry = MagicMock()
        entry.dependencies = ["chatbot/models.py"]
        snapshot.by_path.return_value = {"chatbot/core.py": entry}
        reg.inventory.refresh.return_value = snapshot
        result = reg.expand_dependencies("chatbot/core.py")
        self.assertEqual(result.status, "ok")
        self.assertIn("chatbot/models.py", result.output)

    def test_missing_path_returns_empty(self) -> None:
        reg = _make_registry()
        snapshot = MagicMock()
        snapshot.by_path.return_value = {}
        reg.inventory.refresh.return_value = snapshot
        result = reg.expand_dependencies("nonexistent.py")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.artifacts["dependencies"], [])


class TestReadRelatedTests(unittest.TestCase):
    def test_no_path_returns_all(self) -> None:
        reg = _make_registry()
        snapshot = MagicMock()
        snapshot.tests = ["tests/test_a.py", "tests/test_b.py"]
        reg.inventory.refresh.return_value = snapshot
        result = reg.read_related_tests()
        self.assertEqual(result.status, "ok")
        self.assertIn("tests/test_a.py", result.output)

    def test_with_path_filters(self) -> None:
        reg = _make_registry()
        snapshot = MagicMock()
        snapshot.tests = ["tests/test_core.py", "tests/test_session.py"]
        reg.inventory.refresh.return_value = snapshot
        result = reg.read_related_tests("chatbot/core.py")
        self.assertEqual(result.status, "ok")
        self.assertIn("test_core", result.output)


class TestRunTests(unittest.TestCase):
    def test_no_tests_dir(self) -> None:
        reg = _make_registry()
        reg.shell_runner.prepare_internal_test_action.return_value = None
        result = reg.run_tests()
        self.assertEqual(result.status, "ok")
        self.assertTrue(result.artifacts.get("skipped"))

    def test_requires_confirmation(self) -> None:
        reg = _make_registry()
        pending = MagicMock()
        pending.requires_confirmation = True
        pending.risk_class = "SANDBOX"
        reg.shell_runner.prepare_internal_test_action.return_value = pending
        result = reg.run_tests()
        self.assertEqual(result.status, "blocked")
        self.assertTrue(result.requires_approval)

    def test_runs_ok(self) -> None:
        reg = _make_registry()
        pending = MagicMock()
        pending.requires_confirmation = False
        reg.shell_runner.prepare_internal_test_action.return_value = pending
        cmd_result = MagicMock()
        cmd_result.returncode = 0
        cmd_result.command_text = "pytest"
        cmd_result.render.return_value = "1 passed"
        reg.shell_runner.execute.return_value = cmd_result
        result = reg.run_tests()
        self.assertEqual(result.status, "ok")

    def test_runs_failed(self) -> None:
        reg = _make_registry()
        pending = MagicMock()
        pending.requires_confirmation = False
        reg.shell_runner.prepare_internal_test_action.return_value = pending
        cmd_result = MagicMock()
        cmd_result.returncode = 1
        cmd_result.command_text = "pytest"
        cmd_result.render.return_value = "1 failed"
        reg.shell_runner.execute.return_value = cmd_result
        result = reg.run_tests()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.blocked_reason, "tests_failed")


class TestRunReadOnlyCommand(unittest.TestCase):
    def test_blocked_if_requires_confirmation(self) -> None:
        reg = _make_registry()
        pending = MagicMock()
        pending.requires_confirmation = True
        pending.risk_class = "CONFIRM"
        pending.confirmation_policy = "confirm"
        reg.shell_runner.prepare_command.return_value = pending
        result = reg.run_read_only_command("rm -rf /")
        self.assertEqual(result.status, "blocked")
        self.assertTrue(result.requires_approval)

    def test_executes_safely(self) -> None:
        reg = _make_registry()
        pending = PendingAction(description="ls", argv=["git", "status"], cwd=".", requires_confirmation=False)
        reg.shell_runner.prepare_command.return_value = pending
        cmd_result = MagicMock()
        cmd_result.returncode = 0
        cmd_result.command_text = "ls"
        cmd_result.render.return_value = "file.py"
        reg.shell_runner.execute.return_value = cmd_result
        result = reg.run_read_only_command("ls")
        self.assertEqual(result.status, "ok")


class TestProposePatch(unittest.TestCase):
    def test_no_patch_extracted_blocked(self) -> None:
        reg = _make_registry()
        reg.patcher.extract.return_value = None
        result = reg.propose_patch(response_text="no code here")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "no_patch")

    def test_with_pending_patch(self) -> None:
        reg = _make_registry()
        patch = _make_patch()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        reg.patcher.assess.return_value = decision
        result = reg.propose_patch(pending_patch=patch)
        self.assertEqual(result.status, "ok")
        self.assertIn("pending_patch", result.artifacts)

    def test_with_response_text(self) -> None:
        reg = _make_registry()
        extracted = _make_patch()
        reg.patcher.extract.return_value = extracted
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        reg.patcher.assess.return_value = decision
        result = reg.propose_patch(response_text="```python\nx=1\n```")
        self.assertEqual(result.status, "ok")


class TestPreviewPatch(unittest.TestCase):
    def test_returns_diff(self) -> None:
        reg = _make_registry()
        reg.patcher.preview.return_value = "--- old\n+++ new"
        patch = _make_patch()
        result = reg.preview_patch(patch)
        self.assertEqual(result.status, "ok")
        self.assertIn("---", result.output)


class TestClassifyPatchRisk(unittest.TestCase):
    def test_returns_risk_class(self) -> None:
        reg = _make_registry()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        reg.patcher.assess.return_value = decision
        result = reg.classify_patch_risk(_make_patch())
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.artifacts["risk_class"], "FILE_WRITE")


class TestApplyPatch(unittest.TestCase):
    def test_confirm_strict_requires_exact_token_even_when_approved(self) -> None:
        reg = _make_registry()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "confirm_strict"
        decision.confirmation_token = ".env"
        reg.patcher.assess.return_value = decision

        result = reg.apply_patch(_make_patch(), approved=True)

        self.assertEqual(result.status, "blocked")
        self.assertTrue(result.requires_approval)
        self.assertEqual(result.blocked_reason, "confirm_strict_token_required")
        reg.patcher.apply.assert_not_called()

    def test_rollback_on_verification_failure(self) -> None:
        reg = _make_registry()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        reg.patcher.assess.return_value = decision
        snapshot = MagicMock()
        reg.patcher.snapshot.return_value = snapshot
        applied = MagicMock()
        applied.applied_paths = ["x.py"]
        reg.patcher.apply.return_value = applied
        restored = MagicMock()
        restored.applied_paths = ["x.py"]
        reg.patcher.restore.return_value = restored
        verifier = MagicMock()
        report = MagicMock()
        report.passed = False
        report.structural.status = "FAIL"
        report.semantic.status = "FAIL"
        report.semantic.attempted = False
        verifier.verify.return_value = report
        reg.verifier = verifier
        result = reg.apply_patch(_make_patch(), approved=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.blocked_reason, "verification_failed")

    def test_apply_succeeds(self) -> None:
        reg = _make_registry()
        decision = MagicMock()
        decision.risk_class.value = "FILE_WRITE"
        decision.confirmation_policy = "auto_approve"
        decision.confirmation_token = ""
        reg.patcher.assess.return_value = decision
        snapshot = MagicMock()
        reg.patcher.snapshot.return_value = snapshot
        applied = MagicMock()
        applied.applied_paths = ["x.py"]
        reg.patcher.apply.return_value = applied
        snapshot2 = MagicMock()
        reg.inventory.refresh.return_value = snapshot2
        result = reg.apply_patch(_make_patch(), approved=True)
        self.assertEqual(result.status, "ok")


class TestRollbackPatch(unittest.TestCase):
    def test_requires_approval(self) -> None:
        reg = _make_registry()
        result = reg.rollback_patch()
        self.assertEqual(result.status, "blocked")
        self.assertTrue(result.requires_approval)
        self.assertEqual(result.blocked_reason, "rollback_requires_approval")

    def test_no_snapshot_blocked_after_approval(self) -> None:
        reg = _make_registry()
        result = reg.rollback_patch(approved=True)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "no_snapshot")

    def test_accepts_confirmation_token_from_transport_layers(self) -> None:
        reg = _make_registry()
        result = reg.rollback_patch(approved=True, confirmation_token="rollback")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "no_snapshot")

    def test_rollback_ok(self) -> None:
        reg = _make_registry()
        from nexo.patcher import PatchSnapshot

        # Create a fake snapshot
        reg._last_snapshot = MagicMock(spec=PatchSnapshot)
        restored = MagicMock()
        restored.applied_paths = ["x.py"]
        reg.patcher.restore.return_value = restored
        result = reg.rollback_patch(approved=True)
        self.assertEqual(result.status, "ok")


class TestRepairPatch(unittest.TestCase):
    def test_returns_blocked(self) -> None:
        reg = _make_registry()
        result = reg.repair_patch()
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "repair_requires_mission_context")


class TestVerifyPatch(unittest.TestCase):
    def test_no_verifier_blocked(self) -> None:
        reg = _make_registry(verifier=None)
        result = reg.verify_patch(["x.py"])
        self.assertEqual(result.status, "blocked")

    def test_verify_passed(self) -> None:
        reg = _make_registry()
        verifier = MagicMock()
        report = MagicMock()
        report.passed = True
        report.structural.status = "PASS"
        report.semantic.status = "PASS"
        report.semantic.attempted = True
        verifier.verify.return_value = report
        reg.verifier = verifier
        result = reg.verify_patch(["x.py"])
        self.assertEqual(result.status, "ok")

    def test_verify_failed(self) -> None:
        reg = _make_registry()
        verifier = MagicMock()
        report = MagicMock()
        report.passed = False
        report.structural.status = "FAIL"
        report.semantic.status = "SKIP"
        report.semantic.attempted = False
        verifier.verify.return_value = report
        reg.verifier = verifier
        result = reg.verify_patch(["x.py"])
        self.assertEqual(result.status, "failed")


class TestSummarizeChanges(unittest.TestCase):
    def test_returns_paths(self) -> None:
        reg = _make_registry()
        result = reg.summarize_changes(["x.py", "y.py"])
        self.assertEqual(result.status, "ok")
        self.assertIn("x.py", result.output)


class TestSummarizeValidation(unittest.TestCase):
    def test_pass(self) -> None:
        reg = _make_registry()
        result = reg.summarize_validation("pytest", 0)
        self.assertEqual(result.status, "ok")
        self.assertIn("PASS", result.output)

    def test_fail(self) -> None:
        reg = _make_registry()
        result = reg.summarize_validation("pytest", 1)
        self.assertEqual(result.status, "failed")
        self.assertIn("FAIL", result.output)


class TestFinalReport(unittest.TestCase):
    def test_returns_summary(self) -> None:
        reg = _make_registry()
        result = reg.final_report("All done!", "completed")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.output, "All done!")


class TestRelHelper(unittest.TestCase):
    def test_relative_path(self) -> None:
        ctx = MagicMock()
        ctx.profile.root_path = Path("/project").resolve()
        target = Path("/project/chatbot/core.py").resolve()
        result = _rel(ctx, target)
        self.assertEqual(result, "chatbot/core.py")

    def test_outside_root_returns_str(self) -> None:
        ctx = MagicMock()
        ctx.profile.root_path = Path("/project").resolve()
        outside = Path("/tmp/other.py").resolve()
        result = _rel(ctx, outside)
        self.assertIsInstance(result, str)


class TestSafeAutoPatchAllowed(unittest.TestCase):
    def test_auto_approve_policy(self) -> None:
        patch = _make_patch()
        decision = MagicMock()
        decision.confirmation_policy = "auto_approve"
        self.assertTrue(_safe_auto_patch_allowed(patch, decision))

    def test_delete_operation_not_allowed(self) -> None:
        change = ProposedFileChange(path="x.py", content="", operation="delete")
        patch = PendingPatch(changes=(change,))
        decision = MagicMock()
        decision.confirmation_policy = "confirm"
        decision.risk_class.value = "FILE_WRITE"
        # Incluso bajo el perfil mas permisivo, un delete nunca se auto-aplica.
        self.assertFalse(_safe_auto_patch_allowed(patch, decision, risk_profile="developer"))

    def test_unsafe_risk_class_not_allowed(self) -> None:
        patch = _make_patch()
        decision = MagicMock()
        decision.confirmation_policy = "confirm"
        decision.risk_class.value = "SHELL_UNSAFE"
        self.assertFalse(_safe_auto_patch_allowed(patch, decision, risk_profile="developer"))

    def test_file_write_replace_allowed_under_permissive_profile(self) -> None:
        patch = _make_patch()
        decision = MagicMock()
        decision.confirmation_policy = "confirm"
        decision.risk_class.value = "FILE_WRITE"
        # Bajo perfil 'developer' un FILE_WRITE replace 'confirm' se auto-aplica.
        self.assertTrue(_safe_auto_patch_allowed(patch, decision, risk_profile="developer"))

    def test_file_write_confirm_requires_approval_under_safe_profile(self) -> None:
        patch = _make_patch()
        decision = MagicMock()
        decision.confirmation_policy = "confirm"
        decision.risk_class.value = "FILE_WRITE"
        # En safe_auto (default) un 'confirm' NO se auto-aplica: exige aprobacion.
        self.assertFalse(_safe_auto_patch_allowed(patch, decision, risk_profile="safe_auto"))
        self.assertFalse(_safe_auto_patch_allowed(patch, decision))


class TestVerificationArtifact(unittest.TestCase):
    def test_extracts_fields(self) -> None:
        report = MagicMock()
        report.passed = True
        report.structural.status = "PASS"
        report.semantic.status = "PASS"
        report.semantic.attempted = True
        result = _verification_artifact(report)
        self.assertTrue(result["passed"])
        self.assertEqual(result["structural"], "PASS")


if __name__ == "__main__":
    unittest.main()
