"""Tests: controles model/effort por mision (GAP-NEXO-014).

Cubre el lazo completo: POST /missions valida y persiste en artifacts, y esos
artifacts los consumen model_alias_for_job y JobExecutor._max_steps_for.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from nexo.contracts import ReasoningEffort
from nexo.http_routes_context import dispatch_context_get
from nexo.http_routes_runtime import dispatch_runtime_post
from nexo.job_model_routing import effort_to_max_steps, model_alias_for_job
from nexo.jobs import AgentJob
from nexo.runtime.execution import JobExecutor


class _FakeJob:
    def __init__(self, job_id, status, artifacts):
        self.job_id = job_id
        self.status = status
        self.artifacts = artifacts


class _FakeRuntime:
    def __init__(self, *, with_executor_context: bool = False):
        self.create_kwargs = None
        if with_executor_context:
            root = Path(__file__).resolve().parents[1] / ".test_tmp" / "mission-controls-runtime"
            project_context = SimpleNamespace(profile=SimpleNamespace(root_path=root))
            action_executor = SimpleNamespace(project_context=project_context)
            self.executor = SimpleNamespace(action_executor=action_executor)

    def create_job(self, **kwargs):
        self.create_kwargs = kwargs
        return _FakeJob("job_x", "queued", dict(kwargs.get("artifacts", {})))


class _FakeHandler:
    def __init__(self, runtime=None, body=None, *, with_project_context: bool = False):
        self.runtime = runtime
        self.tool_registry = None
        if with_project_context:
            root = Path(__file__).resolve().parents[1] / ".test_tmp" / "mission-controls"
            project_context = SimpleNamespace(profile=SimpleNamespace(root_path=root))
            self.tool_registry = SimpleNamespace(project_context=project_context)
        self._body = body or {}
        self.status = None
        self.payload = None

    def _read_body(self):
        return self._body

    def _json(self, code, payload):
        self.status = code
        self.payload = payload


class _Parsed:
    def __init__(self, path):
        self.path = path
        self.query = ""


def _post_mission(
    body,
    *,
    with_project_context: bool = False,
    with_runtime_project_context: bool = False,
):
    runtime = _FakeRuntime(with_executor_context=with_runtime_project_context)
    handler = _FakeHandler(runtime, body, with_project_context=with_project_context)
    dispatch_runtime_post(handler, _Parsed("/missions"))
    return handler, runtime


class TestEndpointControls(unittest.TestCase):
    def test_model_alias_persisted(self) -> None:
        handler, runtime = _post_mission({"objective": "x", "query": "x", "model_alias": "local_default"})
        self.assertEqual(handler.status, 201)
        self.assertEqual(runtime.create_kwargs["artifacts"]["model_alias"], "local_default")

    def test_invalid_model_alias_400(self) -> None:
        handler, _ = _post_mission({"objective": "x", "query": "x", "model_alias": "gpt-9000"})
        self.assertEqual(handler.status, 400)

    def test_effort_persisted_and_mapped(self) -> None:
        _, runtime = _post_mission({"objective": "x", "query": "x", "reasoning_effort": "high"})
        artifacts = runtime.create_kwargs["artifacts"]
        self.assertEqual(artifacts["reasoning_effort"], "high")
        self.assertEqual(artifacts["max_decision_steps"], 12)

    def test_worktree_name_persisted(self) -> None:
        handler, runtime = _post_mission(
            {"objective": "x", "query": "x", "worktree_name": "feature/x"},
            with_project_context=True,
        )
        self.assertEqual(handler.status, 201)
        self.assertEqual(runtime.create_kwargs["artifacts"]["worktree"], {"name": "feature-x"})
        self.assertEqual(handler.payload["worktree"], {"name": "feature-x"})

    def test_worktree_object_persisted(self) -> None:
        _, runtime = _post_mission(
            {"objective": "x", "query": "x", "worktree": {"name": "feature/y"}},
            with_project_context=True,
        )
        self.assertEqual(runtime.create_kwargs["artifacts"]["worktree"], {"name": "feature-y"})

    def test_worktree_name_uses_runtime_executor_context(self) -> None:
        handler, runtime = _post_mission(
            {"objective": "x", "query": "x", "worktree_name": "feature/z"},
            with_runtime_project_context=True,
        )
        self.assertEqual(handler.status, 201)
        self.assertEqual(runtime.create_kwargs["artifacts"]["worktree"], {"name": "feature-z"})

    def test_invalid_worktree_name_400(self) -> None:
        handler, _ = _post_mission(
            {"objective": "x", "query": "x", "worktree_name": "../escape"},
            with_project_context=True,
        )
        self.assertEqual(handler.status, 400)

    def test_invalid_effort_400(self) -> None:
        handler, _ = _post_mission({"objective": "x", "query": "x", "reasoning_effort": "turbo"})
        self.assertEqual(handler.status, 400)

    def test_cloud_alias_egress_preview(self) -> None:
        handler, _ = _post_mission({"objective": "x", "query": "x", "model_alias": "cloud_fallback"})
        self.assertTrue(handler.payload["cloud_egress"]["requires_approval"])

    def test_no_controls_no_extra_artifacts(self) -> None:
        _, runtime = _post_mission({"objective": "x", "query": "x"})
        artifacts = runtime.create_kwargs["artifacts"]
        self.assertNotIn("model_alias", artifacts)
        self.assertNotIn("reasoning_effort", artifacts)


class TestConsumers(unittest.TestCase):
    def test_model_alias_for_job_reads_artifact(self) -> None:
        job = AgentJob.create(kind="t", objective="o", input_query="q", artifacts={"model_alias": "local_cpp"})
        self.assertEqual(model_alias_for_job(job, "local_fast"), "local_cpp")

    def test_effort_to_max_steps(self) -> None:
        self.assertEqual(effort_to_max_steps(ReasoningEffort.NONE), 2)
        self.assertEqual(effort_to_max_steps(ReasoningEffort.MEDIUM), 8)
        self.assertEqual(effort_to_max_steps(ReasoningEffort.HIGH), 12)
        self.assertEqual(effort_to_max_steps(ReasoningEffort.XHIGH), 16)

    def test_max_steps_for_reads_artifact(self) -> None:
        executor = JobExecutor()
        job = AgentJob.create(kind="t", objective="o", input_query="q", artifacts={"max_decision_steps": 12})
        self.assertEqual(executor._max_steps_for(job), 12)


class TestCapabilities(unittest.TestCase):
    def test_capabilities_lists_controls(self) -> None:
        handler = _FakeHandler()
        dispatch_context_get(handler, _Parsed("/context/capabilities"))
        self.assertIn("local_default", handler.payload["model_aliases"])
        self.assertIn("high", handler.payload["reasoning_efforts"])
        self.assertEqual(handler.payload["effort_to_max_steps"]["high"], 12)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
