from __future__ import annotations

import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.commands import CommandContext, LocalCommandHandler
from nexo.contracts import TaskRuntimeState
from nexo.inventory import ProjectInventory
from nexo.learning import LearningProfile
from nexo.modes import DEFAULT_MODE
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.post_patch import PostPatchReport, SemanticVerification, StructuralVerification
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"commands-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "tests" / "test_smoke.py").write_text(
            (
                "import unittest\n\n"
                "class SmokeTests(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertTrue(True)\n"
            ),
            encoding="utf-8",
        )
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        self.inventory.refresh()
        self.context = CommandContext(
            project_context=self.project_context,
            inventory=self.inventory,
            activity_logger=ActivityLogger(self.project_context.profile.log_file),
            shell_runner=SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=5),
            patcher=RepoPatcher(self.project_context),
            current_mode=DEFAULT_MODE,
            last_task_state=None,
            pending_action=None,
            pending_patch=None,
            max_file_read_chars=4000,
            max_command_output_chars=2000,
        )
        self.handler = LocalCommandHandler()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_removed_operational_commands_redirect_to_natural_language_surface(self) -> None:
        for command in (
            "/mode depuracion",
            "/open example.py",
            "/run git status",
            "/inventory",
            "/apply",
            "/repair",
            "/task",
            "/bench debug_import_error",
            "/research por que falla retrieval",
            "/report router",
            "/read-clipboard",
        ):
            with self.subTest(command=command):
                result = self.handler.try_handle(command, self.context)
                self.assertTrue(result.handled)
                message = result.user_message or ""
                self.assertTrue(
                    "Ya no necesitas" in message
                    or "lenguaje natural" in message
                    or "fuera de la interfaz" in message
                    or "sensible" in message,
                    message,
                )

    def test_effort_command_updates_session_override(self) -> None:
        result = self.handler.try_handle("/effort xhigh", self.context)

        self.assertTrue(result.handled)
        self.assertEqual(result.reasoning_effort_override, "xhigh")

    def test_status_command_returns_compact_runtime_snapshot(self) -> None:
        profile = LearningProfile.empty()
        profile.module_risk_scores["chatbot/router.py"] = 0.91
        profile.module_risk_scores["chatbot/storage.py"] = 0.66
        context = replace(
            self.context,
            last_task_state=TaskRuntimeState(status="running", current_step="respond", loop_iteration=2),
            embedding_status="sentence-transformers activo",
            pipeline=MagicMock(
                runtime_snapshot=MagicMock(
                    return_value={
                        "read_cache_entries": 4,
                        "deep_analysis_cached": True,
                        "deep_analysis_cache_age_seconds": 12.0,
                        "plan_approval_counts": {"generate_module": 2},
                    }
                )
            ),
            context_drift=MagicMock(check_drift=MagicMock(return_value=("chatbot/router.py",))),
            workflow_store=MagicMock(read_all=MagicMock(return_value=[{"plan_approval_required": True}])),
            learning_runtime=MagicMock(refresh=MagicMock(return_value=MagicMock(profile=profile))),
            session_turn_count=7,
        )

        result = self.handler.try_handle("/status", context)

        self.assertTrue(result.handled)
        self.assertIn("Estado del sistema", result.user_message or "")
        self.assertIn("Cache pipeline: lecturas=4, deep=warm (12.0s)", result.user_message or "")
        self.assertIn("chatbot/router.py (0.91)", result.user_message or "")
        self.assertIn("generate_module:2", result.user_message or "")
        self.assertIn("Reasoning: show=off, override=none", result.user_message or "")
        self.assertLessEqual(len((result.user_message or "").splitlines()), 10)

    def test_discovers_workspace_plugins_before_redirecting_unknown_slash_commands(self) -> None:
        plugin_dir = self.root / "chatbot_plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        (plugin_dir / "echo_plugin.py").write_text(
            (
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'echo',\n"
                "    'version': '1.0.0',\n"
                "    'description': 'Echo command',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/ping'],\n"
                "    'requires': [],\n"
                "}\n\n"
                "class EchoPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        if user_input.strip() == '/ping':\n"
                "            return CommandResult(handled=True, user_message='pong')\n"
                "        return CommandResult(handled=False)\n\n"
                "PLUGIN_CLASS = EchoPlugin\n"
            ),
            encoding="utf-8",
        )

        handler = LocalCommandHandler.discover(self.root, load_workspace_plugins=True)
        result = handler.try_handle("/ping", self.context)

        self.assertTrue(result.handled)
        self.assertEqual(result.user_message, "pong")
        self.assertFalse(handler.load_errors)

    def test_approve_writes_pending_patch(self) -> None:
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="example.py",
                    content="print('adios')\n",
                    language="python",
                ),
            )
        )
        context = replace(self.context, pending_patch=pending_patch)

        result = self.handler.try_handle("/approve", context)

        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_patch)
        self.assertTrue(result.refresh_inventory)
        self.assertEqual(result.invalidate_paths, ("example.py",))
        self.assertIn("Patch aplicado", result.user_message or "")
        self.assertIn("Tests automaticos: OK", result.user_message or "")
        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), "print('adios')\n")

    def test_approve_rolls_back_when_structural_verification_fails(self) -> None:
        original = (self.root / "example.py").read_text(encoding="utf-8")
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="example.py",
                    content="def broken(:\n    pass\n",
                    language="python",
                ),
            )
        )
        context = replace(
            self.context,
            last_task_state=TaskRuntimeState(
                status="awaiting_patch_confirmation",
                current_step="review",
                loop_iteration=1,
                read_paths=("example.py",),
            ),
            pending_patch=pending_patch,
        )

        result = self.handler.try_handle("/approve", context)

        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_patch)
        self.assertTrue(result.refresh_inventory)
        self.assertEqual(result.invalidate_paths, ("example.py",))
        self.assertIn("revertido automaticamente", result.user_message or "")
        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), original)
        self.assertIsNotNone(result.task_state)
        self.assertEqual(result.task_state.status, "rolled_back")

    def test_failed_patch_reports_rollback_without_followup(self) -> None:
        (self.root / "subject.py").write_text("def value():\n    return 1\n", encoding="utf-8")
        original = (self.root / "subject.py").read_text(encoding="utf-8")
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="subject.py",
                    content="def value():\n    return 2\n",
                    language="python",
                ),
            )
        )
        context = replace(
            self.context,
            last_task_state=TaskRuntimeState(
                status="awaiting_patch_confirmation",
                current_step="review",
                loop_iteration=1,
                read_paths=("subject.py",),
            ),
            pending_patch=pending_patch,
        )

        with patch(
            "nexo.commands.builtin.PostPatchVerifier.verify",
            return_value=PostPatchReport(
                structural=StructuralVerification(status="PASS"),
                semantic=SemanticVerification(
                    status="FAIL",
                    attempted=True,
                    detail="FAIL: test_storage\nAssertionError: boom",
                    returncode=1,
                ),
            ),
        ):
            result = self.handler.try_handle("/approve", context)

        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_patch)
        self.assertIn("Verificacion semantica: FAIL", result.user_message or "")
        self.assertIsNone(result.inject_followup)
        self.assertEqual((self.root / "subject.py").read_text(encoding="utf-8"), original)
        self.assertIsNotNone(result.task_state)
        self.assertEqual(result.task_state.status, "rolled_back")

    def test_doctor_reports_ollama_and_cloud_status(self) -> None:
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"models": [{"name": "llama3:latest"}]}

        with patch("nexo.commands.builtin.requests.get", return_value=response) as mocked_get:
            result = self.handler.try_handle("/doctor", self.context)

        self.assertTrue(result.handled)
        self.assertIn("Ollama:", result.user_message or "")
        self.assertIn("Modelo configurado:", result.user_message or "")
        self.assertIn("Cloud fallback:", result.user_message or "")
        self.assertIn("Plugins:", result.user_message or "")
        self.assertIn("Embeddings:", result.user_message or "")
        self.assertEqual(mocked_get.call_args.kwargs["timeout"], 1.0)

    def test_doctor_command_includes_graph_snapshot_from_patcher(self) -> None:
        class _Graph:
            def stats(self):
                return {
                    "backend": "DictGraphBackend",
                    "ready": True,
                    "building": False,
                    "build_aborted": False,
                    "truncated": False,
                    "node_count": 3,
                    "edge_count": 2,
                    "files_tracked": 1,
                }

        self.context.patcher.code_graph = _Graph()  # type: ignore[assignment]
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"models": [{"name": "llama3:latest"}]}

        with patch("nexo.commands.builtin.requests.get", return_value=response):
            result = self.handler.try_handle("/doctor", self.context)

        self.assertTrue(result.handled)
        self.assertIn("[OK] Graph layer activo", result.user_message or "")
        self.assertIn("Graph layer activo", result.user_message or "")

    def test_doctor_reports_quarantined_plugins(self) -> None:
        context = replace(
            self.context,
            command_plugin_diagnostics=("Plugin en cuarentena 'bad.py': no pudo cargarse (boom)",),
        )

        result = self.handler.try_handle("/doctor", context)

        self.assertTrue(result.handled)
        self.assertIn("Plugins en cuarentena: 1", result.user_message or "")


if __name__ == "__main__":
    unittest.main()
