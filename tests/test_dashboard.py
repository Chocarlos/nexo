from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import AgentAction
from nexo.agent_runtime import AgentRuntime
from nexo.dashboard import DashboardBuilder, render_dashboard_gate_html, render_dashboard_html
from nexo.job_memory import JobWorkingMemory, artifact_with_memory
from nexo.jobs import AgentJob, JobStatus
from nexo.metrics import MetricsCollector
from nexo.mission_mode import MissionMode
from nexo.reporting import ReportGenerator


class DashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"dashboard-{uuid4().hex}"
        self.data_dir = self.root / ".chatbot_data" / "project"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.data_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _view(self):
        metrics = MetricsCollector(data_dir=self.data_dir).collect()
        return DashboardBuilder(runtime=self.runtime, metrics=metrics, project_name="test-project").build()

    def test_dashboard_empty_state_is_complete(self) -> None:
        view = self._view()
        html = render_dashboard_html(view)

        self.assertEqual(view.runtime_health, "idle")
        self.assertEqual(view.project["workspace"], str(self.root.resolve()))
        self.assertEqual(view.project["data_dir"], str(self.data_dir.resolve()))
        self.assertIn("Sin mision activa", html)
        self.assertIn("Sin misiones registradas", html)
        self.assertIn("Sin reportes finales", html)

    def test_dashboard_payload_redacts_secret_shaped_tool_text(self) -> None:
        secret = "sk-proj-PR2distinctive_1234567890abcdef"
        self.runtime.create_job(kind="task", objective=f"inspeccionar salida token={secret}", input_query="local")
        payload = self._view().to_dict()
        self.assertNotIn(secret, str(payload))

    def test_dashboard_gate_does_not_embed_token_or_runtime_data(self) -> None:
        self.runtime.create_job(kind="task", objective="private dashboard objective", input_query="private")

        html = render_dashboard_gate_html()

        self.assertIn("Nexo Dashboard", html)
        self.assertIn('fetch("/dashboard"', html)
        self.assertIn('"Authorization": "Bearer " + token', html)
        self.assertIn('input.value = "";', html)
        self.assertIn("NexoDashboardAuth.setToken(token)", html)
        self.assertNotIn("sessionStorage", html)
        self.assertNotIn("localStorage", html)
        self.assertNotIn("nexo_token", html)
        self.assertNotIn("getItem", html)
        self.assertNotIn("setItem", html)
        self.assertNotIn("input.value = token", html)
        self.assertNotIn("private dashboard objective", html)
        self.assertNotIn("server-secret", html)

    def test_dashboard_uses_page_memory_token_for_data_fetches_and_links(self) -> None:
        html = render_dashboard_html(self._view())

        self.assertIn("let bearerToken = '';", html)
        self.assertIn("function setDashboardToken(value)", html)
        self.assertIn("window.NexoDashboardAuth", html)
        self.assertIn('data-api-link="/dashboard/data"', html)
        self.assertIn("'Authorization': 'Bearer ' + token", html)
        self.assertIn("apiGetJson('/dashboard/data')", html)
        self.assertNotIn("sessionStorage", html)
        self.assertNotIn("localStorage", html)
        self.assertNotIn("nexo_token", html)
        self.assertNotIn("getItem", html)
        self.assertNotIn("setItem", html)
        self.assertNotIn("input.value = token", html)
        self.assertNotIn("fetch('/dashboard/data')", html)
        self.assertNotIn('href="/dashboard/data"', html)

    def test_dashboard_renders_active_job_with_todos(self) -> None:
        job = self.runtime.create_job(
            kind="debug",
            objective="corrige bug",
            input_query="corrige bug",
            autonomous=True,
        )
        planned = job.transition_to(JobStatus.PLANNING.value)
        self.runtime.job_store.save(planned)
        self.runtime.active_job_id = planned.job_id

        view = self._view()
        html = render_dashboard_html(view)

        self.assertEqual(view.active_mission["job_id"], planned.job_id)
        self.assertIn("MissionTodo timeline", html)
        self.assertIn("Detectar tipo de tarea", html)
        self.assertIn("AUTONOMOUS", html)

    def test_dashboard_files_modified_comes_from_write_evidence(self) -> None:
        job = self.runtime.create_job(
            kind="debug",
            objective="blocked with target",
            input_query="blocked",
            affected_paths=("app.py",),
        )
        self.runtime.active_job_id = job.job_id

        view = self._view()

        self.assertEqual(view.active_mission["files_modified"], [])

        write_action = AgentAction(action_type="apply_patch")
        write_action = write_action.with_status("completed", result={"applied_paths": ["app.py"]})
        memory = JobWorkingMemory(job.job_id).add_action_result(write_action)
        self.runtime.job_store.save(job.with_runtime_payload(artifacts=artifact_with_memory(job, memory)))

        view = self._view()

        self.assertEqual(view.active_mission["files_modified"], ["app.py"])

    def test_dashboard_renders_blocked_completed_report_and_approval(self) -> None:
        blocked = self.runtime.create_job(kind="review", objective="blocked", input_query="blocked")
        blocked = blocked.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.BLOCKED.value, reason="needs input"
        )
        self.runtime.job_store.save(blocked)

        approval = self.runtime.create_job(
            kind="patch", objective="approval", input_query="approval", requires_approval=True
        )
        approval = approval.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.AWAITING_APPROVAL.value, reason="sensitive"
        )
        self.runtime.job_store.save(approval)

        completed = self.runtime.create_job(
            kind="build", objective="done", input_query="done", affected_paths=("app.py",)
        )
        completed = completed.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        completed = completed.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        report = ReportGenerator(data_dir=self.data_dir, workflow_store=None).generate_mission_report(completed)
        completed = completed.with_runtime_payload(
            artifacts={"mission_report_path": str(report), "mission_report_dir": str(report.parent)}
        )
        self.runtime.job_store.save(completed)

        view = self._view()
        html = render_dashboard_html(view)

        self.assertGreaterEqual(len(view.pending_approvals), 1)
        self.assertGreaterEqual(len(view.reports), 1)
        self.assertIn("Aprobaciones pendientes", html)
        self.assertIn("report.md", html)
        self.assertIn("blocked", html)

    def test_dashboard_escapes_malicious_html(self) -> None:
        job = self.runtime.create_job(
            kind="review",
            objective="<script>alert('x')</script>",
            input_query="x",
            artifacts={"mission_mode": MissionMode.REVIEW.value},
        )
        self.runtime.active_job_id = job.job_id

        html = render_dashboard_html(self._view())

        self.assertNotIn("<script>alert", html)
        self.assertIn("&lt;script&gt;alert", html)

    def test_dashboard_infers_mode_for_legacy_jobs(self) -> None:
        job = AgentJob.create(
            kind="review",
            objective="revisa arquitectura",
            input_query="revisa",
            artifacts={},
        )
        self.runtime.job_store.save(job)
        self.runtime.active_job_id = job.job_id

        view = self._view()

        self.assertEqual(view.active_mission["mode"], MissionMode.REVIEW.value)
        self.assertIn(MissionMode.REVIEW.value, render_dashboard_html(view))

    def test_dashboard_handles_many_jobs(self) -> None:
        for index in range(65):
            self.runtime.create_job(kind="task", objective=f"mission {index}", input_query=f"mission {index}")

        view = self._view()
        html = render_dashboard_html(view)

        self.assertEqual(len(view.recent_missions), 50)
        self.assertIn("Misiones recientes", html)
        self.assertIn("statusFilter", html)

    def test_dashboard_surfaces_worktree_cleanup_and_checkpoints(self) -> None:
        job = self.runtime.create_job(
            kind="task",
            objective="worktree mission",
            input_query="worktree mission",
            artifacts={
                "worktree": {"name": "feature-x"},
                "worktree_cleanup": {
                    "status": "pending_confirmation",
                    "name": "feature-x",
                    "risk_class": "SHELL_GIT_WRITE",
                    "confirmation_policy": "confirm_strict",
                    "confirmation_token": "git worktree",
                    "requires_confirmation": True,
                    "cleanup_available": True,
                },
            },
        )
        memory = JobWorkingMemory(job.job_id).add_checkpoint(
            phase="review",
            summary="verified worktree state",
            files_touched=("app.py",),
        )
        job = job.with_runtime_payload(artifacts=artifact_with_memory(job, memory))
        self.runtime.job_store.save(job)

        view = self._view()
        row = next(item for item in view.recent_missions if item["job_id"] == job.job_id)
        html = render_dashboard_html(view)

        self.assertEqual(row["worktree"]["name"], "feature-x")
        self.assertEqual(row["worktree_cleanup"]["status"], "pending_confirmation")
        self.assertEqual(row["worktree_cleanup"]["confirmation_policy"], "confirm_strict")
        self.assertEqual(row["checkpoints"]["count"], 1)
        self.assertIn("cleanup pendiente confirm_strict", html)
        self.assertIn("Checkpoints", html)


if __name__ == "__main__":
    unittest.main()
