from __future__ import annotations

import os
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.agent_actions import AgentAction
from nexo.agent_runtime import AgentRuntime
from nexo.commands import CommandContext, LocalCommandHandler
from nexo.event_bus import EventBus
from nexo.inventory import ProjectInventory
from nexo.jobs import JobStatus
from nexo.modes import DEFAULT_MODE
from nexo.operational_memory import OperationalMemory
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import PendingAction, SafeShellRunner, ShellExecutionResult


class AgentCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"agent-commands-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text("print('commands')\n", encoding="utf-8")
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        self.inventory.refresh()
        self.event_bus = EventBus.for_data_dir(self.project_context.profile.data_dir)
        self.operational_memory = OperationalMemory.for_data_dir(self.project_context.profile.data_dir)
        self.runtime = AgentRuntime.for_project(
            project_root=self.project_context.profile.root_path,
            data_dir=self.project_context.profile.data_dir,
            event_bus=self.event_bus,
            operational_memory=self.operational_memory,
        )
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
            agent_runtime=self.runtime,
            event_bus=self.event_bus,
            operational_memory=self.operational_memory,
        )
        self.handler = LocalCommandHandler()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_status_includes_runtime_snapshot(self) -> None:
        self.runtime.create_job(kind="debug", objective="Queued job", input_query="debug")

        result = self.handler.try_handle("/status", self.context)

        self.assertTrue(result.handled)
        self.assertIn("Runtime:", result.user_message or "")
        self.assertIn("queued=1", result.user_message or "")

    def test_status_includes_operator_panel_for_active_mission(self) -> None:
        action = AgentAction(action_type="read_file", args={"path": "app.py"})
        job = self.runtime.create_job(
            kind="debug",
            objective="Revisar app",
            input_query="app",
            artifacts={"actions": [action.to_dict()]},
            affected_paths=("app.py",),
        )
        self.runtime.active_job_id = job.job_id

        result = self.handler.try_handle("/status", self.context)

        self.assertTrue(result.handled)
        self.assertIn("Mision activa", result.user_message or "")
        self.assertIn("Revisar app", result.user_message or "")
        self.assertIn("next=read_file", result.user_message or "")

    def test_help_mentions_public_surface_only(self) -> None:
        help_result = self.handler.try_handle("/help", self.context)
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")

        self.assertTrue(help_result.handled)
        for command in ("/status", "/cancel", "/approve", "/effort", "/doctor", "/dream-status"):
            self.assertIn(command, help_result.user_message or "")
            self.assertIn(command, readme)
        for removed in ("/tick", "/jobs", "/job <id>", "/approvals", "/patch", "/repair", "NEXO_DEV_COMMANDS"):
            self.assertNotIn(removed, help_result.user_message or "")

    def test_public_handler_accepts_exact_strict_patch_token(self) -> None:
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="print('strict-public')\n",
                    language="python",
                ),
            ),
            confirmation_policy="confirm_strict",
            confirmation_token="apply secret patch",
        )
        context = replace(self.context, pending_patch=pending_patch)

        result = self.handler.try_handle("apply secret patch", context)

        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_patch)
        self.assertIn("Patch aplicado correctamente", result.user_message or "")
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), "print('strict-public')\n")

    def test_public_handler_accepts_exact_strict_action_token(self) -> None:
        shell_runner = SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=5)
        shell_runner.execute = lambda action: ShellExecutionResult(
            command_text=" ".join(action.argv),
            stdout="ok",
            stderr="",
            returncode=0,
        )
        pending_action = PendingAction(
            description="Accion sensible de prueba",
            argv=["python", "app.py"],
            cwd=str(self.project_context.profile.root_path),
            requires_confirmation=True,
            risk_class="SHELL_UNSAFE",
            confirmation_policy="confirm_strict",
            confirmation_token="dependency operation",
        )
        context = replace(self.context, shell_runner=shell_runner, pending_action=pending_action)

        result = self.handler.try_handle("dependency operation", context)

        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_action)
        self.assertIn("Comando: python app.py", result.user_message or "")

    def test_dream_status_reports_scheduler_snapshot(self) -> None:
        context = replace(
            self.context,
            dream_status={
                "due": True,
                "reasons": ["sin dream previo"],
                "last_dream_at": "",
                "last_dream_turn": 0,
                "turn_interval": 10,
                "interval_seconds": 14400,
                "turns_until_due": 0,
                "seconds_until_due": 0,
                "dream_file": str(self.project_context.profile.dream_file),
                "meta_reflection_file": str(self.project_context.profile.meta_reflection_file),
            },
        )

        result = self.handler.try_handle("/dream-status", context)

        self.assertTrue(result.handled)
        self.assertIn("Estado Auto Dream", result.user_message or "")
        self.assertIn("Due ahora: si", result.user_message or "")

    def test_removed_commands_redirect_even_when_dev_env_is_set(self) -> None:
        with patch.dict(os.environ, {"NEXO_DEV_COMMANDS": "1"}):
            handler = LocalCommandHandler()

        open_result = handler.try_handle("/open app.py", self.context)
        patch_result = handler.try_handle("/patch", self.context)
        run_result = handler.try_handle("/run python -m unittest discover -s tests -v", self.context)
        inventory_result = handler.try_handle("/inventory", self.context)

        self.assertIn("Ya no necesitas abrir archivos manualmente", open_result.user_message or "")
        self.assertIn("Ya no necesitas usar /patch", patch_result.user_message or "")
        self.assertIn("Ya no necesitas ejecutar tests", run_result.user_message or "")
        self.assertIn("Ya no necesitas usar /inventory", inventory_result.user_message or "")

    def test_approve_command_resumes_job(self) -> None:
        job = self.runtime.create_job(
            kind="patch", objective="Approve command", input_query="patch", requires_approval=True
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.runtime.job_store.save(job)

        result = self.handler.try_handle(f"/approve {job.job_id[:12]}", self.context)

        self.assertTrue(result.handled)
        self.assertIn("Job aprobado", result.user_message or "")
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.RUNNING.value)

    def test_approve_command_does_not_auto_inject_strict_job_token(self) -> None:
        job = self.runtime.create_job(
            kind="patch", objective="Strict approve command", input_query="patch", requires_approval=True
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        job = job.with_runtime_payload(
            pending_patch={
                "changes": [{"path": ".env", "content": "TOKEN=x"}],
                "confirmation_policy": "confirm_strict",
                "confirmation_token": ".env",
            }
        )
        self.runtime.job_store.save(job)

        result = self.handler.try_handle(f"/approve {job.job_id[:12]}", self.context)

        self.assertTrue(result.handled)
        self.assertIn("confirmacion estricta", result.user_message or "")
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.AWAITING_APPROVAL.value)

        result = self.handler.try_handle(f"/approve {job.job_id[:12]} .env", self.context)
        self.assertTrue(result.handled)
        self.assertIn("Job aprobado", result.user_message or "")
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.RUNNING.value)

    def test_cancel_cancels_active_job_waiting_for_user_when_session_is_empty(self) -> None:
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="print('from-job')\n",
                    language="python",
                ),
            ),
            origin_request="patch app.py",
        )
        job = self.runtime.create_job(kind="patch", objective="Cancel from session bridge", input_query="patch")
        job = job.with_runtime_payload(pending_patch=pending_patch.to_dict(), affected_paths=pending_patch.paths)
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.runtime.job_store.save(job)
        self.runtime.active_job_id = job.job_id

        result = self.handler.try_handle("/cancel", self.context)

        self.assertTrue(result.handled)
        self.assertIn("Job pendiente cancelado", result.user_message or "")
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.CANCELLED.value)


if __name__ == "__main__":
    unittest.main()
