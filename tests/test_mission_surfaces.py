"""NX-03 / NX-08: superficies de usuario para subagents y draft de PR local."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nexo import console_cli
from nexo.agent_profiles import default_agent_profile_registry
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.commands.mission_commands import handle_mission_command, mission_help


class _FakeJobStore:
    def __init__(self, job) -> None:
        self._job = job

    def get(self, job_id: str):
        if job_id != self._job.job_id:
            raise KeyError(job_id)
        return self._job


class MissionSubagentsSurfaceTests(unittest.TestCase):
    def _context(self, runtime) -> SimpleNamespace:
        return SimpleNamespace(
            agent_runtime=runtime,
            tool_registry=None,
            project_context=None,
            pending_action=None,
            pending_patch=None,
        )

    def test_subagents_surface_invokes_runtime_and_reports(self) -> None:
        calls: list[tuple] = []

        def run_subagents_for_job(job_id, *, roles, objective=""):
            calls.append((job_id, roles))
            return {
                "job_id": job_id,
                "dispatched": len(roles),
                "results": [{"role": role, "status": "completed"} for role in roles],
            }

        runtime = SimpleNamespace(run_subagents_for_job=run_subagents_for_job)
        result = handle_mission_command(
            "/mission subagents job_123 --roles reviewer, architect", self._context(runtime)
        )
        self.assertEqual(calls, [("job_123", ("reviewer", "architect"))])
        self.assertIn("Despachados: 2", result.user_message)
        self.assertIn("2 resultado(s)", result.user_message)
        self.assertIn("Sigue: /mission report job_123", result.user_message)
        self.assertNotIn("approval del padre", result.user_message)

    def test_subagents_default_role_is_reviewer(self) -> None:
        seen: dict = {}

        def run_subagents_for_job(job_id, *, roles, objective=""):
            seen["roles"] = roles
            return {"job_id": job_id, "results": []}

        runtime = SimpleNamespace(run_subagents_for_job=run_subagents_for_job)
        handle_mission_command("/mission subagents job_1", self._context(runtime))
        self.assertEqual(seen["roles"], ("reviewer",))

    def test_subagents_help_lists_canonical_roles(self) -> None:
        names = ", ".join(profile.name for profile in default_agent_profile_registry().list_profiles())
        self.assertIn(names, mission_help())

    def test_subagents_rejects_malformed_arguments_without_dispatch(self) -> None:
        runtime = SimpleNamespace(run_subagents_for_job=Mock())
        for arguments in ("--roles", "--roles reviewer,,architect", "--role reviewer", "--roles=reviewer"):
            with self.subTest(arguments=arguments):
                result = handle_mission_command(f"/mission subagents job_1 {arguments}", self._context(runtime))
                self.assertIn("Uso:", result.user_message)
                self.assertIn("Despachados: 0", result.user_message)
        runtime.run_subagents_for_job.assert_not_called()

    def test_builtin_subagents_dispatches_canonical_roles_and_persists_results(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = JobStore(root / "jobs")
            runtime = AgentRuntime(job_store=store, executor=JobExecutor(), data_dir=root)
            call_model = Mock(
                return_value=SimpleNamespace(response='{"summary": "revision", "findings": ["evidencia"]}')
            )
            runtime.model_caller = SimpleNamespace(call_model=call_model)
            job = runtime.create_job(kind="review", objective="revisa", input_query="revisa")
            plugin = BuiltinCommandPlugin()
            for roles in ("review,patch", "reviewer,unknown"):
                result = plugin.handle(f"/mission subagents {job.job_id} --roles {roles}", self._context(runtime))
                self.assertIn("Roles desconocidos", result.user_message)
                self.assertIn("Despachados: 0", result.user_message)

            direct = runtime.run_subagents_for_job(job.job_id, roles=("reviewer", "unknown"))
            self.assertEqual(
                direct,
                {"job_id": job.job_id, "status": "rejected", "reason": "unknown_roles", "dispatched": 0, "results": []},
            )
            call_model.assert_not_called()
            self.assertNotIn("subagent_results", JobStore(root / "jobs").get(job.job_id).artifacts)

            result = plugin.handle(f"/mission subagents {job.job_id}", self._context(runtime))
            self.assertIn("Despachados: 1", result.user_message)
            self.assertIn("Los hallazgos se guardaron en el job.", result.user_message)
            self.assertNotIn("invalid_json_output", result.user_message)
            call_model.assert_called_once()
            self.assertEqual(call_model.call_args.kwargs["task_reason"], "subagent:reviewer")
            saved = JobStore(root / "jobs").get(job.job_id).artifacts["subagent_results"]
            self.assertEqual([(item["role"], item["summary"]) for item in saved], [("reviewer", "revision")])

    def test_builtin_subagents_reports_preexisting_cancellation_without_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor(), data_dir=root)
            call_model = Mock(return_value=SimpleNamespace(response='{"summary": "revision"}'))
            runtime.model_caller = SimpleNamespace(call_model=call_model)
            job = runtime.create_job(kind="review", objective="revisa", input_query="revisa")
            runtime.cancel_job(job.job_id)
            before = JobStore(root / "jobs").get(job.job_id).to_dict()

            result = BuiltinCommandPlugin().handle(f"/mission subagents {job.job_id}", self._context(runtime))

            self.assertIn("Delegacion de subagentes cancelada", result.user_message)
            self.assertIn("Despachados: 0", result.user_message)
            call_model.assert_not_called()
            self.assertEqual(JobStore(root / "jobs").get(job.job_id).to_dict(), before)

    def test_builtin_subagents_reports_exhausted_invalid_json_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor(), data_dir=root)
            call_model = Mock(return_value=SimpleNamespace(response="salida sin JSON"))
            runtime.model_caller = SimpleNamespace(call_model=call_model)
            job = runtime.create_job(kind="review", objective="revisa", input_query="revisa")

            result = BuiltinCommandPlugin().handle(f"/mission subagents {job.job_id}", self._context(runtime))

            self.assertIn("Despachados: 1", result.user_message)
            self.assertIn("status=failed motivo=invalid_json_output", result.user_message)
            self.assertIn(f"Sigue: /mission report {job.job_id}", result.user_message)
            self.assertNotIn("Los hallazgos se guardaron", result.user_message)
            self.assertNotIn("approval del padre", result.user_message)
            self.assertEqual(call_model.call_count, 2)
            saved = JobStore(root / "jobs").get(job.job_id).artifacts["subagent_results"]
            self.assertEqual(saved[0]["status"], "failed")
            self.assertEqual(saved[0]["error_code"], "invalid_json_output")

    def test_subagents_unavailable_reports_honestly(self) -> None:
        runtime = SimpleNamespace(run_subagents_for_job=lambda job_id, *, roles, objective="": None)
        result = handle_mission_command("/mission subagents job_1", self._context(runtime))
        self.assertIn("no disponibles", result.user_message.lower())

    def test_subagents_requires_job_id(self) -> None:
        runtime = SimpleNamespace(run_subagents_for_job=lambda *a, **k: None)
        result = handle_mission_command("/mission subagents", self._context(runtime))
        self.assertIn("Uso:", result.user_message)

    def test_subagents_surface_exposes_durable_receipts_and_parent_review_with_redaction(self) -> None:
        import json as json_mod

        secret = "ghp_0123456789abcdefghij0123456789abcd"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor(), data_dir=root)
            runtime.model_caller = SimpleNamespace(
                call_model=Mock(
                    return_value=SimpleNamespace(
                        response=json_mod.dumps(
                            {
                                "summary": f"revision con secreto {secret}",
                                "findings": [f"token={secret}"],
                                "tools_used": [],
                                "delivery_state": "delivered",
                            }
                        )
                    )
                )
            )
            job = runtime.create_job(kind="review", objective="Revisa servicio", input_query="Revisa servicio")
            plugin = BuiltinCommandPlugin()

            # Malformed --requirements JSON must fail with Despachados: 0
            bad_req = plugin.handle(f"/mission subagents {job.job_id} --requirements {{bad", self._context(runtime))
            self.assertIn("Requisitos invalidos:", bad_req.user_message)
            self.assertIn("Despachados: 0", bad_req.user_message)

            # Valid --requirements before --roles
            reqs_json = json_mod.dumps(
                [{"id": "REQ_1", "description": "Revisar modulo", "required_evidence": "review"}]
            )
            dispatched = plugin.handle(
                f"/mission subagents {job.job_id} --requirements {reqs_json} --roles reviewer",
                self._context(runtime),
            )
            self.assertIn("Despachados: 1", dispatched.user_message)
            self.assertIn("entrega=delivered", dispatched.user_message)
            self.assertIn("veredicto=pending", dispatched.user_message)
            self.assertIn("recibo=", dispatched.user_message)
            self.assertIn("requisitos=0/1", dispatched.user_message)
            self.assertNotIn(secret, dispatched.user_message)

            receipts_res = plugin.handle(f"/mission subagent-receipts {job.job_id}", self._context(runtime))
            self.assertNotIn(secret, receipts_res.user_message)
            records = json_mod.loads(receipts_res.user_message)
            dlg_id = records[0]["contract"]["delegation_id"]
            task_id = records[0]["tasks"][0]["task_id"]

            review_res = plugin.handle(
                f'/mission subagent-review {job.job_id} {dlg_id} {task_id} {{"REQ_1": {{"verdict": "accepted", "reason": "ok {secret}"}}}}',
                self._context(runtime),
            )
            self.assertNotIn(secret, review_res.user_message)
            reviewed = json_mod.loads(review_res.user_message)
            self.assertEqual(reviewed["parent_verdict"], "accepted")
            self.assertTrue(reviewed["accredited"])
            self.assertEqual(reviewed["covered_requirement_ids"], ["REQ_1"])

    def test_mission_extras_subagents_projects_closed_rows_for_rejected_and_legacy_records(self) -> None:
        from nexo.bridge import mission_extras

        secret = "sk-" + "Xy98" * 12
        jobs = [
            SimpleNamespace(
                updated_at="2026-11-26T10:00:00Z",
                artifacts={
                    "subagent_results": [
                        {
                            "task_id": "sub_rej",
                            "role": "debugger",
                            "status": "completed",
                            "delivery_state": "delivered",
                            "parent_verdict": "rejected",
                            "accredited": False,
                            "summary": f"C:/Users/Private/a.py {secret}",
                        },
                        {
                            "task_id": "sub_leg",
                            "role": "reviewer",
                            "status": "completed",
                            "summary": "analisis historico",
                        },
                    ],
                    "subagent_proposed_patches": [{"task_id": "sub_rej", "patch": {"changes": []}}],
                },
                job_id="job_proj",
            )
        ]
        session = SimpleNamespace(engine=SimpleNamespace(agent_runtime=SimpleNamespace(list_jobs=lambda: jobs)))
        snap = mission_extras.subagents(session)
        self.assertTrue(snap["available"])
        rows = snap["rows"]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(set(row), {"task_id", "role", "state", "summary", "proposed_patch"})
            self.assertIn(
                row["state"], {"pending", "running", "completed", "blocked", "failed", "cancelled", "unknown"}
            )
        self.assertEqual(rows[0]["state"], "failed")
        self.assertIn("[veredicto=rejected]", rows[0]["summary"])
        self.assertNotIn(secret, rows[0]["summary"])
        self.assertNotIn("Private", rows[0]["summary"])
        self.assertTrue(rows[0]["proposed_patch"])
        self.assertEqual(rows[1]["state"], "completed")
        self.assertIn("[veredicto=legacy_unaccredited]", rows[1]["summary"])


class MissionPrSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_pr_draft_is_local_redacted_and_saved(self) -> None:
        job = SimpleNamespace(job_id="job_9", objective="arreglar login", artifacts={})
        runtime = SimpleNamespace(job_store=_FakeJobStore(job))
        context = SimpleNamespace(
            agent_runtime=runtime,
            tool_registry=None,
            project_context=SimpleNamespace(
                profile=SimpleNamespace(root_path=self.root, artifacts_dir=self.root / "artifacts")
            ),
        )
        with patch.object(console_cli, "console_diff", return_value={"files": [{"path": "app.py"}]}):
            result = handle_mission_command("/mission pr job_9", context)
        self.assertIn("Draft de PR generado", result.user_message)
        self.assertIn("app.py", result.user_message)
        self.assertIn("sin egress", result.user_message)
        saved = self.root / "artifacts" / "pr_draft_job_9.md"
        self.assertTrue(saved.exists())
        self.assertIn("arreglar login", saved.read_text(encoding="utf-8"))

    def test_pr_unknown_job_reports_not_found(self) -> None:
        runtime = SimpleNamespace(job_store=_FakeJobStore(SimpleNamespace(job_id="otro", objective="", artifacts={})))
        context = SimpleNamespace(agent_runtime=runtime, tool_registry=None, project_context=None)
        result = handle_mission_command("/mission pr job_9", context)
        self.assertIn("no encontrada", result.user_message.lower())


if __name__ == "__main__":
    unittest.main()
