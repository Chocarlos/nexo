"""GAP-NEXO-003/014: Console CLI operacional (lanzar/revisar misiones in-process).

Prueba el path REAL (sin HTTP/token): parse de args, creacion de mision con
contexto + modelo/effort que el job realmente lleva, diff view, reporte, y el
dispatch del comando /mission. El nombre de la superficie es "Console" (neutro).
"""

from __future__ import annotations

import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from nexo import console_cli
from nexo.activity import ActivityLogger
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry
from nexo.validator import ResponseValidator


class ConsoleCliTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"console-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "app.py").write_text("def value():\n    return 1\n", encoding="utf-8")
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        self.inventory.refresh()
        self.patcher = RepoPatcher(self.project_context)
        self.shell_runner = SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=20)
        self.validator = ResponseValidator(
            project_context=self.project_context, inventory=self.inventory, patcher=self.patcher
        )
        self.registry = AgentToolRegistry(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
            shell_runner=self.shell_runner,
            verifier=PostPatchVerifier(
                inventory=self.inventory,
                validator=self.validator,
                shell_runner=self.shell_runner,
                activity_logger=ActivityLogger(self.project_context.profile.log_file),
            ),
        )
        self.runtime = AgentRuntime(
            job_store=JobStore(self.project_context.profile.data_dir / "jobs"),
            executor=JobExecutor(),
            data_dir=self.project_context.profile.data_dir,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # -- parse --------------------------------------------------------------- #

    def test_parse_flags_and_mentions(self) -> None:
        parsed = console_cli.parse_mission_args(
            '"arregla el bug" --model local_fast --effort high --worktree feature/x @file:app.py'
        )
        self.assertEqual(parsed["model_alias"], "local_fast")
        self.assertEqual(parsed["reasoning_effort"], "high")
        self.assertEqual(parsed["worktree_name"], "feature/x")
        self.assertFalse(parsed["autonomous"])
        self.assertIn("@file:app.py", parsed["text"])
        self.assertIn("arregla el bug", parsed["text"])

    def test_parse_auto_flag(self) -> None:
        parsed = console_cli.parse_mission_args("haz algo --auto")
        self.assertTrue(parsed["autonomous"])
        self.assertEqual(parsed["text"], "haz algo")

    def test_parse_fork_args(self) -> None:
        parsed = console_cli.parse_mission_fork_args("job_123 --worktree feature/x prueba alternativa")
        self.assertEqual(parsed["source_job_id"], "job_123")
        self.assertEqual(parsed["worktree_name"], "feature/x")
        self.assertEqual(parsed["objective"], "prueba alternativa")

    # -- new mission --------------------------------------------------------- #

    def test_new_mission_persists_objective_and_effort(self) -> None:
        job = console_cli.console_new_mission(
            self.runtime, self.registry, objective="arregla el login", reasoning_effort="high"
        )
        reloaded = self.runtime.get_job(job.job_id)
        self.assertEqual(reloaded.objective, "arregla el login")
        # effort tiene efecto real: se traduce a max_decision_steps (consumido por el executor).
        self.assertEqual(reloaded.artifacts.get("reasoning_effort"), "high")
        self.assertIn("max_decision_steps", reloaded.artifacts)

    def test_new_mission_invalid_model_rejected(self) -> None:
        with self.assertRaises(ValueError):
            console_cli.console_new_mission(
                self.runtime, self.registry, objective="x", model_alias="gpt-9000-no-existe"
            )

    def test_new_mission_invalid_effort_rejected(self) -> None:
        with self.assertRaises(ValueError):
            console_cli.console_new_mission(self.runtime, self.registry, objective="x", reasoning_effort="turbo")

    def test_new_mission_attaches_file_context(self) -> None:
        job = console_cli.console_new_mission(
            self.runtime, self.registry, objective="revisa app", mentions="@file:app.py revisa app"
        )
        reloaded = self.runtime.get_job(job.job_id)
        ctx_ids = reloaded.artifacts.get("context_item_ids", [])
        self.assertTrue(ctx_ids)
        self.assertIn("context_preview", reloaded.artifacts)

    def test_new_mission_persists_worktree_name(self) -> None:
        job = console_cli.console_new_mission(
            self.runtime,
            self.registry,
            objective="aisla cambios",
            worktree_name="feature/x",
        )
        reloaded = self.runtime.get_job(job.job_id)
        self.assertEqual(reloaded.artifacts.get("worktree"), {"name": "feature-x"})

    def test_new_mission_rejects_unsafe_worktree_name(self) -> None:
        with self.assertRaises(ValueError):
            console_cli.console_new_mission(
                self.runtime,
                self.registry,
                objective="x",
                worktree_name="../escape",
            )

    def test_fork_mission_copies_safe_artifacts_only(self) -> None:
        source = console_cli.console_new_mission(
            self.runtime,
            self.registry,
            objective="corrige app",
            mentions="@file:app.py corrige app",
            reasoning_effort="high",
        )
        current = self.runtime.get_job(source.job_id)
        polluted_artifacts = dict(current.artifacts)
        polluted_artifacts["proposed_patch"] = {"changes": [{"path": "app.py", "content": "x"}]}
        polluted_artifacts["actions"] = [{"action_type": "apply_patch"}]
        self.runtime.job_store.update(current.with_runtime_payload(artifacts=polluted_artifacts))

        fork = console_cli.console_fork_mission(
            self.runtime,
            self.registry,
            source_job_id=source.job_id,
            worktree_name="feature/x",
        )
        reloaded = self.runtime.get_job(fork.job_id)

        self.assertNotEqual(reloaded.job_id, source.job_id)
        self.assertEqual(reloaded.objective, "corrige app")
        self.assertEqual(reloaded.artifacts["worktree"], {"name": "feature-x"})
        self.assertEqual(reloaded.artifacts["forked_from_job_id"], source.job_id)
        self.assertTrue(reloaded.artifacts["mission_fork"])
        self.assertEqual(reloaded.artifacts["reasoning_effort"], "high")
        self.assertIn("context_item_ids", reloaded.artifacts)
        self.assertNotIn("proposed_patch", reloaded.artifacts)
        self.assertNotIn("actions", reloaded.artifacts)

    def test_fork_mission_rejects_unsafe_worktree_name(self) -> None:
        source = console_cli.console_new_mission(self.runtime, self.registry, objective="x")
        with self.assertRaises(ValueError):
            console_cli.console_fork_mission(
                self.runtime,
                self.registry,
                source_job_id=source.job_id,
                worktree_name="../escape",
            )

    def test_report_path_empty_until_generated(self) -> None:
        job = console_cli.console_new_mission(self.runtime, self.registry, objective="x")
        self.assertEqual(console_cli.console_report_path(self.runtime, job.job_id), "")

    def test_diff_view_for_proposed_patch(self) -> None:
        job = console_cli.console_new_mission(self.runtime, self.registry, objective="x")
        # Inyecta un proposed_patch en los artifacts (simula lo que produce el runtime).
        current = self.runtime.get_job(job.job_id)
        self.runtime.job_store.update(
            current.with_runtime_payload(
                artifacts={
                    "proposed_patch": {
                        "changes": [
                            {"path": "app.py", "content": "def value():\n    return 2\n", "operation": "replace"}
                        ]
                    }
                }
            )
        )
        view = console_cli.console_diff(self.runtime, self.registry, job.job_id)
        self.assertTrue(view["has_changes"])
        self.assertEqual(view["files"][0]["path"], "app.py")

    # -- dispatch del comando ------------------------------------------------ #

    def _ctx(self):
        return SimpleNamespace(agent_runtime=self.runtime, tool_registry=self.registry)

    def _mark_terminal(self, job, status: str = "completed"):
        current = self.runtime.get_job(job.job_id)
        terminal = replace(current, status=status)
        self.runtime.job_store.update(terminal)
        return terminal

    def test_cleanup_worktree_plan_for_terminal_mission(self) -> None:
        job = console_cli.console_new_mission(
            self.runtime,
            self.registry,
            objective="aisla cambios",
            worktree_name="feature/x",
        )
        self._mark_terminal(job)

        plan = console_cli.console_cleanup_worktree_plan(self.runtime, self.registry, job.job_id)

        self.assertEqual(plan.action, "remove")
        self.assertEqual(plan.name, "feature-x")
        self.assertEqual(plan.argv[:3], ("git", "worktree", "remove"))
        self.assertTrue(plan.path.endswith(".worktrees\\feature-x") or plan.path.endswith(".worktrees/feature-x"))

    def test_cleanup_worktree_requires_mission_worktree(self) -> None:
        job = console_cli.console_new_mission(self.runtime, self.registry, objective="sin worktree")
        self._mark_terminal(job)

        with self.assertRaisesRegex(ValueError, "worktree gestionado"):
            console_cli.console_cleanup_worktree_plan(self.runtime, self.registry, job.job_id)

    def test_cleanup_worktree_rejects_active_mission(self) -> None:
        job = console_cli.console_new_mission(
            self.runtime,
            self.registry,
            objective="activa",
            worktree_name="feature/x",
        )

        with self.assertRaisesRegex(ValueError, "sigue activa"):
            console_cli.console_cleanup_worktree_plan(self.runtime, self.registry, job.job_id)

    def test_command_new_creates_mission(self) -> None:
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command(
            "/mission new arregla el login --effort high --worktree feature/x",
            "/mission new",
            self._ctx(),
        )
        self.assertTrue(result.handled)
        self.assertIn("Mision creada", result.user_message)
        self.assertIn("- worktree: feature-x", result.user_message)

    def test_command_fork_creates_mission(self) -> None:
        source = console_cli.console_new_mission(self.runtime, self.registry, objective="base")
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command(
            f"/mission fork {source.job_id} --worktree feature/x alternativa",
            "/mission fork",
            self._ctx(),
        )
        self.assertTrue(result.handled)
        self.assertIn("Fork de mision creado", result.user_message)
        self.assertIn(f"- origen: {source.job_id}", result.user_message)
        self.assertIn("- objetivo: alternativa", result.user_message)
        self.assertIn("- worktree: feature-x", result.user_message)

    def test_command_cleanup_prepares_strict_pending_action(self) -> None:
        job = console_cli.console_new_mission(
            self.runtime,
            self.registry,
            objective="aisla cambios",
            worktree_name="feature/x",
        )
        self._mark_terminal(job)
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command(
            f"/mission cleanup {job.job_id}",
            "/mission cleanup",
            self._ctx(),
        )

        self.assertTrue(result.handled)
        self.assertIsNotNone(result.pending_action)
        self.assertEqual(result.pending_action.argv[:3], ["git", "worktree", "remove"])
        self.assertEqual(result.pending_action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(result.pending_action.confirmation_policy, "confirm_strict")
        self.assertEqual(result.pending_action.confirmation_token, "git worktree")
        self.assertIn("Escribe exactamente: git worktree", result.user_message)

    def test_command_cleanup_unknown_job_reports_not_found(self) -> None:
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command("/mission cleanup job_nope", "/mission cleanup", self._ctx())
        self.assertIn("no encontrada", result.user_message)

    def test_command_models_lists_options(self) -> None:
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command("/mission models", "/mission models", self._ctx())
        self.assertIn("model_aliases", result.user_message)
        self.assertIn("efforts", result.user_message)

    def test_command_invalid_effort_reports_error(self) -> None:
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command("/mission new x --effort turbo", "/mission new", self._ctx())
        self.assertIn("Error", result.user_message)

    def test_command_diff_unknown_job(self) -> None:
        plugin = BuiltinCommandPlugin()
        result = plugin._mission_command("/mission diff job_nope", "/mission diff", self._ctx())
        self.assertIn("no encontrada", result.user_message)

    def test_command_help_without_runtime(self) -> None:
        plugin = BuiltinCommandPlugin()
        ctx = SimpleNamespace(agent_runtime=None, tool_registry=None)
        # 'models' no necesita runtime; 'new' si.
        result = plugin._mission_command("/mission new x", "/mission new", ctx)
        self.assertIn("runtime", result.user_message.lower())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
