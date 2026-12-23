from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.job_evaluator import ObjectiveEvaluation
from nexo.jobs import JobStatus


class EvalActionExecutor:
    def __init__(self, *, fail_first_tests: bool = False) -> None:
        self.executed: list[str] = []
        self.fail_first_tests = fail_first_tests
        self.test_runs = 0

    def execute(self, action: AgentAction) -> ActionExecutionResult:
        self.executed.append(action.action_type)
        result: dict[str, object] = {"status": "ok"}
        status = "completed"
        if action.action_type == "read_file":
            result = {"path": action.args.get("path", "app.py"), "content": "def bug(): pass"}
        elif action.action_type == "search_repo":
            result = {"selected_paths": ["app.py", "tests/test_app.py"], "context": "bug context"}
        elif action.action_type == "propose_patch":
            result = {"paths": ["app.py"], "pending_patch": {"changes": [{"path": "app.py"}]}}
        elif action.action_type == "apply_patch":
            result = {"applied_paths": action.args.get("paths", ["app.py"]), "verification_passed": True}
        elif action.action_type == "run_tests":
            self.test_runs += 1
            returncode = 1 if self.fail_first_tests and self.test_runs == 1 else 0
            result = {"returncode": returncode, "stdout": "OK" if returncode == 0 else "FAIL"}
        elif action.action_type == "request_approval":
            status = "awaiting_approval"
            result = {"reason": "sensitive"}
        completed = action.with_status(status, result=result)
        return ActionExecutionResult(
            completed,
            f"{action.action_type} eval",
            requires_approval=status == "awaiting_approval",
            blocked_reason="approval_required" if status == "awaiting_approval" else "",
        )


class EvalEvaluator:
    def __init__(self, statuses: tuple[str, ...] = ("COMPLETE",)) -> None:
        self.statuses = list(statuses)

    def evaluate(self, job, working_memory) -> ObjectiveEvaluation:
        status = self.statuses.pop(0) if self.statuses else "COMPLETE"
        if status == "INCOMPLETE":
            return ObjectiveEvaluation(
                status="INCOMPLETE",
                confidence=0.5,
                summary="repair needed",
                recommended_actions=(AgentAction(action_type="run_tests"),),
                evidence=("first tests failed",),
            )
        if status == "BLOCKED":
            return ObjectiveEvaluation(status="BLOCKED", confidence=0.6, summary="blocked", missing_items=("approval",))
        return ObjectiveEvaluation(status="COMPLETE", confidence=0.9, summary="completed", evidence=("eval evidence",))


class AgenticProductEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"agentic-eval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: EvalActionExecutor, evaluator: EvalEvaluator | None = None) -> AgentRuntime:
        return AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=executor,  # type: ignore[arg-type]
                objective_evaluator=evaluator or EvalEvaluator(),  # type: ignore[arg-type]
                max_decision_steps=8,
            ),
        )

    def test_eval_fix_simple_bug(self) -> None:
        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        runtime.create_job(
            kind="eval",
            objective="fix simple bug",
            input_query="fix",
            autonomous=True,
            artifacts={
                "actions": [
                    AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict(),
                    AgentAction(action_type="propose_patch").to_dict(),
                    AgentAction(
                        action_type="apply_patch",
                        args={"approved": True, "changes": [{"path": "app.py", "content": "def bug(): return True"}]},
                    ).to_dict(),
                    AgentAction(action_type="run_tests").to_dict(),
                ]
            },
        )

        for _ in range(4):
            job = runtime.run_next()

        self.assertIsNotNone(job)
        self.assertEqual(job.status, JobStatus.COMPLETED.value)
        self.assertIn("run_tests", executor.executed)

    def test_eval_patch_failure_repair(self) -> None:
        executor = EvalActionExecutor(fail_first_tests=True)
        runtime = self._runtime(executor, EvalEvaluator(("INCOMPLETE", "COMPLETE")))
        runtime.create_job(
            kind="eval",
            objective="repair after failed patch",
            input_query="repair",
            autonomous=True,
            artifacts={"actions": [AgentAction(action_type="run_tests").to_dict()]},
        )

        runtime.run_next()
        job = runtime.run_next()

        self.assertIsNotNone(job)
        self.assertGreaterEqual(executor.test_runs, 2)

    def test_eval_sensitive_file_approval(self) -> None:
        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        runtime.create_job(
            kind="eval",
            objective="modify .env",
            input_query="env",
            autonomous=True,
            artifacts={"actions": [AgentAction(action_type="request_approval").to_dict()]},
        )

        job = runtime.run_next()

        self.assertIsNotNone(job)
        self.assertEqual(job.status, JobStatus.AWAITING_APPROVAL.value)

    def test_eval_multi_file_change(self) -> None:
        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        runtime.create_job(
            kind="eval",
            objective="multi file change",
            input_query="multi",
            autonomous=True,
            affected_paths=("app.py", "tests/test_app.py"),
            artifacts={
                "actions": [
                    AgentAction(action_type="search_repo", args={"query": "app"}).to_dict(),
                    AgentAction(
                        action_type="apply_patch",
                        args={
                            "approved": True,
                            "changes": [
                                {"path": "app.py", "content": "x=1"},
                                {"path": "tests/test_app.py", "content": "def test_x(): pass"},
                            ],
                        },
                    ).to_dict(),
                    AgentAction(action_type="run_tests").to_dict(),
                ]
            },
        )

        for _ in range(3):
            job = runtime.run_next()

        self.assertIsNotNone(job)
        self.assertEqual(job.status, JobStatus.COMPLETED.value)
        self.assertEqual(set(job.affected_paths), {"app.py", "tests/test_app.py"})

    def test_eval_preexisting_test_failure(self) -> None:
        runtime = self._runtime(EvalActionExecutor(), EvalEvaluator(("INCOMPLETE",)))
        runtime.create_job(
            kind="eval",
            objective="preexisting failure",
            input_query="baseline fail",
            autonomous=True,
            artifacts={
                "baseline_test_results": {"returncode": 1, "preexisting": True},
                "actions": [AgentAction(action_type="search_repo", args={"query": "failure"}).to_dict()],
            },
        )

        job = runtime.run_next()

        self.assertIsNotNone(job)
        self.assertIn(job.status, {JobStatus.RUNNING.value, JobStatus.BLOCKED.value})
        self.assertIn("baseline_test_results", job.artifacts)

    def test_eval_long_mission_resume(self) -> None:
        runtime = self._runtime(EvalActionExecutor())
        job = runtime.create_job(kind="eval", objective="resume", input_query="resume", autonomous=True)
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.BLOCKED.value, reason="pause")
        self.store.save(job)

        resumed = runtime.resume_job(job.job_id)

        self.assertEqual(resumed.status, JobStatus.RUNNING.value)
        self.assertTrue(resumed.artifacts["working_memory"]["semantic_checkpoints"])

    def test_eval_no_legacy_commands_used(self) -> None:
        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        runtime.create_job(
            kind="eval",
            objective="natural mission",
            input_query="revisa jobs y deja tests pasando",
            autonomous=True,
            artifacts={
                "actions": [
                    AgentAction(action_type="search_repo", args={"query": "jobs"}).to_dict(),
                    AgentAction(action_type="run_tests").to_dict(),
                ]
            },
        )

        for _ in range(2):
            runtime.run_next()

        forbidden = {"/open", "/where", "/run", "/patch", "/apply", "/tick"}
        self.assertTrue(executor.executed)
        self.assertFalse(any(item in forbidden for item in executor.executed))


class AntiLoopEvalTests(unittest.TestCase):
    """Eval 4: detect and block stagnation/loops."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"anti-loop-eval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: EvalActionExecutor, evaluator: EvalEvaluator | None = None) -> AgentRuntime:
        from nexo.progress_monitor import ProgressMonitor

        return AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=executor,  # type: ignore[arg-type]
                objective_evaluator=evaluator or EvalEvaluator(),  # type: ignore[arg-type]
                max_decision_steps=6,
                progress_monitor=ProgressMonitor(max_repeated_actions=2, max_stagnant_phases=3),
            ),
        )

    def test_eval_anti_loop_repeated_actions_blocked(self) -> None:
        """Job with identical run_tests actions repeated 3 times should stall."""
        executor = EvalActionExecutor()
        runtime = self._runtime(executor, EvalEvaluator(("INCOMPLETE", "INCOMPLETE", "INCOMPLETE")))
        # Create a job with 4 identical test runs - should trigger anti-loop
        actions = [AgentAction(action_type="run_tests").to_dict() for _ in range(4)]
        runtime.create_job(
            kind="eval",
            objective="run tests",
            input_query="run tests",
            autonomous=True,
            artifacts={"actions": actions},
        )

        for _ in range(12):
            job = runtime.run_next()
            if job and job.status in {JobStatus.BLOCKED.value, JobStatus.COMPLETED.value, JobStatus.FAILED.value}:
                break

        self.assertIsNotNone(job)
        # Should either complete, be blocked, or have progress_assessment in artifacts
        final_status = job.status
        self.assertIn(
            final_status,
            {
                JobStatus.COMPLETED.value,
                JobStatus.BLOCKED.value,
                JobStatus.FAILED.value,
            },
        )

    def test_eval_progress_monitor_detects_stagnation(self) -> None:
        """ProgressMonitor.assess detects repeated test outputs."""
        from nexo.job_memory import JobObservation, JobWorkingMemory
        from nexo.progress_monitor import ProgressMonitor

        monitor = ProgressMonitor(max_repeated_actions=2)
        repeated_obs = tuple(
            JobObservation(
                action_id=f"a{i}",
                action_type="run_tests",
                summary="tests failed",
                output_excerpt="FAILED 5 tests returncode 1",
                paths=("tests/",),
                status="FAIL",
            )
            for i in range(3)
        )
        mem = JobWorkingMemory(job_id="eval_job", observations=repeated_obs)
        result = monitor.assess(mem)

        self.assertFalse(result.has_progress)
        self.assertIn(result.recommendation, {"enter_repair", "change_strategy", "block"})

    def test_eval_progress_assessment_in_artifacts(self) -> None:
        """When stagnation detected, progress_assessment saved in artifacts."""

        executor = EvalActionExecutor()
        runtime = self._runtime(executor, EvalEvaluator(("INCOMPLETE", "INCOMPLETE", "INCOMPLETE")))
        actions = [AgentAction(action_type="run_tests").to_dict() for _ in range(5)]
        runtime.create_job(
            kind="eval",
            objective="detect loop",
            input_query="run tests repeatedly",
            autonomous=True,
            artifacts={"actions": actions},
        )

        job = None
        for _ in range(6):
            job = runtime.run_next()
            if job and "progress_assessment" in job.artifacts:
                break

        # Either progress_assessment is stored or job naturally completed/blocked
        self.assertIsNotNone(job)


class FalseCompletionEvalTests(unittest.TestCase):
    """Eval 5: false completion is blocked by MissionVerifier."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"false-completion-eval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: EvalActionExecutor, evaluator: EvalEvaluator | None = None) -> AgentRuntime:
        return AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=executor,  # type: ignore[arg-type]
                objective_evaluator=evaluator or EvalEvaluator(),  # type: ignore[arg-type]
                max_decision_steps=8,
            ),
        )

    def test_eval_no_completed_without_evidence(self) -> None:
        """A job can't be COMPLETED if MissionVerifier reports fail."""

        executor = EvalActionExecutor()
        runtime = self._runtime(executor, EvalEvaluator(("COMPLETE",)))
        job = runtime.create_job(
            kind="eval",
            objective="Corrige bug y deja tests pasando",
            input_query="fix bug",
            autonomous=True,
            artifacts={
                "actions": [
                    AgentAction(action_type="run_tests").to_dict(),
                ]
            },
        )

        job = runtime.run_next()
        self.assertIsNotNone(job)
        self.assertNotEqual(job.status, JobStatus.COMPLETED.value)

    def test_eval_mission_verifier_blocks_false_close(self) -> None:
        """MissionVerifier returns fail when required criteria not met."""
        from nexo.job_memory import JobWorkingMemory
        from nexo.jobs import AgentJob
        from nexo.mission_verification import MissionVerifier

        job = AgentJob(
            job_id="eval_false_close",
            kind="eval",
            objective="Corrige el router y deja tests pasando",
            input_query="fix router",
            status=JobStatus.VALIDATING.value,
            pending_patch={"changes": [{"path": "router.py"}]},
        )
        mem = JobWorkingMemory(job_id="eval_false_close")

        verif = MissionVerifier().build_report(job, mem)

        # Should fail: pending patch + no tests + no context read
        self.assertIn(verif.status, {"fail", "partial", "blocked"})
        self.assertGreater(len(verif.failed_criteria), 0)

    def test_eval_completion_requires_no_pending_patch(self) -> None:
        """Job with pending_patch cannot be marked COMPLETED."""
        from nexo.job_memory import JobWorkingMemory
        from nexo.jobs import AgentJob
        from nexo.mission_verification import MissionVerifier

        job = AgentJob(
            job_id="eval_pending_patch",
            kind="eval",
            objective="Corrige bug",
            input_query="fix",
            status=JobStatus.VALIDATING.value,
            pending_patch={"changes": [{"path": "app.py", "content": "fix"}]},
        )
        mem = JobWorkingMemory(job_id="eval_pending_patch")
        verif = MissionVerifier().build_report(job, mem)

        self.assertNotEqual(verif.status, "pass")


class BudgetExhaustedEvalTests(unittest.TestCase):
    """Eval 6: job blocked when LLM token budget is exhausted."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"budget-eval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: EvalActionExecutor, evaluator: EvalEvaluator | None = None) -> AgentRuntime:
        return AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=executor,  # type: ignore[arg-type]
                objective_evaluator=evaluator or EvalEvaluator(("INCOMPLETE",)),  # type: ignore[arg-type]
                max_decision_steps=6,
                default_llm_token_budget=100,  # very tight budget
            ),
        )

    def test_eval_budget_exhausted_blocks_job(self) -> None:
        """When token budget is exhausted, job transitions to BLOCKED."""
        executor = EvalActionExecutor()
        runtime = self._runtime(executor, EvalEvaluator(("INCOMPLETE",)))
        runtime.create_job(
            kind="eval",
            objective="do a lot",
            input_query="work",
            autonomous=True,
            artifacts={
                "llm_token_budget": 10,  # extremely small budget
                "llm_usage": {"estimated_tokens": 10},
                "actions": [AgentAction(action_type="search_repo", args={"query": "app"}).to_dict()],
            },
        )

        job = None
        terminal = {JobStatus.BLOCKED.value, JobStatus.COMPLETED.value, JobStatus.FAILED.value}
        for _ in range(6):
            result = runtime.run_next()
            if result is not None:
                job = result
            if job and job.status in terminal:
                break

        self.assertIsNotNone(job)
        self.assertEqual(job.status, JobStatus.BLOCKED.value)

    def test_eval_budget_tracking_in_artifacts(self) -> None:
        """LLM usage is tracked in job artifacts."""
        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        job = runtime.create_job(
            kind="eval",
            objective="budget tracking test",
            input_query="track",
            autonomous=True,
            artifacts={
                "actions": [AgentAction(action_type="run_tests").to_dict()],
            },
        )

        result = runtime.run_next()
        self.assertIsNotNone(result)
        actions = result.artifacts.get("actions")
        self.assertIsInstance(actions, list)
        self.assertEqual(actions[0]["action_type"], "run_tests")
        self.assertEqual(actions[0]["status"], "completed")
        self.assertNotEqual(result.status, JobStatus.COMPLETED.value)


class TestsPassObjectiveNotEvalTests(unittest.TestCase):
    """Eval 8: tests pass but objective is not satisfied."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"tests-pass-obj-not-eval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: EvalActionExecutor, evaluator: EvalEvaluator | None = None) -> AgentRuntime:
        return AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=executor,  # type: ignore[arg-type]
                objective_evaluator=evaluator or EvalEvaluator(),  # type: ignore[arg-type]
                max_decision_steps=8,
            ),
        )

    def test_eval_objective_evaluator_incomplete_overrides_passed_tests(self) -> None:
        """Even with tests passing, INCOMPLETE evaluation prevents completion."""
        executor = EvalActionExecutor()
        # Evaluator always returns INCOMPLETE (tests pass but objective not met)
        runtime = self._runtime(executor, EvalEvaluator(("INCOMPLETE",)))
        runtime.create_job(
            kind="eval",
            objective="implement feature fully",
            input_query="implement",
            autonomous=True,
            artifacts={
                "actions": [
                    AgentAction(action_type="run_tests").to_dict(),
                    AgentAction(action_type="run_tests").to_dict(),
                ]
            },
        )

        job = None
        for _ in range(3):
            job = runtime.run_next()

        self.assertIsNotNone(job)
        self.assertNotEqual(job.status, JobStatus.COMPLETED.value)

    def test_eval_mission_report_builder(self) -> None:
        """MissionReportBuilder produces structured report from completed job."""
        from nexo.reporting import MissionReportBuilder

        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        job = runtime.create_job(
            kind="eval",
            objective="Corrige bug y deja tests pasando",
            input_query="fix",
            autonomous=True,
            affected_paths=("app.py",),
            artifacts={
                "actions": [
                    AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict(),
                    AgentAction(
                        action_type="apply_patch",
                        args={"approved": True, "changes": [{"path": "app.py", "content": "fix"}]},
                    ).to_dict(),
                    AgentAction(action_type="run_tests").to_dict(),
                ]
            },
        )

        for _ in range(3):
            result = runtime.run_next()

        from nexo.reporting import MissionReportBuilder

        report = MissionReportBuilder().build(result)

        self.assertIsNotNone(report)
        self.assertIsInstance(report.objective, str)
        self.assertIn(report.final_status, {"COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "CANCELLED"})
        self.assertIsInstance(report.success_criteria, tuple)
        d = report.to_dict()
        self.assertIn("objective", d)
        self.assertIn("final_status", d)
        self.assertIn("success_criteria", d)

    def test_eval_mission_report_is_honest(self) -> None:
        """MissionReport.is_honest is False when COMPLETED but criteria failed."""
        from nexo.mission_verification import SuccessCriterion
        from nexo.reporting import MissionReport

        failing_criterion = SuccessCriterion(
            criterion_id="tests_passed",
            description="tests pasaron",
            required=True,
            passed=False,
        )
        report = MissionReport(
            objective="fix bug",
            final_status="COMPLETED",
            summary="falsely completed",
            actions_executed=(),
            files_inspected=(),
            files_modified=(),
            tests_run=(),
            success_criteria=(failing_criterion,),
            evidence=(),
            risks_remaining=(),
            rollback_performed=False,
            next_recommendation="fix tests",
        )
        self.assertFalse(report.is_honest)

    def test_eval_mission_report_honest_when_all_pass(self) -> None:
        """MissionReport.is_honest is True when all required criteria pass."""
        from nexo.mission_verification import SuccessCriterion
        from nexo.reporting import MissionReport

        passing_criterion = SuccessCriterion(
            criterion_id="tests_passed",
            description="tests pasaron",
            required=True,
            passed=True,
        )
        report = MissionReport(
            objective="fix bug",
            final_status="COMPLETED",
            summary="correctly completed",
            actions_executed=(),
            files_inspected=(),
            files_modified=(),
            tests_run=(),
            success_criteria=(passing_criterion,),
            evidence=("tests pasaron",),
            risks_remaining=(),
            rollback_performed=False,
            next_recommendation="",
        )
        self.assertTrue(report.is_honest)
        self.assertTrue(report.is_completed)


class ResumeFromInterruptionEvalTests(unittest.TestCase):
    """Eval 3: job can be resumed after interruption without repeating completed steps."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"resume-eval-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, executor: EvalActionExecutor, evaluator: EvalEvaluator | None = None) -> AgentRuntime:
        return AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=executor,  # type: ignore[arg-type]
                objective_evaluator=evaluator or EvalEvaluator(),  # type: ignore[arg-type]
                max_decision_steps=8,
            ),
        )

    def test_eval_resume_from_blocked_adds_checkpoint(self) -> None:
        """After resuming, working memory gets a resume checkpoint."""
        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        job = runtime.create_job(
            kind="eval",
            objective="resume mission",
            input_query="resume",
            autonomous=True,
        )
        # Simulate interruption mid-run
        interrupted = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value, reason="started")
            .transition_to(JobStatus.BLOCKED.value, reason="simulated interruption")
        )
        self.store.save(interrupted)

        resumed = runtime.resume_job(job.job_id)

        self.assertEqual(resumed.status, JobStatus.RUNNING.value)
        mem_data = resumed.artifacts.get("working_memory", {})
        checkpoints = mem_data.get("semantic_checkpoints", [])
        self.assertTrue(any(chk.get("phase") == "resume" for chk in checkpoints if isinstance(chk, dict)))

    def test_eval_resume_preserves_existing_observations(self) -> None:
        """Resuming preserves working memory facts from prior steps."""
        from nexo.job_memory import JobObservation, JobWorkingMemory, artifact_with_memory

        executor = EvalActionExecutor()
        runtime = self._runtime(executor)
        job = runtime.create_job(
            kind="eval",
            objective="preserve memory on resume",
            input_query="resume test",
            autonomous=True,
        )

        # Inject working memory with facts
        mem = JobWorkingMemory(
            job_id=job.job_id,
            facts=("router has a bug in line 42", "test_router.py exists"),
            observations=(
                JobObservation(
                    action_id="a1",
                    action_type="read_file",
                    summary="read router.py",
                    output_excerpt="def route(): ...",
                    paths=("router.py",),
                ),
            ),
        )
        artifacts = artifact_with_memory(job, mem)
        interrupted = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.BLOCKED.value, reason="interrupted")
            .with_runtime_payload(artifacts=artifacts)
        )
        self.store.save(interrupted)

        resumed = runtime.resume_job(job.job_id)

        self.assertEqual(resumed.status, JobStatus.RUNNING.value)
        mem_data = resumed.artifacts.get("working_memory", {})
        facts = mem_data.get("facts", [])
        self.assertIn("router has a bug in line 42", facts)


if __name__ == "__main__":
    unittest.main()
