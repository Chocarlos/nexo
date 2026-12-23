from __future__ import annotations

import json
import shutil
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.event_bus import EventBus
from nexo.operational_memory import OperationalMemory
from tests.http_test_utils import start_loopback_server


class CoreServerEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"core-srv-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        data_dir = self.root / ".chatbot_data" / "test"
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=data_dir,
            event_bus=EventBus.for_data_dir(data_dir),
            operational_memory=OperationalMemory.for_data_dir(data_dir),
        )
        self.server, self.port = start_loopback_server(self.runtime)

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.root, ignore_errors=True)

    def _get(self, path: str) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        request = urllib.request.Request(url, headers=self._auth_headers())
        try:
            with urllib.request.urlopen(request, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers=self._auth_headers({"Content-Type": "application/json"}),
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        headers["X-Nexo-Token"] = str(getattr(self.server, "nexo_auth_token", ""))
        return headers

    def _create_conflicted_job(self, *, strategy: str = "") -> tuple[str, object]:
        self.runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
        job = self.runtime.create_job(
            kind="patch",
            objective="edit app",
            input_query="edit app",
            affected_paths=("app.py",),
            lock_strategy=strategy,
        )
        return str(job.artifacts.get("conflict_id", "")), job

    # --- GET endpoints -------------------------------------------------
    def test_health(self) -> None:
        status, body = self._get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["runtime_ready"])

    def test_capabilities_reports_real_state(self) -> None:
        status, body = self._get("/capabilities")
        self.assertEqual(status, 200)
        self.assertEqual(body["contract"]["version"], "0.2.0")
        self.assertTrue(any(e["path"] == "/capabilities" for e in body["contract"]["stable_endpoints"]))
        self.assertIn("agent_profiles", body)
        self.assertIn("conflict_resolution", body)
        self.assertIn("editor_mcp", body)
        self.assertIn("mcp", body)
        self.assertIn("model_routing_policy", body)
        self.assertIn("model_providers", body)
        self.assertIn("network_policy", body)
        self.assertIn("risk_profiles", body)
        self.assertIn("validation_levels", body)
        self.assertIn("lsp", body)
        # JSON validation is native (no server needed) -> capability available;
        # external language servers (pyright/tsserver) remain absent in CI.
        self.assertTrue(body["lsp"]["available"])
        self.assertIn("json", body["lsp"]["languages"])
        self.assertIn("stdio", body["mcp"]["transports"])
        self.assertIn("opencode", {item["editor"] for item in body["editor_mcp"]["editors"]})
        self.assertFalse(body["editor_mcp"]["provider_boundary"]["cursor_is_model_provider"])
        self.assertIn("/diagnostics", body["endpoints"])

    def test_workspace(self) -> None:
        status, body = self._get("/workspace")
        self.assertEqual(status, 200)
        self.assertIn("root", body)
        self.assertIn("detected_stack", body)

    def test_diagnostics(self) -> None:
        status, body = self._get("/diagnostics")
        self.assertEqual(status, 200)
        for section in ("workspace", "lsp", "tests", "validation", "patches", "security"):
            self.assertIn(section, body)

    def test_models_redacts_api_key_env(self) -> None:
        status, body = self._get("/models")
        self.assertEqual(status, 200)
        if body.get("available"):
            self.assertIn("egress_policy", body)
            self.assertTrue(body["egress_policy"]["local_only_now"])
            for profile in body["models"].values():
                self.assertNotIn("api_key_env", profile)
                self.assertIn("provider_scope", profile)
                self.assertIn("configured", profile)
                self.assertIn("runtime_ready", profile)
                self.assertIn("runtime_blocker", profile)

    def test_security_policy(self) -> None:
        status, body = self._get("/security/policy")
        self.assertEqual(status, 200)
        self.assertIn("class_policies", body)
        self.assertTrue(body["redaction_enabled"])

    def test_dream_status_unavailable_not_stub(self) -> None:
        status, body = self._get("/dream/status")
        self.assertEqual(status, 200)
        self.assertIn("available", body)
        self.assertIn("reason", body)

    def test_dream_status_redacts_persisted_summary(self) -> None:
        data_dir = self.runtime.job_store.jobs_dir.parent
        (data_dir / "dream_state.md").write_text("token=supersecret\npatron seguro", encoding="utf-8")

        status, body = self._get("/dream/status")

        self.assertEqual(status, 200)
        self.assertTrue(body["available"])
        self.assertNotIn("supersecret", json.dumps(body))

    # --- POST endpoints ------------------------------------------------
    def test_security_policy_check_file_write(self) -> None:
        status, body = self._post(
            "/security/policy/check",
            {"tool": "apply_patch", "paths": ["chatbot/core.py"], "risk_class": "FILE_WRITE"},
        )
        self.assertEqual(status, 200)
        self.assertIn(body["decision"], {"allow", "ask", "ask_strict", "deny"})
        self.assertTrue(body["reason"])

    def test_security_policy_check_sensitive_path_is_strict(self) -> None:
        status, body = self._post(
            "/security/policy/check",
            {"tool": "apply_patch", "paths": [".env"], "risk_class": "FILE_WRITE"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"], "ask_strict")

    def test_security_policy_check_invalid_risk_class(self) -> None:
        status, body = self._post(
            "/security/policy/check",
            {"tool": "x", "risk_class": "NOT_A_CLASS"},
        )
        self.assertEqual(status, 200)
        self.assertIn("error", body)

    def test_models_switch_degrades_without_registry(self) -> None:
        # start_server(runtime) without an engine -> no model registry.
        # The endpoint must degrade with a clear 400, never crash.
        status, body = self._post("/models/switch", {"alias": "cloud_fallback"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_models_switch_invalid_alias(self) -> None:
        status, body = self._post("/models/switch", {"alias": "bogus"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_open_workspace_rejects_traversal(self) -> None:
        status, body = self._post("/workspace/open", {"path": "../../etc"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_open_workspace_rejects_missing(self) -> None:
        status, body = self._post("/workspace/open", {"path": str(self.root / "nope")})
        self.assertEqual(status, 400)

    def test_open_workspace_accepts_valid_dir(self) -> None:
        status, body = self._post("/workspace/open", {"path": str(self.root)})
        self.assertEqual(status, 200)
        self.assertTrue(body["opened"])

    def test_open_workspace_defers_when_active_mission(self) -> None:
        # Create an active job so the swap is unsafe; expect deferred.
        self.runtime.create_job(kind="task", objective="busy", input_query="busy")
        status, body = self._post("/workspace/open", {"path": str(self.root)})
        self.assertEqual(status, 200)
        self.assertFalse(body["opened"])
        self.assertTrue(body["deferred"])
        self.assertTrue(body["conflict"])
        self.assertIn("active_jobs", body["active"])

    def test_open_workspace_no_engine_updates_root_not_hot_reload(self) -> None:
        # Server started without engine -> root updated, no hot reload.
        status, body = self._post("/workspace/open", {"path": str(self.root)})
        self.assertEqual(status, 200)
        self.assertFalse(body["hot_reloaded"])
        self.assertIn("note", body)

    def test_run_tool_unknown_is_rejected(self) -> None:
        status, body = self._post("/tools/not_a_tool/run", {})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_post_jobs_still_works_after_repair(self) -> None:
        status, body = self._post("/jobs", {"objective": "inspect", "query": "inspect"})
        self.assertEqual(status, 201)
        self.assertIn("job_id", body)

    def test_post_jobs_rejects_string_autonomous(self) -> None:
        status, body = self._post("/jobs", {"objective": "inspect", "query": "inspect", "autonomous": "false"})
        self.assertEqual(status, 400)
        self.assertIn("autonomous debe ser booleano", body["error"])

    def test_mission_timeline_endpoint(self) -> None:
        _, created = self._post("/jobs", {"objective": "t", "query": "t"})
        job_id = created["job_id"]
        status, body = self._get(f"/missions/{job_id}/timeline")
        self.assertEqual(status, 200)
        self.assertEqual(body["job_id"], job_id)
        self.assertIn("events", body)

    def test_conflicts_list_and_detail_endpoints(self) -> None:
        conflict_id, job = self._create_conflicted_job()

        status, conflicts = self._get("/conflicts")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["conflict_id"] == conflict_id for item in conflicts))

        status, detail = self._get(f"/conflicts/{conflict_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["blocked_job_id"], job.job_id)

    def test_conflicts_list_supports_filters(self) -> None:
        conflict_id, job = self._create_conflicted_job(strategy="wait")

        status, by_job = self._get(f"/conflicts?job_id={job.job_id}")
        self.assertEqual(status, 200)
        self.assertEqual(by_job[0]["conflict_id"], conflict_id)

        status, by_state = self._get("/conflicts?state=waiting")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["conflict_id"] == conflict_id for item in by_state))

    def test_mission_conflicts_endpoint(self) -> None:
        conflict_id, job = self._create_conflicted_job()

        status, body = self._get(f"/missions/{job.job_id}/conflicts")

        self.assertEqual(status, 200)
        self.assertEqual(body["job_id"], job.job_id)
        self.assertEqual(body["conflicts"][0]["conflict_id"], conflict_id)

    def test_conflict_resolve_wait(self) -> None:
        conflict_id, job = self._create_conflicted_job()

        status, body = self._post(f"/conflicts/{conflict_id}/resolve", {"strategy": "wait", "reason": "espera"})

        self.assertEqual(status, 200)
        self.assertEqual(body["conflict"]["state"], "waiting")
        refreshed = self.runtime.get_job(job.job_id)
        self.assertTrue(refreshed.artifacts["waiting_for_lock"])

    def test_conflict_resolve_plan_without_write(self) -> None:
        conflict_id, job = self._create_conflicted_job(strategy="wait")

        status, body = self._post(
            f"/conflicts/{conflict_id}/resolve",
            {"strategy": "plan_without_write", "reason": "seguir sin escribir"},
        )

        self.assertEqual(status, 200)
        self.assertEqual(body["conflict"]["state"], "plan_without_write")
        refreshed = self.runtime.get_job(job.job_id)
        self.assertFalse(refreshed.artifacts["file_changes_enabled"])

    def test_conflict_resolve_merge_plan(self) -> None:
        conflict_id, job = self._create_conflicted_job()

        status, body = self._post(
            f"/conflicts/{conflict_id}/resolve",
            {"strategy": "merge_plan", "reason": "preparar merge"},
        )

        self.assertEqual(status, 200)
        self.assertEqual(body["conflict"]["state"], "merge_planned")
        self.assertFalse(body["conflict"]["merge_plan"]["can_auto_apply"])
        self.assertFalse(any(lock.owner_job_id == job.job_id for lock in self.runtime.workspace_locks.list_locks()))

    def test_conflict_resolve_cancel_blocked(self) -> None:
        conflict_id, job = self._create_conflicted_job()

        status, body = self._post(
            f"/conflicts/{conflict_id}/resolve",
            {"strategy": "cancel_blocked", "reason": "cancelar"},
        )

        self.assertEqual(status, 200)
        self.assertEqual(body["conflict"]["state"], "cancelled")
        self.assertEqual(self.runtime.get_job(job.job_id).status, "cancelled")

    def test_conflict_resolve_rejects_invalid_strategy(self) -> None:
        conflict_id, _ = self._create_conflicted_job()

        status, body = self._post(f"/conflicts/{conflict_id}/resolve", {"strategy": "bogus"})

        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_conflict_resolve_requires_body_strategy(self) -> None:
        conflict_id, _ = self._create_conflicted_job()

        status, body = self._post(f"/conflicts/{conflict_id}/resolve", {})

        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_conflict_retry_rejected_while_owner_lock_remains(self) -> None:
        conflict_id, _ = self._create_conflicted_job(strategy="wait")

        status, body = self._post(f"/conflicts/{conflict_id}/resolve", {"strategy": "retry_after_release"})

        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_mission_timeline_includes_conflict_events(self) -> None:
        _, job = self._create_conflicted_job()

        status, body = self._get(f"/missions/{job.job_id}/timeline")

        self.assertEqual(status, 200)
        event_types = {item["event_type"] for item in body["events"]}
        self.assertIn("workspace_conflict_created", event_types)
        self.assertIn("workspace_conflict_resolved", event_types)

    def test_mission_report_includes_conflict_section(self) -> None:
        _, job = self._create_conflicted_job(strategy="cancel_blocked")

        status, body = self._get(f"/missions/{job.job_id}/report")

        self.assertEqual(status, 200)
        self.assertIn("conflicts", body)
        self.assertEqual(body["conflicts"][0]["state"], "cancelled")

    def test_conflict_payload_redacts_resolution_reason(self) -> None:
        conflict_id, _ = self._create_conflicted_job()
        self._post(
            f"/conflicts/{conflict_id}/resolve",
            {"strategy": "wait", "reason": "token=supersecret"},
        )

        status, body = self._get(f"/conflicts/{conflict_id}")

        self.assertEqual(status, 200)
        self.assertNotIn("supersecret", json.dumps(body))

    def test_mission_report_endpoint_for_existing_report(self) -> None:
        from nexo.jobs import JobStatus
        from nexo.reporting import ReportGenerator

        job = self.runtime.create_job(kind="task", objective="done", input_query="done")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        report = ReportGenerator(
            data_dir=self.runtime.job_store.jobs_dir.parent, workflow_store=None
        ).generate_mission_report(job)
        job = job.with_runtime_payload(
            artifacts={"mission_report_path": str(report), "mission_report_dir": str(report.parent)}
        )
        self.runtime.job_store.save(job)

        status, body = self._get(f"/missions/{job.job_id}/report")

        self.assertEqual(status, 200)
        self.assertEqual(body["job_id"], job.job_id)

    def test_start_server_without_engine_clears_prior_engine_registries(self) -> None:
        from nexo.config import Settings
        from nexo.core import ChatbotEngine

        models = self.root / "models.yaml"
        models.write_text(
            "local_default:\n  provider: ollama\n  model: llama3\n",
            encoding="utf-8",
        )
        engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root, models_file=models), self.root)
        first, first_port = start_loopback_server(engine.agent_runtime, engine=engine)
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{first_port}/models",
                headers={"X-Nexo-Token": str(getattr(first, "nexo_auth_token", ""))},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertTrue(json.loads(resp.read())["available"])
        finally:
            first.shutdown()
            first.server_close()
        second, second_port = start_loopback_server(self.runtime)
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{second_port}/models",
                headers={"X-Nexo-Token": str(getattr(second, "nexo_auth_token", ""))},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertFalse(json.loads(resp.read())["available"])
        finally:
            second.shutdown()
            second.server_close()


class EngineBackedCoreServerTests(unittest.TestCase):
    """start_server(..., engine=engine) wires tool/model registries.

    Covers the non-degraded path: real tools, real model registry, and the
    cloud-switch approval gate.
    """

    def setUp(self) -> None:
        from nexo.config import Settings
        from nexo.core import ChatbotEngine

        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"core-eng-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        models = self.root / "models.yaml"
        models.write_text(
            (
                "local_default:\n  provider: ollama\n  model: llama3\n"
                "local_fast:\n  provider: ollama\n  model: llama3\n"
                "cloud_fallback:\n  provider: openai_compatible\n  model: gpt\n"
                "  base_url: https://api.openai.com/v1\n  api_key_env: OPENAI_API_KEY\n"
            ),
            encoding="utf-8",
        )
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root, models_file=models), self.root
        )
        self.server, self.port = start_loopback_server(self.engine.agent_runtime, engine=self.engine)

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.root, ignore_errors=True)

    def _get(self, path: str) -> tuple[int, dict]:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=self._auth_headers())
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers=self._auth_headers({"Content-Type": "application/json"}),
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        headers["X-Nexo-Token"] = str(getattr(self.server, "nexo_auth_token", ""))
        return headers

    def test_capabilities_lists_real_tools(self) -> None:
        status, body = self._get("/capabilities")
        self.assertEqual(status, 200)
        self.assertGreater(len(body["tools"]), 5)
        names = {t["name"] for t in body["tools"]}
        self.assertIn("apply_patch", names)

    def test_models_endpoint_redacts_and_lists(self) -> None:
        status, body = self._get("/models")
        self.assertEqual(status, 200)
        self.assertTrue(body["available"])
        self.assertIn("cloud_fallback", body["models"])
        for profile in body["models"].values():
            self.assertNotIn("api_key_env", profile)

    def test_switch_to_cloud_requires_approval(self) -> None:
        status, body = self._post("/models/switch", {"alias": "cloud_fallback"})
        self.assertEqual(status, 200)
        self.assertFalse(body["switched"])
        self.assertTrue(body["requires_approval"])

    def test_switch_to_cloud_with_approval_succeeds(self) -> None:
        status, body = self._post("/models/switch", {"alias": "cloud_fallback", "approved": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["switched"])
        self.assertNotIn("api_key_env", body)

    def test_switch_local_no_approval_needed(self) -> None:
        status, body = self._post("/models/switch", {"alias": "local_fast"})
        self.assertEqual(status, 200)
        self.assertTrue(body["switched"])

    def test_models_selection_rejects_string_allow_runtime_switching(self) -> None:
        status, body = self._post("/models/selection", {"allow_runtime_switching": "false"})

        self.assertEqual(status, 400)
        self.assertIn("allow_runtime_switching debe ser booleano", body["error"])

    def test_run_tool_read_only_executes(self) -> None:
        (self.root / "sample.txt").write_text("hello", encoding="utf-8")
        status, body = self._post("/tools/list_dir/run", {"args": {"path": ""}})
        self.assertEqual(status, 200)
        self.assertIn("output", body)

    def test_run_tool_read_only_ignores_top_level_approval_args(self) -> None:
        (self.root / "sample.txt").write_text("hello", encoding="utf-8")
        status, body = self._post(
            "/tools/list_dir/run",
            {"args": {"path": ""}, "approved": True, "confirmation_token": "unused"},
        )

        self.assertEqual(status, 200)
        self.assertTrue(body["executed"])
        self.assertEqual(body["status"], "ok")

    def test_run_tool_rejects_reserved_approval_fields_inside_args(self) -> None:
        status, body = self._post("/tools/list_dir/run", {"args": {"path": "", "approved": True}})

        self.assertEqual(status, 400)
        self.assertIn("reservados", body["error"])

    def test_run_tool_side_effecting_requires_approval(self) -> None:
        status, body = self._post("/tools/apply_patch/run", {})
        self.assertEqual(status, 200)
        self.assertFalse(body["executed"])
        self.assertTrue(body.get("requires_approval") or body.get("blocked"))

    def test_run_tool_rejects_non_boolean_approved(self) -> None:
        status, body = self._post("/tools/apply_patch/run", {"approved": "false"})

        self.assertEqual(status, 400)
        self.assertIn("approved debe ser booleano", body["error"])

    def test_run_tool_confirm_strict_is_not_satisfied_by_approved_boolean(self) -> None:
        from nexo.risk_policy import ProjectRiskPolicy

        (self.root / "risk_policy.yaml").write_text("policies:\n  FILE_WRITE: confirm_strict\n", encoding="utf-8")
        self.engine.patcher.risk_policy = ProjectRiskPolicy.load(self.root)

        status, body = self._post("/tools/apply_patch/run", {"approved": True})

        self.assertEqual(status, 200)
        self.assertFalse(body["executed"])
        self.assertTrue(body["blocked"])
        self.assertTrue(body["requires_approval"])
        self.assertEqual(body["confirmation_policy"], "confirm_strict")

    def test_run_tool_confirm_strict_executes_after_redeeming_grant(self) -> None:
        from nexo.risk_policy import ProjectRiskPolicy

        (self.root / "risk_policy.yaml").write_text("policies:\n  FILE_WRITE: confirm_strict\n", encoding="utf-8")
        self.engine.patcher.risk_policy = ProjectRiskPolicy.load(self.root)
        action = {"args": {"path": "x.py", "content": "print('ok')\n"}}

        # Paso 1: sin grant -> emite approval_grant_id per-accion, NO ejecuta.
        s1, b1 = self._post("/tools/apply_patch/run", action)
        self.assertEqual(s1, 200)
        self.assertFalse(b1["executed"])
        self.assertEqual(b1["approval_method"], "per_action_grant")
        grant = str(b1["approval_grant_id"])
        self.assertTrue(grant.startswith("hgrant_"))

        # Paso 2: con el grant -> el gate confirm_strict pasa (la tool corre; puede
        # fallar por el contenido del patch, pero YA NO queda bloqueada por falta
        # de aprobacion: requires_approval es falsy).
        s2, b2 = self._post("/tools/apply_patch/run", {**action, "approval_grant_id": grant})
        self.assertEqual(s2, 200)
        self.assertFalse(b2.get("requires_approval", False))

        # Single-use: reusar el mismo grant vuelve a exigir aprobacion.
        s3, b3 = self._post("/tools/apply_patch/run", {**action, "approval_grant_id": grant})
        self.assertEqual(s3, 200)
        self.assertTrue(b3.get("requires_approval") or b3.get("blocked"))

    def test_run_tool_confirm_strict_grant_bound_to_exact_args(self) -> None:
        from nexo.risk_policy import ProjectRiskPolicy

        (self.root / "risk_policy.yaml").write_text("policies:\n  FILE_WRITE: confirm_strict\n", encoding="utf-8")
        self.engine.patcher.risk_policy = ProjectRiskPolicy.load(self.root)

        s1, b1 = self._post("/tools/apply_patch/run", {"args": {"path": "x.py", "content": "a"}})
        grant = str(b1["approval_grant_id"])

        # Mismo grant, args distintos (content 'b') -> rechazado, no ejecuta.
        s2, b2 = self._post(
            "/tools/apply_patch/run", {"args": {"path": "x.py", "content": "b"}, "approval_grant_id": grant}
        )
        self.assertEqual(s2, 200)
        self.assertTrue(b2.get("requires_approval") or b2.get("blocked"))

    def test_workspace_open_hot_reloads_engine(self) -> None:
        new_root = self.root / "subspace"
        new_root.mkdir(parents=True, exist_ok=True)
        (new_root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        status, body = self._post("/workspace/open", {"path": str(new_root)})
        self.assertEqual(status, 200)
        self.assertTrue(body["opened"])
        self.assertTrue(body["hot_reloaded"])
        self.assertEqual(body["workspace_root"], str(new_root))
        # Diagnostics must now use the new root.
        ds, dbody = self._get("/diagnostics")
        self.assertEqual(ds, 200)
        self.assertEqual(dbody["workspace"]["root"], str(new_root))

    def test_workspace_open_defers_with_active_mission(self) -> None:
        self.engine.agent_runtime.create_job(kind="task", objective="busy", input_query="busy")
        status, body = self._post("/workspace/open", {"path": str(self.root)})
        self.assertEqual(status, 200)
        self.assertFalse(body["opened"])
        self.assertTrue(body["deferred"])


if __name__ == "__main__":
    unittest.main()
