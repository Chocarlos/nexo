from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.mission_verification import MissionVerificationReport
from nexo.project_context import ProjectContextManager
from nexo.reporting import ReportGenerator
from nexo.storage import JsonlStore


class ReportingTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"report-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.context = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_generates_report_from_workflow_rows(self) -> None:
        workflow = JsonlStore(self.context.profile.workflow_file)
        workflow.append(
            {
                "pipeline_output_paths": ["chatbot/router.py"],
                "validation_status": "PASS",
                "repair_loop_status": "PASS",
            }
        )
        target = ReportGenerator(
            data_dir=self.context.profile.data_dir,
            workflow_store=workflow,
        ).generate("technical-summary", focus="router")

        self.assertTrue(target.exists())
        content = target.read_text(encoding="utf-8")
        self.assertIn("Hechos verificados", content)
        self.assertIn("chatbot/router.py", content)

    def test_generic_report_redacts_focus_and_workflow_rows(self) -> None:
        secret = "sk-reportsecret1234567890abcdef"
        workflow = JsonlStore(self.context.profile.workflow_file)
        workflow.append(
            {
                "pipeline_output_paths": [f"chatbot/router.py?api_key={secret}"],
                "validation_status": "REVISE",
                "repair_loop_status": f"failed token={secret}",
            }
        )

        target = ReportGenerator(
            data_dir=self.context.profile.data_dir,
            workflow_store=workflow,
        ).generate("technical-summary", focus=f"api_key={secret}")

        raw = target.read_text(encoding="utf-8")
        self.assertNotIn(secret, raw)
        self.assertIn("[REDACTED", raw)

    def test_mission_report_redacts_secret_shaped_tool_evidence(self) -> None:
        secret = "sk-proj-PR2distinctive_1234567890abcdef"
        runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.context.profile.data_dir)
        job = runtime.create_job(kind="task", objective="revisar resultado", input_query="local")
        verification = MissionVerificationReport(
            objective=job.objective,
            success_criteria=(),
            passed_criteria=(),
            failed_criteria=(),
            evidence=(f"tool output token={secret}",),
            confidence=0.5,
            status="blocked",
            recommended_next_action="revisar",
        )
        report = ReportGenerator(data_dir=self.context.profile.data_dir, workflow_store=None).generate_mission_report(
            job,
            verification=verification,
        )
        self.assertNotIn(secret, report.read_text(encoding="utf-8"))
        self.assertNotIn(secret, report.with_name("report.json").read_text(encoding="utf-8"))

    def test_mission_report_includes_conflicts(self) -> None:
        runtime = AgentRuntime.for_project(
            project_root=self.context.profile.root_path,
            data_dir=self.context.profile.data_dir,
        )
        runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
        job = runtime.create_job(
            kind="patch",
            objective="resolver conflicto",
            input_query="resolver conflicto",
            affected_paths=("app.py",),
            lock_strategy="cancel_blocked",
        )

        report_path = Path(str(job.artifacts["mission_report_path"]))
        report_json = report_path.parent / "report.json"

        self.assertTrue(report_path.exists())
        self.assertTrue(report_json.exists())
        self.assertIn("Conflictos de workspace", report_path.read_text(encoding="utf-8"))
        self.assertIn('"conflicts"', report_json.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
