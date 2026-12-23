from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.agent_profiles import AgentProfileRegistry, default_agent_profile_registry
from nexo.agent_runtime import AgentRuntime
from nexo.jobs import JobStatus
from nexo.network_policy import NetworkPolicy, default_network_policy
from nexo.workspace_locks import WorkspaceLockManager, WorkspaceLockStateError


class NetworkPolicyTests(unittest.TestCase):
    def test_default_denies_unknown_tool(self) -> None:
        decision = default_network_policy().check("rm_rf")
        self.assertFalse(decision.allowed)

    def test_docs_fetch_requires_approval_by_default(self) -> None:
        decision = NetworkPolicy().check("docs_fetch", url="https://docs.python.org/3/")
        self.assertTrue(decision.requires_approval)
        self.assertFalse(decision.allowed)

    def test_docs_fetch_allowed_when_approved_and_official(self) -> None:
        decision = NetworkPolicy().check("docs_fetch", url="https://docs.python.org/3/library/json.html", approved=True)
        self.assertTrue(decision.allowed)

    def test_arbitrary_web_is_ask_strict(self) -> None:
        decision = NetworkPolicy().check("web_fetch", url="http://example.com")
        self.assertEqual(decision.policy, "ask_strict")
        self.assertFalse(decision.allowed)

    def test_package_metadata_lookup_requires_approval(self) -> None:
        decision = NetworkPolicy().check("package_metadata_lookup", url="https://pypi.org/project/fastapi/")
        self.assertEqual(decision.policy, "ask")
        self.assertTrue(decision.requires_approval)
        self.assertFalse(decision.allowed)

    def test_docs_fetch_non_official_url_stays_blocked_after_approval(self) -> None:
        decision = NetworkPolicy().check("docs_fetch", url="https://random.example/blog", approved=True)
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.requires_approval)

    def test_docs_fetch_rejects_docs_named_evil_host(self) -> None:
        decision = NetworkPolicy().check("docs_fetch", url="https://evil-docs.example/a", approved=True)
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.requires_approval)

    def test_url_redacted_in_dict(self) -> None:
        decision = NetworkPolicy().check("web_fetch", url="https://x.com?token=ghp_aaaaaaaaaaaaaaaaaaaa")
        self.assertNotIn("ghp_aaaaaaaaaaaaaaaaaaaa", str(decision.to_dict()))


class AgentProfileTests(unittest.TestCase):
    def test_default_registry_has_all_profiles(self) -> None:
        registry = default_agent_profile_registry()
        names = {p.name for p in registry.list_profiles()}
        self.assertTrue({"debugger", "architect", "reviewer", "test_writer", "security_auditor"} <= names)

    def test_debug_objective_selects_debugger(self) -> None:
        registry = AgentProfileRegistry()
        selected = registry.select_for_objective("corrige el bug del traceback")
        names = [p.name for p in selected]
        self.assertIn("debugger", names)
        self.assertEqual(len(names), len(set(names)))

    def test_architecture_review_selects_architect_and_reviewer(self) -> None:
        registry = AgentProfileRegistry()
        names = {p.name for p in registry.select_for_objective("revisa esta arquitectura")}
        self.assertIn("architect", names)
        self.assertIn("reviewer", names)

    def test_implementation_selects_refactor_agent(self) -> None:
        registry = AgentProfileRegistry()
        names = {p.name for p in registry.select_for_objective("implementa una feature nueva")}
        self.assertIn("refactor_agent", names)

    def test_security_objective_adds_auditor(self) -> None:
        registry = AgentProfileRegistry()
        selected = registry.select_for_objective("revisa manejo de secret y .env")
        self.assertIn("security_auditor", {p.name for p in selected})

    def test_docs_and_performance_select_specialists(self) -> None:
        registry = AgentProfileRegistry()
        names = {p.name for p in registry.select_for_objective("documenta README y revisa performance")}
        self.assertIn("doc_writer", names)
        self.assertIn("performance_profiler", names)

    def test_fallback_profile_when_no_match(self) -> None:
        registry = AgentProfileRegistry()
        selected = registry.select_for_objective("xyzzy")
        self.assertTrue(selected)


class WorkspaceLockTests(unittest.TestCase):
    def test_acquire_and_release(self) -> None:
        with TemporaryDirectory() as tmp:
            mgr = WorkspaceLockManager.for_data_dir(Path(tmp))
            result = mgr.acquire(job_id="j1", targets=("a.py",), mode="write")
            self.assertTrue(result.ok)
            self.assertEqual(len(mgr.list_locks()), 1)
            released = mgr.release_job("j1")
            self.assertEqual(len(released), 1)
            self.assertEqual(len(mgr.list_locks()), 0)

    def test_write_write_conflict(self) -> None:
        with TemporaryDirectory() as tmp:
            mgr = WorkspaceLockManager.for_data_dir(Path(tmp))
            mgr.acquire(job_id="j1", targets=("a.py",), mode="write")
            conflict = mgr.acquire(job_id="j2", targets=("a.py",), mode="write")
            self.assertFalse(conflict.ok)
            self.assertEqual(conflict.state, "conflict_pending")

    def test_read_read_no_conflict(self) -> None:
        with TemporaryDirectory() as tmp:
            mgr = WorkspaceLockManager.for_data_dir(Path(tmp))
            mgr.acquire(job_id="j1", targets=("a.py",), mode="read")
            ok = mgr.acquire(job_id="j2", targets=("a.py",), mode="read")
            self.assertTrue(ok.ok)

    def test_folder_write_conflicts_with_child_file(self) -> None:
        with TemporaryDirectory() as tmp:
            mgr = WorkspaceLockManager.for_data_dir(Path(tmp))
            mgr.acquire(job_id="j1", targets=("chatbot",), mode="write")
            conflict = mgr.acquire(job_id="j2", targets=("chatbot/core.py",), mode="write")
            self.assertFalse(conflict.ok)

    def test_corrupt_lock_file_fails_closed_without_overwrite(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock_file = root / "workspace_locks.json"
            lock_file.write_text("{not-json", encoding="utf-8")
            mgr = WorkspaceLockManager.for_data_dir(root)
            with self.assertRaises(WorkspaceLockStateError):
                mgr.list_locks()
            self.assertEqual(lock_file.read_text(encoding="utf-8"), "{not-json")

    def test_same_job_reacquire_is_idempotent(self) -> None:
        with TemporaryDirectory() as tmp:
            mgr = WorkspaceLockManager.for_data_dir(Path(tmp))
            mgr.acquire(job_id="j1", targets=("a.py",), mode="write")
            again = mgr.acquire(job_id="j1", targets=("a.py",), mode="write")
            self.assertTrue(again.ok)

    def test_runtime_releases_locks_on_cancel(self) -> None:
        with TemporaryDirectory() as tmp:
            runtime = AgentRuntime.for_project(project_root=Path(tmp), data_dir=Path(tmp))
            job = runtime.create_job(
                kind="build",
                objective="modifica app",
                input_query="modifica app",
                affected_paths=("app.py",),
            )
            self.assertEqual(len(runtime.workspace_locks.list_locks()), 1)

            runtime.cancel_job(job.job_id)

            self.assertEqual(runtime.workspace_locks.list_locks(), ())

    def test_runtime_conflict_switches_to_plan_without_write(self) -> None:
        with TemporaryDirectory() as tmp:
            runtime = AgentRuntime.for_project(project_root=Path(tmp), data_dir=Path(tmp))
            runtime.create_job(
                kind="build",
                objective="modifica app",
                input_query="modifica app",
                affected_paths=("app.py",),
            )
            second = runtime.create_job(
                kind="build",
                objective="modifica app tambien",
                input_query="modifica app tambien",
                affected_paths=("app.py",),
            )

            self.assertEqual(second.artifacts["lock_strategy"], "plan_without_write")
            self.assertFalse(second.artifacts["file_changes_enabled"])

    def test_runtime_releases_locks_on_failed_and_completed_terminal_states(self) -> None:
        with TemporaryDirectory() as tmp:
            runtime = AgentRuntime.for_project(project_root=Path(tmp), data_dir=Path(tmp))
            completed = runtime.create_job(
                kind="build",
                objective="done",
                input_query="done",
                affected_paths=("done.py",),
            )
            completed = completed.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
            completed = completed.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
            runtime.job_store.save(completed)
            runtime._release_workspace_locks(completed)
            self.assertFalse(
                any(lock.owner_job_id == completed.job_id for lock in runtime.workspace_locks.list_locks())
            )
            failed = runtime.create_job(
                kind="build",
                objective="fail",
                input_query="fail",
                affected_paths=("fail.py",),
            )
            failed = failed.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.FAILED.value)
            runtime.job_store.save(failed)
            runtime._release_workspace_locks(failed)
            self.assertFalse(any(lock.owner_job_id == failed.job_id for lock in runtime.workspace_locks.list_locks()))

    def test_attach_cycle_result_releases_locks_for_terminal_states(self) -> None:
        with TemporaryDirectory() as tmp:
            runtime = AgentRuntime.for_project(project_root=Path(tmp), data_dir=Path(tmp))

            for status_flag, path in (
                ({}, "completed.py"),
                ({"blocked": True}, "blocked.py"),
                ({"failed": True}, "failed.py"),
            ):
                job = runtime.create_job(
                    kind="build",
                    objective=f"touch {path}",
                    input_query=f"touch {path}",
                    affected_paths=(path,),
                )
                runtime.job_store.save(job.transition_to(JobStatus.PLANNING.value))
                runtime.attach_cycle_result(
                    job.job_id,
                    plan=None,
                    pending_patch=None,
                    task_state=None,
                    artifacts={},
                    affected_paths=(path,),
                    final_result="done",
                    **status_flag,
                )
                self.assertFalse(
                    any(lock.owner_job_id == job.job_id for lock in runtime.workspace_locks.list_locks()),
                    f"lock for {path} was not released",
                )


if __name__ == "__main__":
    unittest.main()
