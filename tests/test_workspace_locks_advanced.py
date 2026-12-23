from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.jobs import JobStatus
from nexo.workspace_locks import (
    WorkspaceLockManager,
    scope_for_target,
)


class ScopeInferenceTests(unittest.TestCase):
    def test_scopes(self) -> None:
        self.assertEqual(scope_for_target("chatbot/core.py"), "file")
        self.assertEqual(scope_for_target("chatbot"), "folder")
        self.assertEqual(scope_for_target("chatbot/sub"), "folder")
        self.assertEqual(scope_for_target("."), "workspace")
        self.assertEqual(scope_for_target("**"), "workspace")


class AdvancedLockTests(unittest.TestCase):
    def _mgr(self, tmp: str) -> WorkspaceLockManager:
        return WorkspaceLockManager.for_data_dir(Path(tmp))

    def test_folder_write_conflicts_inner_file(self) -> None:
        with TemporaryDirectory() as tmp:
            m = self._mgr(tmp)
            self.assertTrue(m.acquire(job_id="A", targets=("chatbot/core.py",), mode="write").ok)
            res = m.acquire(job_id="B", targets=("chatbot",), mode="write")
            self.assertFalse(res.ok)
            self.assertEqual(res.state, "conflict_pending")

    def test_workspace_lock_blocks_lower_scopes(self) -> None:
        with TemporaryDirectory() as tmp:
            m = self._mgr(tmp)
            self.assertTrue(m.acquire(job_id="A", targets=(".",), mode="write").ok)
            res = m.acquire(job_id="B", targets=("chatbot/core.py",), mode="write")
            self.assertFalse(res.ok)

    def _mgr_with_clock(self, tmp: str) -> tuple[WorkspaceLockManager, dict[str, timedelta]]:
        # T5 de-flake: reloj inyectado (API ya existente del manager) en vez de
        # time.sleep contra el lease real; el test controla el paso del tiempo
        # sin depender del jitter del scheduler de CI.
        start = datetime.now(timezone.utc)
        offset = {"delta": timedelta()}
        manager = WorkspaceLockManager(Path(tmp) / "workspace_locks.json", clock=lambda: start + offset["delta"])
        return manager, offset

    def test_ttl_expiry_requires_explicit_prune_before_reacquire(self) -> None:
        with TemporaryDirectory() as tmp:
            m, offset = self._mgr_with_clock(tmp)
            m.acquire(job_id="A", targets=("x.py",), mode="write", lease_seconds=1)
            self.assertEqual(len(m.list_locks()), 1)
            offset["delta"] = timedelta(seconds=2)
            self.assertEqual(len(m.list_locks()), 1)
            self.assertTrue(m.list_locks()[0].is_expired_at(datetime.now(timezone.utc) + offset["delta"]))
            self.assertFalse(m.acquire(job_id="B", targets=("x.py",), mode="write").ok)
            self.assertEqual(len(m.prune_expired()), 1)
            self.assertEqual(len(m.list_locks()), 0)
            self.assertTrue(m.acquire(job_id="B", targets=("x.py",), mode="write").ok)

    def test_prune_expired_returns_dropped(self) -> None:
        with TemporaryDirectory() as tmp:
            m, offset = self._mgr_with_clock(tmp)
            m.acquire(job_id="A", targets=("x.py",), mode="write", lease_seconds=1)
            offset["delta"] = timedelta(seconds=2)
            pruned = m.prune_expired()
            self.assertEqual(len(pruned), 1)
            self.assertTrue(pruned[0].is_expired_at(datetime.now(timezone.utc) + offset["delta"]))

    def test_force_release_marks_state(self) -> None:
        with TemporaryDirectory() as tmp:
            m = self._mgr(tmp)
            m.acquire(job_id="A", targets=("y.py",), mode="write")
            released = m.force_release("A", reason="operator")
            self.assertEqual(len(released), 1)
            self.assertEqual(released[0].state, "force_released")
            self.assertEqual(len(m.list_locks()), 0)

    def test_lock_to_dict_has_scope_and_expiry(self) -> None:
        with TemporaryDirectory() as tmp:
            m = self._mgr(tmp)
            res = m.acquire(job_id="A", targets=("a/b.py",), mode="write")
            d = res.acquired[0].to_dict()
            self.assertEqual(d["scope"], "file")
            self.assertIn("expires_at", d)
            self.assertFalse(d["expired"])

    def test_concurrent_managers_serialize_acquire(self) -> None:
        with TemporaryDirectory() as tmp:
            managers = [self._mgr(tmp), self._mgr(tmp)]

            def acquire(index: int) -> bool:
                return managers[index].acquire(job_id=f"job-{index}", targets=("shared.py",), mode="write").ok

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(acquire, (0, 1)))

            self.assertEqual(results.count(True), 1)
            self.assertEqual(len(managers[0].list_locks()), 1)


class RuntimeConflictIntegrationTests(unittest.TestCase):
    def test_runtime_records_conflict_resolution(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            store = JobStore(root / "jobs")
            runtime = AgentRuntime(job_store=store, executor=JobExecutor())
            # Pre-lock a path under a different job.
            runtime.workspace_locks.acquire(job_id="other", targets=("app.py",), mode="write")
            job = runtime.create_job(kind="patch", objective="edit app", input_query="edit", affected_paths=("app.py",))
            updated = runtime.get_job(job.job_id)
            self.assertFalse(updated.artifacts.get("file_changes_enabled", True))
            self.assertIn("mission_conflict", updated.artifacts)
            self.assertEqual(updated.artifacts["mission_conflict"]["resolution"], "plan_without_write")
            self.assertIn("conflict_resolution", updated.artifacts)
            self.assertTrue(updated.artifacts.get("conflict_id"))
            self.assertEqual(len(runtime.list_conflicts(job_id=job.job_id)), 1)
            events = [e.get("event_type") for e in updated.execution_trace]
            self.assertIn("workspace_conflict_created", events)
            self.assertIn("workspace_conflict_resolved", events)
            self.assertIn("workspace_lock_conflict", events)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_wait_strategy_marks_job_waiting(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-wait-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
            runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
            waiting = runtime.create_job(
                kind="patch",
                objective="wait for app",
                input_query="wait",
                affected_paths=("app.py",),
                lock_strategy="wait",
            )
            self.assertTrue(waiting.artifacts["waiting_for_lock"])
            self.assertEqual(waiting.artifacts["lock_strategy"], "wait")
            self.assertFalse(waiting.artifacts["file_changes_enabled"])
            self.assertIsNone(runtime.scheduler.select_next(runtime.list_jobs()))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_scheduler_uses_conflict_manager_not_only_waiting_artifact(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-sched-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
            runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
            waiting = runtime.create_job(
                kind="patch",
                objective="wait via manager",
                input_query="wait",
                affected_paths=("app.py",),
                lock_strategy="wait",
            )
            mutated = waiting.with_runtime_payload(artifacts={"waiting_for_lock": False})
            runtime.job_store.save(mutated)

            self.assertIsNone(runtime.scheduler.select_next(runtime.list_jobs()))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_cancel_blocked_strategy_cancels_job_cleanly(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-cancel-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
            runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
            cancelled = runtime.create_job(
                kind="patch",
                objective="cancel app edit",
                input_query="cancel",
                affected_paths=("app.py",),
                lock_strategy="cancel_blocked",
            )
            self.assertEqual(cancelled.status, JobStatus.CANCELLED.value)
            conflict = runtime.list_conflicts(job_id=cancelled.job_id)[0]
            self.assertEqual(conflict.state, "cancelled")
            self.assertTrue(Path(str(cancelled.artifacts.get("mission_report_path", ""))).exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_merge_plan_strategy_generates_safe_plan(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-merge-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
            runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
            merged = runtime.create_job(
                kind="patch",
                objective="merge app edit",
                input_query="merge",
                affected_paths=("app.py",),
                lock_strategy="merge_plan",
            )
            merge_plan = merged.artifacts.get("merge_plan")
            self.assertIsInstance(merge_plan, dict)
            self.assertFalse(merge_plan["can_auto_apply"])
            self.assertFalse(merged.artifacts["file_changes_enabled"])
            self.assertEqual(
                len([lk for lk in runtime.workspace_locks.list_locks() if lk.owner_job_id == merged.job_id]), 0
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_retry_after_release_reacquires_lock(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-retry-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
            runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
            waiting = runtime.create_job(
                kind="patch",
                objective="retry app edit",
                input_query="retry",
                affected_paths=("app.py",),
                lock_strategy="wait",
            )
            conflict_id = str(waiting.artifacts["conflict_id"])
            runtime.workspace_locks.release_job("owner")
            runtime.conflict_resolution.mark_owner_released("owner")
            conflict = runtime.resolve_conflict(conflict_id, strategy="retry_after_release")
            retried = runtime.get_job(waiting.job_id)
            self.assertEqual(conflict.state, "resolved")
            self.assertFalse(retried.artifacts["waiting_for_lock"])
            self.assertTrue(retried.artifacts["file_changes_enabled"])
            self.assertTrue(any(lock.owner_job_id == waiting.job_id for lock in runtime.workspace_locks.list_locks()))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_same_job_reapply_does_not_duplicate_conflict(self) -> None:
        import shutil
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"confl-idem-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            runtime = AgentRuntime(job_store=JobStore(root / "jobs"), executor=JobExecutor())
            runtime.workspace_locks.acquire(job_id="owner", targets=("app.py",), mode="write")
            created = runtime.create_job(
                kind="patch", objective="idempotent", input_query="idempotent", affected_paths=("app.py",)
            )
            runtime._apply_workspace_locks(runtime.get_job(created.job_id))
            self.assertEqual(len(runtime.list_conflicts(job_id=created.job_id)), 1)
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
