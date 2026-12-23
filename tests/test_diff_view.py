"""Tests for the safe diff view-model + checkpoint explorer (GAP-NEXO-004)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.diff_view import (
    build_checkpoint_preview,
    build_checkpoints_view,
    build_diff_view,
)
from nexo.http_routes_runtime import dispatch_runtime_get
from nexo.job_memory import JobWorkingMemory, SemanticCheckpoint
from nexo.jobs import AgentJob
from nexo.project_context import ProjectContextManager

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


def _job_with_patch(changes, **extra_artifacts) -> AgentJob:
    artifacts = {"proposed_patch": {"changes": changes, "risk_class": "FILE_WRITE"}, **extra_artifacts}
    return AgentJob.create(kind="debug", objective="o", input_query="q", artifacts=artifacts)


class TestDiffView(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".git").mkdir()
        self.ctx = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> None:
        (self.ctx.root_path / rel).write_text(content, encoding="utf-8")

    def test_replace_diff(self) -> None:
        self._write("a.py", "old line\n")
        job = _job_with_patch([{"path": "a.py", "operation": "replace", "content": "new line\n"}])
        view = build_diff_view(job, project_context=self.ctx)
        self.assertTrue(view["has_changes"])
        change = view["files"][0]
        self.assertEqual(change["path"], "a.py")
        self.assertGreaterEqual(change["additions"], 1)
        self.assertGreaterEqual(change["deletions"], 1)
        self.assertNotEqual(change["pre_hash"], change["post_hash"])
        self.assertIn("new line", change["hunks"])

    def test_create_diff(self) -> None:
        job = _job_with_patch([{"path": "b.py", "operation": "create", "content": "x = 1\ny = 2\n"}])
        view = build_diff_view(job, project_context=self.ctx)
        change = view["files"][0]
        self.assertEqual(change["operation"], "create")
        self.assertEqual(change["deletions"], 0)
        self.assertGreaterEqual(change["additions"], 2)

    def test_no_patch(self) -> None:
        job = AgentJob.create(kind="t", objective="o", input_query="q")
        view = build_diff_view(job, project_context=self.ctx)
        self.assertFalse(view["has_changes"])
        self.assertEqual(view["files"], [])

    def test_diff_redacted(self) -> None:
        job = _job_with_patch([{"path": "c.py", "operation": "create", "content": f"token = '{FAKE_TOKEN}'\n"}])
        view = build_diff_view(job, project_context=self.ctx)
        self.assertNotIn(FAKE_TOKEN, view["files"][0]["hunks"])

    def test_no_project_context_degrades(self) -> None:
        job = _job_with_patch([{"path": "a.py", "operation": "replace", "content": "z\n"}])
        view = build_diff_view(job, project_context=None)
        self.assertTrue(view["has_changes"])  # still builds, before="" (no disk read)


class TestCheckpoints(unittest.TestCase):
    def _job_with_checkpoints(self, *checkpoints) -> AgentJob:
        memory = JobWorkingMemory(job_id="j1", semantic_checkpoints=tuple(checkpoints))
        return AgentJob.create(kind="t", objective="o", input_query="q", artifacts={"working_memory": memory.to_dict()})

    def test_list_checkpoints(self) -> None:
        cp = SemanticCheckpoint(
            checkpoint_id="chk_0001", phase="plan", summary="hice X", state_hash="deadbeef", files_touched=("a.py",)
        )
        view = build_checkpoints_view(self._job_with_checkpoints(cp))
        self.assertEqual(view["count"], 1)
        self.assertEqual(view["checkpoints"][0]["checkpoint_id"], "chk_0001")
        self.assertFalse(view["restore_supported"])

    def test_checkpoint_redacted_hash_preserved(self) -> None:
        cp = SemanticCheckpoint(
            checkpoint_id="chk_0001", phase="run", summary=f"vi {FAKE_TOKEN}", state_hash="da39a3ee5e6b4b0d"
        )
        view = build_checkpoints_view(self._job_with_checkpoints(cp))
        payload = view["checkpoints"][0]
        self.assertNotIn(FAKE_TOKEN, str(payload))
        self.assertEqual(payload["state_hash"], "da39a3ee5e6b4b0d")  # structural preserved

    def test_preview_found_and_missing(self) -> None:
        cp = SemanticCheckpoint(checkpoint_id="chk_0001", phase="plan", summary="s")
        job = self._job_with_checkpoints(cp)
        preview = build_checkpoint_preview(job, "chk_0001")
        self.assertIsNotNone(preview)
        self.assertFalse(preview["mutates"])
        self.assertIsNone(build_checkpoint_preview(job, "chk_9999"))


class _FakeRuntime:
    def __init__(self, job):
        self._job = job

    def get_job(self, job_id):
        return self._job


class _FakeHandler:
    def __init__(self, runtime):
        self.runtime = runtime
        self.tool_registry = None
        self.status = None
        self.payload = None

    def _json(self, code, payload):
        self.status = code
        self.payload = payload


class _Parsed:
    def __init__(self, path):
        self.path = path
        self.query = ""


class TestDiffEndpoint(unittest.TestCase):
    def test_diff_endpoint(self) -> None:
        job = _job_with_patch([{"path": "a.py", "operation": "create", "content": "x\n"}])
        handler = _FakeHandler(_FakeRuntime(job))
        handled = dispatch_runtime_get(handler, _Parsed("/missions/j1/diff"))
        self.assertTrue(handled)
        self.assertEqual(handler.status, 200)
        self.assertTrue(handler.payload["has_changes"])

    def test_checkpoints_endpoint(self) -> None:
        job = AgentJob.create(kind="t", objective="o", input_query="q")
        handler = _FakeHandler(_FakeRuntime(job))
        dispatch_runtime_get(handler, _Parsed("/missions/j1/checkpoints"))
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.payload["count"], 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
