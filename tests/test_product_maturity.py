from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.agent_actions import AgentAction
from nexo.agent_runtime import AgentRuntime
from nexo.doctor import FAIL, OK, WARN, DoctorCheck, DoctorReport, DoctorRunner
from nexo.intent_classifier import IntentClassifier, IntentKind
from nexo.job_memory import JobWorkingMemory, artifact_with_memory
from nexo.jobs import AgentJob, JobStatus
from nexo.metrics import MetricsCollector
from nexo.mission_mode import MissionMode, mode_profile_for_objective
from nexo.mission_todo import progress_for_todos, todos_from_artifacts, update_todos_for_job
from nexo.project_instructions import create_nexo_instructions, load_project_instructions
from nexo.reporting import ReportGenerator


class FakeResponse:
    status_code = 200

    def json(self) -> dict:
        return {"models": [{"name": "deepseek-coder-v2:16b"}]}

    def raise_for_status(self) -> None:
        return None


class ProductMaturityTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.repo_root = workspace_root
        self.root = workspace_root / ".test_tmp" / f"product-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "requirements.txt").write_text("requests\n", encoding="utf-8")
        self.data_dir = self.root / ".chatbot_data" / "project"
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _cli_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "CHATBOT_WORKSPACE": str(self.root),
                "OLLAMA_BASE_URL": "http://127.0.0.1:1",
                "NEXO_ALLOW_CLOUD_FALLBACK": "0",
                "NEXO_ASK_BEFORE_CLOUD": "1",
                "NEXO_MODEL_PRIVACY_MODE": "local_first",
            }
        )
        return env

    def _run_main_subprocess(self, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "nexo.cli", *args],
            cwd=self.repo_root,
            env=self._cli_env(),
            text=True,
            capture_output=True,
            timeout=timeout,
        )

    def test_doctor_is_mockable_and_classifies_optional_warnings(self) -> None:
        report = DoctorRunner(
            workspace=self.root,
            data_dir=self.data_dir,
            ollama_model="deepseek-coder-v2:16b",
            requests_get=lambda *args, **kwargs: FakeResponse(),
            which=lambda name: "C:/bin/" + name if name == "git" else None,
        ).run()

        rendered = report.render()
        self.assertIn("Nexo Doctor", rendered)
        self.assertIn("Python", rendered)
        self.assertIn("Ollama activo", rendered)
        self.assertIn("Modelo local disponible: deepseek-coder-v2:16b", rendered)
        self.assertIn("Pyright no instalado", rendered)
        self.assertEqual(report.fail_count, 0)
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.exit_code_for(strict=True), 0)

    def test_doctor_detects_pyright_from_active_venv_scripts(self) -> None:
        scripts_dir = self.root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
        scripts_dir.mkdir(parents=True, exist_ok=True)
        python_exe = scripts_dir / ("python.exe" if os.name == "nt" else "python")
        pyright_name = "pyright.cmd" if os.name == "nt" else "pyright"
        (scripts_dir / pyright_name).write_text("", encoding="utf-8")

        with (
            patch("nexo.doctor.shutil.which", return_value=None),
            patch("nexo.doctor.sys.executable", str(python_exe)),
        ):
            report = DoctorRunner(
                workspace=self.root,
                data_dir=self.data_dir,
                ollama_model="deepseek-coder-v2:16b",
                requests_get=lambda *args, **kwargs: FakeResponse(),
            ).run()

        rendered = report.render()
        self.assertIn("Pyright disponible", rendered)
        self.assertEqual(report.fail_count, 0)

    def test_doctor_detects_workspace_venv_pyright_without_active_venv(self) -> None:
        scripts_dir = self.root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
        scripts_dir.mkdir(parents=True, exist_ok=True)
        pyright_name = "pyright.exe" if os.name == "nt" else "pyright"
        pyright_path = scripts_dir / pyright_name
        pyright_path.write_text("", encoding="utf-8")

        with (
            patch.dict(os.environ, {"VIRTUAL_ENV": ""}),
            patch("nexo.doctor.sys.prefix", "C:/Python"),
            patch("nexo.doctor.sys.base_prefix", "C:/Python"),
        ):
            report = DoctorRunner(
                workspace=self.root,
                data_dir=self.data_dir,
                ollama_model="deepseek-coder-v2:16b",
                requests_get=lambda *args, **kwargs: FakeResponse(),
                which=lambda _: None,
            ).run()

        rendered = report.render()
        self.assertIn("Pyright disponible", rendered)
        self.assertIn(str(pyright_path), rendered)
        self.assertIn("workspace .venv detectado; no activo", rendered)
        self.assertEqual(report.fail_count, 0)

    def test_doctor_report_exit_codes_and_json_contract(self) -> None:
        warn_report = DoctorReport((DoctorCheck("optional", WARN, "optional warning", optional=True),))
        fail_report = DoctorReport((DoctorCheck("python", FAIL, "bad python"),))
        ok_report = DoctorReport((DoctorCheck("python", OK, "ok"),))

        self.assertEqual(ok_report.exit_code, 0)
        self.assertEqual(warn_report.exit_code, 0)
        self.assertEqual(warn_report.exit_code_for(strict=True), 0)
        self.assertEqual(fail_report.exit_code, 2)
        payload = warn_report.to_dict()
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["strict_exit_code"], 0)
        self.assertEqual(payload["summary"]["blocking_warn"], 0)

    def test_doctor_permission_probe_is_safe_when_run_concurrently(self) -> None:
        def run_once() -> DoctorReport:
            return DoctorRunner(
                workspace=self.root,
                data_dir=self.data_dir,
                ollama_model="deepseek-coder-v2:16b",
                requests_get=lambda *args, **kwargs: FakeResponse(),
                which=lambda name: "C:/bin/" + name if name == "git" else None,
            ).run()

        with ThreadPoolExecutor(max_workers=6) as pool:
            reports = list(pool.map(lambda _: run_once(), range(12)))

        permission_checks = [check for report in reports for check in report.checks if check.name == "permissions"]
        self.assertTrue(permission_checks)
        self.assertTrue(all(check.status == OK for check in permission_checks))

    def test_cli_doctor_json_and_strict_exit_codes(self) -> None:
        normal = subprocess.run(
            [sys.executable, "-m", "nexo.cli", "doctor", "--json"],
            cwd=self.repo_root,
            env=self._cli_env(),
            text=True,
            capture_output=True,
            timeout=20,
        )
        strict = subprocess.run(
            [sys.executable, "-m", "nexo.cli", "doctor", "--strict"],
            cwd=self.repo_root,
            env=self._cli_env(),
            text=True,
            capture_output=True,
            timeout=20,
        )

        self.assertEqual(normal.returncode, 0, normal.stderr)
        self.assertIn("checks", json.loads(normal.stdout))
        self.assertEqual(strict.returncode, 0)

    def test_real_cli_subprocess_core_commands_and_json_exit_contracts(self) -> None:
        help_result = self._run_main_subprocess("help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("product-check", help_result.stdout)

        version_result = self._run_main_subprocess("version")
        self.assertEqual(version_result.returncode, 0, version_result.stderr)
        self.assertIn("nexo-agent", version_result.stdout)

        # Desde 0f865c65 `nexo status` es texto legible por defecto; el contrato JSON exige --json.
        status_result = self._run_main_subprocess("status", "--json")
        self.assertEqual(status_result.returncode, 0, status_result.stderr)
        status_payload = json.loads(status_result.stdout)
        self.assertIn("dashboard_url_hint", status_payload)

        product_result = self._run_main_subprocess(
            "product-check",
            "--json",
            "--out",
            str(self.root / "product-check"),
        )
        product_payload = json.loads(product_result.stdout)
        self.assertEqual(product_payload["name"], "nexo.product_check")
        self.assertIn("exit_code", product_payload)
        self.assertIn("strict_exit_code", product_payload)
        self.assertEqual(product_result.returncode, product_payload["exit_code"])

        beta_result = self._run_main_subprocess(
            "beta-check",
            "--json",
            "--out",
            str(self.root / "beta-check"),
        )
        beta_payload = json.loads(beta_result.stdout)
        self.assertEqual(beta_payload["name"], "nexo.beta_check")
        self.assertIn("exit_code", beta_payload)
        self.assertIn("strict_exit_code", beta_payload)
        self.assertEqual(beta_result.returncode, beta_payload["exit_code"])

        beta_strict_result = self._run_main_subprocess(
            "beta-check",
            "--json",
            "--strict",
            "--out",
            str(self.root / "beta-check-strict"),
        )
        beta_strict_payload = json.loads(beta_strict_result.stdout)
        self.assertEqual(beta_strict_payload["name"], "nexo.beta_check")
        self.assertEqual(beta_strict_result.returncode, beta_strict_payload["exit_code"])
        self.assertEqual(beta_strict_payload["exit_code"], beta_strict_payload["strict_exit_code"])

        demo_result = self._run_main_subprocess(
            "demo",
            "--json",
            "--decision",
            "reject",
            "--out",
            str(self.root / "demo-reject"),
        )
        demo_payload = json.loads(demo_result.stdout)
        self.assertEqual(demo_result.returncode, 0, demo_result.stderr)
        self.assertEqual(demo_payload["decision"], "reject")
        self.assertEqual(demo_payload["exit_code"], 0)
        self.assertIn("exit_code_semantics", demo_payload)
        self.assertFalse(demo_payload["payload"]["patch_result"]["applied"])

    def test_project_instructions_priority_and_init_no_overwrite(self) -> None:
        (self.root / "README.md").write_text("# Readme\n", encoding="utf-8")
        (self.root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")

        source = load_project_instructions(self.root)
        self.assertIsNotNone(source)
        self.assertEqual(source.filename, "AGENTS.md")
        self.assertEqual(source.secondary_sources, ("README.md",))

        target = create_nexo_instructions(self.root)
        self.assertEqual(target.name, "NEXO.md")
        source = load_project_instructions(self.root)
        self.assertIsNotNone(source)
        self.assertEqual(source.filename, "NEXO.md")
        with self.assertRaises(FileExistsError):
            create_nexo_instructions(self.root)

    def test_mission_mode_exposes_visible_product_layer(self) -> None:
        profile = mode_profile_for_objective(
            "corrige el bug y deja tests pasando",
            mode_hint="depuracion",
            autonomous=True,
            expected_actions=("run_tests", "apply_patch"),
        )

        self.assertEqual(profile.mode, MissionMode.AUTONOMOUS)
        self.assertIn(MissionMode.DEBUG, profile.sequence)
        self.assertLess(profile.sequence.index(MissionMode.PLAN), profile.sequence.index(MissionMode.BUILD))
        self.assertTrue(profile.file_changes_enabled)

    def test_mission_mode_sequences_are_coherent(self) -> None:
        cases = [
            (
                "revisa este repo y dime riesgos",
                "revision",
                False,
                (),
                MissionMode.REVIEW,
                (MissionMode.EXPLORE, MissionMode.REVIEW),
                False,
            ),
            (
                "dame un plan sin tocar archivos",
                "",
                False,
                (),
                MissionMode.PLAN,
                (MissionMode.EXPLORE, MissionMode.PLAN),
                False,
            ),
            (
                "corrige bug con patch",
                "depuracion",
                False,
                ("propose_patch", "apply_patch"),
                MissionMode.DEBUG,
                (MissionMode.EXPLORE, MissionMode.DEBUG, MissionMode.PLAN, MissionMode.BUILD),
                True,
            ),
            (
                "corrige bug y deja tests pasando",
                "depuracion",
                True,
                ("run_tests", "apply_patch"),
                MissionMode.AUTONOMOUS,
                (MissionMode.EXPLORE, MissionMode.DEBUG, MissionMode.PLAN, MissionMode.BUILD),
                True,
            ),
            (
                "revisa riesgos del repo",
                "revision",
                True,
                ("retrieve_context",),
                MissionMode.AUTONOMOUS,
                (MissionMode.EXPLORE, MissionMode.REVIEW, MissionMode.PLAN),
                True,
            ),
            (
                "implementa feature nueva",
                "programacion",
                False,
                ("propose_patch",),
                MissionMode.BUILD,
                (MissionMode.EXPLORE, MissionMode.PLAN, MissionMode.BUILD),
                True,
            ),
        ]
        for objective, hint, autonomous, actions, mode, sequence, changes in cases:
            with self.subTest(objective=objective):
                profile = mode_profile_for_objective(
                    objective,
                    mode_hint=hint,
                    autonomous=autonomous,
                    expected_actions=actions,
                )
                self.assertEqual(profile.mode, mode)
                self.assertEqual(profile.sequence, sequence)
                self.assertEqual(profile.file_changes_enabled, changes)

    def test_intent_classifier_sets_mission_mode(self) -> None:
        intent = IntentClassifier().classify("corrige el runtime de jobs y deja tests pasando")

        self.assertEqual(intent.kind, IntentKind.AUTONOMOUS_MISSION)
        self.assertEqual(intent.mission_mode, MissionMode.AUTONOMOUS.value)

    def test_runtime_persists_mission_todos_and_status_progress(self) -> None:
        runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.data_dir)
        job = runtime.create_job(
            kind="debug",
            objective="corrige bug y valida",
            input_query="corrige bug y valida",
            autonomous=True,
        )

        todos = todos_from_artifacts(job.artifacts)
        snapshot = runtime.get_status().to_dict()

        self.assertGreater(len(todos), 0)
        self.assertEqual(job.artifacts["mission_mode"], MissionMode.AUTONOMOUS.value)
        self.assertIn("mission_todos", snapshot)
        self.assertIn("progress_percent", snapshot)

    def test_runtime_status_infers_mode_for_legacy_jobs(self) -> None:
        runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.data_dir)
        job = AgentJob.create(
            kind="review",
            objective="revisa arquitectura sin tocar archivos",
            input_query="revisa",
            artifacts={},
        )
        runtime.job_store.save(job)

        snapshot = runtime.get_status().to_dict()

        self.assertEqual(snapshot["active_mode"], MissionMode.REVIEW.value)

    def test_mission_todo_terminal_update_marks_blocked_items(self) -> None:
        job = AgentJob.create(
            kind="review",
            objective="revisa arquitectura",
            input_query="revisa arquitectura",
            artifacts={"mission_mode": MissionMode.REVIEW.value},
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.BLOCKED.value, reason="sin evidencia")

        todos = update_todos_for_job(job)
        progress = progress_for_todos(todos)

        self.assertGreater(progress["blocked"], 0)
        self.assertTrue(any(todo.evidence == "sin evidencia" for todo in todos))

    def test_mission_todo_does_not_mark_apply_patch_done_from_affected_paths_only(self) -> None:
        job = AgentJob.create(
            kind="debug",
            objective="corrige bug",
            input_query="corrige bug",
            affected_paths=("app.py",),
            artifacts={"mission_mode": MissionMode.DEBUG.value},
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)

        todos = update_todos_for_job(job)
        apply_patch = next(todo for todo in todos if todo.id == "apply_patch")

        self.assertNotEqual(apply_patch.status, "done")

    def test_report_generator_writes_auditable_package_and_redacts_secrets(self) -> None:
        job = AgentJob.create(
            kind="debug",
            objective="fix token leak",
            input_query="fix",
            artifacts={
                "mission_mode": MissionMode.DEBUG.value,
                "proposed_patch": {
                    "changes": [{"path": "app.py", "content": "api_key=abc123\nprint('ok')\n", "operation": "replace"}]
                },
            },
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        write_action = AgentAction(action_type="apply_patch")
        write_action = write_action.with_status("completed", result={"applied_paths": ["app.py"]})
        memory = JobWorkingMemory(job.job_id).add_action_result(write_action)
        job = job.with_runtime_payload(
            affected_paths=("app.py",),
            artifacts=artifact_with_memory(job, memory),
            final_result="ok",
        )

        path = ReportGenerator(data_dir=self.data_dir, workflow_store=None).generate_mission_report(job)

        self.assertEqual(path.name, "report.md")
        self.assertTrue((path.parent / "report.json").exists())
        self.assertTrue((path.parent / "safe_diff.patch").exists())
        self.assertTrue((path.parent / "timeline.jsonl").exists())
        self.assertIn("Nexo Mission Report", path.read_text(encoding="utf-8"))
        self.assertNotIn("api_key=abc123", (path.parent / "safe_diff.patch").read_text(encoding="utf-8"))
        payload = json.loads((path.parent / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["files_modified"], ["app.py"])

    def test_report_generator_does_not_mark_affected_paths_as_modified_without_write_evidence(self) -> None:
        job = AgentJob.create(
            kind="debug",
            objective="inspect only",
            input_query="inspect",
            affected_paths=("app.py",),
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.BLOCKED.value)

        path = ReportGenerator(data_dir=self.data_dir, workflow_store=None).generate_mission_report(job)

        payload = json.loads((path.parent / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["files_modified"], [])
        self.assertIn("- Sin cambios registrados.", path.read_text(encoding="utf-8"))

    def test_metrics_snapshot_uses_persisted_jobs_and_events(self) -> None:
        runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.data_dir)
        job = runtime.create_job(kind="task", objective="done", input_query="done", affected_paths=("chatbot/jobs.py",))
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        runtime.job_store.save(job)

        metrics = MetricsCollector(data_dir=self.data_dir).collect().to_dict()

        self.assertEqual(metrics["missions_completed"], 1)
        self.assertEqual(metrics["files_touched"]["chatbot/jobs.py"], 1)


if __name__ == "__main__":
    unittest.main()
