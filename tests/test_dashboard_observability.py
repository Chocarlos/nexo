from __future__ import annotations

import json
import shutil
import unittest
import urllib.request
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import AgentAction
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.dashboard import DashboardBuilder
from nexo.event_bus import EventBus
from nexo.job_memory import JobWorkingMemory, artifact_with_memory
from nexo.jobs import JobStatus
from nexo.metrics import MetricsCollector
from nexo.operational_memory import OperationalMemory
from tests.http_test_utils import start_loopback_server


class ObservabilitySnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"obs-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")
        self.runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _builder(self) -> DashboardBuilder:
        metrics = MetricsCollector(data_dir=self.store.jobs_dir.parent).collect()
        return DashboardBuilder(runtime=self.runtime, metrics=metrics)

    def test_snapshot_has_all_sections_and_is_local_only(self) -> None:
        snap = self._builder().observability_snapshot()
        for key in (
            "locks",
            "conflicts",
            "diagnostics",
            "web_audit",
            "model_decisions",
        ):
            self.assertIn(key, snap)
        self.assertTrue(snap["local_only"])
        self.assertEqual(snap["diagnostics"], {"available": False, "reason": "project_root_not_configured"})

    def test_snapshot_uses_explicit_project_root_and_data_dir(self) -> None:
        repo_root = self.root / "repo with spaces"
        data_dir = repo_root / ".chatbot_data" / "profile-a"
        repo_root.mkdir(parents=True, exist_ok=True)
        runtime = AgentRuntime.for_project(
            project_root=repo_root,
            data_dir=data_dir,
            event_bus=EventBus.for_data_dir(data_dir),
            operational_memory=OperationalMemory.for_data_dir(data_dir),
        )
        metrics = MetricsCollector(data_dir=data_dir).collect()

        snap = DashboardBuilder(
            runtime=runtime,
            metrics=metrics,
            project_root=repo_root,
            data_dir=data_dir,
        ).observability_snapshot()

        self.assertEqual(snap["project_root"], str(repo_root.resolve()))
        self.assertEqual(snap["workspace"], str(repo_root.resolve()))
        self.assertEqual(snap["data_dir"], str(data_dir.resolve()))
        self.assertNotEqual(Path(str(snap["project_root"])), data_dir.parent.resolve())
        self.assertNotEqual(Path(str(snap["project_root"])).name, ".chatbot_data")

    def test_snapshot_shows_active_locks(self) -> None:
        self.runtime.workspace_locks.acquire(job_id="J1", targets=("chatbot/core.py",), mode="write")
        snap = self._builder().observability_snapshot()
        self.assertEqual(len(snap["locks"]), 1)
        self.assertEqual(snap["locks"][0]["target"], "chatbot/core.py")

    def test_snapshot_shows_conflicts(self) -> None:
        self.runtime.workspace_locks.acquire(job_id="other", targets=("app.py",), mode="write")
        job = self.runtime.create_job(kind="patch", objective="edit", input_query="edit", affected_paths=("app.py",))
        self.runtime._apply_workspace_locks(self.runtime.get_job(job.job_id))
        snap = self._builder().observability_snapshot()
        self.assertTrue(snap["conflicts"])

    def test_snapshot_does_not_leak_secrets(self) -> None:
        job = self.runtime.create_job(kind="task", objective="x", input_query="x")
        # Inject a secret-looking artifact; snapshot must redact in output.
        stored = self.runtime.get_job(job.job_id)
        arts = dict(stored.artifacts)
        arts["agent_orchestration"] = {
            "model_route_hint": "local_default",
            "profile_names": ["debugger"],
            "validation_floor": 3,
        }
        self.store.save(stored.with_runtime_payload(artifacts=arts))
        text = json.dumps(self._builder().observability_snapshot())
        self.assertNotIn("ghp_", text)
        self.assertNotIn("sk-", text.replace("risk", ""))

    def test_run_tree_is_hierarchical_and_redacted(self) -> None:
        job = self.runtime.create_job(
            kind="debug",
            objective="corrige bug con token=supersecret",
            input_query="debug",
            autonomous=True,
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        action = AgentAction(action_type="run_tests").with_status(
            "completed",
            result={
                "command": "python -m pytest",
                "returncode": 0,
                "stdout": "ok password=hunter2",
                "paths": ["tests/test_app.py"],
                "outcome": "pass",
            },
        )
        memory = (
            JobWorkingMemory(job.job_id)
            .add_action_result(action)
            .add_checkpoint(
                phase="objective_evaluation",
                summary="tests pass",
                evidence=("returncode=0",),
                tests_status="pass",
                next_action_hint="cerrar",
            )
        )
        job = job.with_event(
            "decision_made",
            reason="api_key=abc123",
            metadata={"content": "raw patch password=hunter2", "note": "Bearer secretsecretsecret"},
        )
        job = job.with_runtime_payload(artifacts=artifact_with_memory(job, memory))
        self.runtime.job_store.save(job)

        tree = self._builder().build().run_tree

        self.assertEqual(tree["tree"]["type"], "runtime")
        mission = tree["jobs"][0]
        self.assertEqual(mission["type"], "mission")
        group_types = {item["type"] for item in mission["children"]}
        self.assertEqual(group_types, {"todo_group", "checkpoint_group", "observation_group", "event_group"})
        text = json.dumps(tree)
        self.assertNotIn("supersecret", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("secretsecretsecret", text)
        self.assertIn("[REDACTED]", text)


class ObservabilityEndpointTests(unittest.TestCase):
    def test_endpoint_returns_snapshot(self) -> None:
        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"obs-ep-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            data_dir = root / ".chatbot_data" / "test"
            runtime = AgentRuntime.for_project(
                project_root=root,
                data_dir=data_dir,
                event_bus=EventBus.for_data_dir(data_dir),
                operational_memory=OperationalMemory.for_data_dir(data_dir),
            )
            server, port = start_loopback_server(runtime)
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/dashboard/observability",
                    headers={"X-Nexo-Token": str(getattr(server, "nexo_auth_token", ""))},
                )
                with urllib.request.urlopen(request, timeout=5) as resp:
                    body = json.loads(resp.read())
                self.assertTrue(body["local_only"])
                self.assertIn("diagnostics", body)
                self.assertIn("locks", body)
            finally:
                server.shutdown()
                server.server_close()
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_run_tree_endpoint_returns_hierarchical_snapshot(self) -> None:
        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"run-tree-ep-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            data_dir = root / ".chatbot_data" / "test"
            runtime = AgentRuntime.for_project(
                project_root=root,
                data_dir=data_dir,
                event_bus=EventBus.for_data_dir(data_dir),
                operational_memory=OperationalMemory.for_data_dir(data_dir),
            )
            runtime.create_job(kind="review", objective="run tree", input_query="run tree")
            server, port = start_loopback_server(runtime)
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/dashboard/run-tree",
                    headers={"X-Nexo-Token": str(getattr(server, "nexo_auth_token", ""))},
                )
                with urllib.request.urlopen(request, timeout=5) as resp:
                    body = json.loads(resp.read())
                self.assertTrue(body["local_only"])
                self.assertEqual(body["tree"]["type"], "runtime")
                self.assertEqual(body["jobs"][0]["type"], "mission")
                self.assertTrue(body["jobs"][0]["children"])
            finally:
                server.shutdown()
                server.server_close()
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
