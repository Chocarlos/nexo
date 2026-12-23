from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore, RuntimeScheduler
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.event_bus import AgentEvent, EventBus
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.git_workflow import managed_worktree_root
from nexo.job_decider import JobDecision
from nexo.job_evaluator import JobObjectiveEvaluator, ObjectiveEvaluation
from nexo.job_memory import JobObservation, JobWorkingMemory, artifact_with_memory
from nexo.job_planner import JobPlan, JobPlannerResult
from nexo.jobs import AgentJob, JobStatus
from nexo.operational_memory import OperationalMemory
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry


class FakeActionExecutor:
    def __init__(self) -> None:
        self.executed: list[AgentAction] = []

    def execute(self, action: AgentAction) -> ActionExecutionResult:
        self.executed.append(action)
        result = {"content": f"result for {action.action_type}", "path": str(action.args.get("path", ""))}
        if action.action_type == "run_tests":
            result["returncode"] = 0
        completed = action.with_status(
            "completed",
            result=result,
        )
        return ActionExecutionResult(completed, f"{action.action_type} done")


class FakeFailingActionExecutor:
    def __init__(self, *, status: str = "failed", blocked_reason: str = "tool_unavailable") -> None:
        self.status = status
        self.blocked_reason = blocked_reason
        self.executed: list[AgentAction] = []

    def execute(self, action: AgentAction) -> ActionExecutionResult:
        self.executed.append(action)
        failed = action.with_status(self.status, result={"error": self.blocked_reason})
        return ActionExecutionResult(failed, "action failed", blocked_reason=self.blocked_reason)


class FakeApprovalActionExecutor:
    """Devuelve requires_approval sin PendingAction: fuerza el camino inline
    de materializacion de pending_action en JobExecutor."""

    def __init__(self) -> None:
        self.executed: list[AgentAction] = []

    def execute(self, action: AgentAction) -> ActionExecutionResult:
        self.executed.append(action)
        pending = action.with_status("awaiting_approval", result={})
        return ActionExecutionResult(pending, "requiere aprobacion", requires_approval=True)


class FakePlanner:
    def __init__(self, actions: tuple[AgentAction, ...]) -> None:
        self.actions = actions
        self.called = 0

    def plan(self, job: AgentJob, *, working_memory=None, max_actions: int = 6) -> JobPlannerResult:
        self.called += 1
        return JobPlannerResult(
            status="PASS",
            plan=JobPlan(actions=self.actions, rationale="fake plan", confidence=0.8),
            raw_response="{}",
        )


class FakeDecider:
    def __init__(self, decisions: tuple[JobDecision, ...]) -> None:
        self.decisions = list(decisions)
        self.memory_summaries: list[str] = []

    def decide_next(self, job: AgentJob, working_memory: JobWorkingMemory) -> JobDecision:
        self.memory_summaries.append(working_memory.summarize())
        if self.decisions:
            return self.decisions.pop(0)
        return JobDecision(status="COMPLETE", completion_summary="done")


class FakeEvaluator:
    def __init__(self, evaluations: tuple[ObjectiveEvaluation, ...] | None = None) -> None:
        self.evaluations = list(
            evaluations or (ObjectiveEvaluation(status="COMPLETE", confidence=0.9, summary="complete"),)
        )
        self.memory_summaries: list[str] = []

    def evaluate(self, job: AgentJob, working_memory: JobWorkingMemory) -> ObjectiveEvaluation:
        self.memory_summaries.append(working_memory.summarize())
        if self.evaluations:
            return self.evaluations.pop(0)
        return ObjectiveEvaluation(status="COMPLETE", confidence=0.9, summary="complete")


class AgentRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"agent-runtime-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, *, event_bus: EventBus | None = None) -> AgentRuntime:
        return AgentRuntime(job_store=self.store, executor=JobExecutor(), event_bus=event_bus)

    def test_builtin_testing_manifest_does_not_false_positive_for_run_tests(self) -> None:
        action = AgentAction(action_type="run_tests", requires_confirmation=True, risk_class="SANDBOX")
        runtime = AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
                objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
            ),
        )
        job = runtime.create_job(
            kind="validation",
            objective="test",
            input_query="test",
            autonomous=True,
            artifacts={
                "actions": [action.to_dict()],
            },
        )

        with self.assertNoLogs("nexo.skills.runtime", level="INFO"):
            completed = runtime.run_next()

        self.assertIsNotNone(completed)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value, completed.blocked_reason)
        self.assertEqual(completed.artifacts["actions"][0]["status"], "completed")
        self.assertEqual(job.job_id, completed.job_id)

    def test_skill_audit_failure_does_not_break_action(self) -> None:
        from unittest.mock import patch

        action = AgentAction(action_type="run_tests", requires_confirmation=True, risk_class="SANDBOX")
        runtime = AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
                objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
            ),
        )
        runtime.create_job(
            kind="validation",
            objective="test",
            input_query="test",
            autonomous=True,
            artifacts={"actions": [action.to_dict()], "skill_tool_constraints": None},
        )
        with patch("nexo.runtime.skill_audit.audit_skill_tool_use", side_effect=RuntimeError("audit broke")):
            with self.assertLogs("nexo.runtime.skill_audit", level="DEBUG") as captured:
                completed = runtime.run_next()
        self.assertIsNotNone(completed)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value)
        self.assertIn("audit broke", captured.output[0])

    def test_skill_audit_handles_missing_and_non_mapping_artifacts(self) -> None:
        from nexo.runtime.skill_audit import audit_skill_tool_use

        job = AgentJob.create(kind="debug", objective="debug", input_query="debug")
        audit_skill_tool_use(job, "read_file")
        malformed = job.with_runtime_payload(artifacts={"skill_tool_constraints": None})
        audit_skill_tool_use(malformed, "read_file")
        from types import SimpleNamespace

        audit_skill_tool_use(SimpleNamespace(job_id="no-artifacts", artifacts=None), "read_file")

    def test_skill_audit_deduplicates_by_job_skill_and_tool(self) -> None:
        from nexo.runtime.skill_audit import audit_skill_tool_use

        job = AgentJob.create(
            kind="debug",
            objective="debug",
            input_query="debug",
            artifacts={"skill_tool_constraints": {"dedup-test": ["write_file"]}},
        )
        with self.assertLogs("nexo.skills.runtime", level="INFO") as captured:
            audit_skill_tool_use(job, "read_file")
            audit_skill_tool_use(job, "read_file")
        self.assertEqual(len(captured.records), 1)
        self.assertEqual(captured.records[0].skill, "dedup-test")
        self.assertEqual(captured.records[0].tool, "read_file")
        self.assertEqual(captured.records[0].job, job.job_id)

    def test_skill_tool_audit_skips_empty_constraints_and_off_mode(self) -> None:
        from nexo.runtime.skill_audit import audit_skill_tool_use

        job = AgentJob.create(
            kind="debug",
            objective="debug",
            input_query="debug",
            artifacts={"skill_tool_constraints": {"unrestricted": []}},
        )
        with self.assertNoLogs("nexo.skills.runtime", level="INFO"):
            audit_skill_tool_use(job, "read_file")
        previous = os.environ.get("NEXO_SKILL_TOOL_ENFORCEMENT")
        os.environ["NEXO_SKILL_TOOL_ENFORCEMENT"] = "off"
        try:
            restricted = job.with_runtime_payload(artifacts={"skill_tool_constraints": {"restricted": ["write_file"]}})
            with self.assertNoLogs("nexo.skills.runtime", level="INFO"):
                audit_skill_tool_use(restricted, "read_file")
        finally:
            if previous is None:
                os.environ.pop("NEXO_SKILL_TOOL_ENFORCEMENT", None)
            else:
                os.environ["NEXO_SKILL_TOOL_ENFORCEMENT"] = previous

    def _filesystem_runtime(self, mode: PermissionMode) -> tuple[AgentRuntime, Path]:
        workspace = self.root / f"workspace-{mode.value}"
        workspace.mkdir()
        (workspace / ".git").mkdir()
        context = ProjectContextManager(workspace, ".chatbot_data")
        scope_store = ConversationScopeStore(self.root / f"scope-{mode.value}")
        scope = scope_store.create(f"runtime-{mode.value}").with_primary_working_directory(workspace)
        scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
        scope_store.save(scope)
        resolver = FilesystemScopeResolver(context, scope)
        registry = AgentToolRegistry(
            project_context=context,
            inventory=MagicMock(),
            patcher=MagicMock(),
            shell_runner=SafeShellRunner(workspace, timeout_seconds=5),
            filesystem_scope_resolver=resolver,
            conversation_scope_store=scope_store,
        )
        action_executor = ActionExecutor(
            project_context=context,
            permission_scope_resolver=resolver,
            tool_registry=registry,
        )
        runtime = AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(
                action_executor=action_executor,
                objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
            ),
        )
        return runtime, workspace

    def test_runtime_reaches_filesystem_tool_and_resumes_after_permission_approval(self) -> None:
        runtime, workspace = self._filesystem_runtime(PermissionMode.ASK)
        action = AgentAction(
            action_type="write_file",
            args={"path": "reachable.txt", "content": "reachable\n"},
        )
        job = runtime.create_job(
            kind="build",
            objective="crea un archivo",
            input_query="crea un archivo",
            artifacts={"actions": [action.to_dict()]},
        )

        awaiting = runtime.run_next()

        self.assertIsNotNone(awaiting)
        self.assertEqual(awaiting.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertFalse((workspace / "reachable.txt").exists())
        pending = awaiting.artifacts.get("pending_action")
        self.assertIsInstance(pending, dict)
        self.assertEqual(pending["action_id"], action.action_id)  # type: ignore[index]

        runtime.approve_job(job.job_id)
        completed = runtime.run_next()

        self.assertIsNotNone(completed)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value, completed.to_dict())
        self.assertEqual((workspace / "reachable.txt").read_text(encoding="utf-8"), "reachable\n")

    def test_runtime_automatic_mode_reaches_filesystem_tool_without_approval(self) -> None:
        runtime, workspace = self._filesystem_runtime(PermissionMode.AUTOMATIC)
        action = AgentAction(
            action_type="write_file",
            args={"path": "automatic-runtime.txt", "content": "automatic\n"},
            requires_confirmation=True,
        )
        runtime.create_job(
            kind="build",
            objective="crea un archivo automaticamente",
            input_query="crea un archivo automaticamente",
            artifacts={"actions": [action.to_dict()]},
        )

        completed = runtime.run_next()

        self.assertIsNotNone(completed)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value, completed.to_dict())
        self.assertEqual(
            (workspace / "automatic-runtime.txt").read_text(encoding="utf-8"),
            "automatic\n",
        )

    def test_license_enforcement_can_limit_persistent_jobs(self) -> None:
        previous_enforcement = os.environ.get("NEXO_LICENSE_ENFORCEMENT")
        previous_license_file = os.environ.get("NEXO_LICENSE_FILE")
        os.environ["NEXO_LICENSE_ENFORCEMENT"] = "1"
        os.environ["NEXO_LICENSE_FILE"] = str(self.root / "license.json")
        try:
            runtime = self._runtime()
            for index in range(3):
                runtime.create_job(kind="debug", objective=f"job {index}", input_query="x")
            with self.assertRaisesRegex(ValueError, "max_persistent_jobs=3"):
                runtime.create_job(kind="debug", objective="blocked", input_query="x")
        finally:
            if previous_enforcement is None:
                os.environ.pop("NEXO_LICENSE_ENFORCEMENT", None)
            else:
                os.environ["NEXO_LICENSE_ENFORCEMENT"] = previous_enforcement
            if previous_license_file is None:
                os.environ.pop("NEXO_LICENSE_FILE", None)
            else:
                os.environ["NEXO_LICENSE_FILE"] = previous_license_file

    def test_license_limit_counts_only_non_terminal_jobs(self) -> None:
        previous_enforcement = os.environ.get("NEXO_LICENSE_ENFORCEMENT")
        previous_license_file = os.environ.get("NEXO_LICENSE_FILE")
        os.environ["NEXO_LICENSE_ENFORCEMENT"] = "1"
        os.environ["NEXO_LICENSE_FILE"] = str(self.root / "license.json")
        try:
            for index, status in enumerate(
                (
                    JobStatus.COMPLETED.value,
                    JobStatus.FAILED.value,
                    JobStatus.CANCELLED.value,
                    JobStatus.BLOCKED.value,
                )
            ):
                base = AgentJob.create(kind="debug", objective=f"terminal {index}", input_query="x")
                self.store.create(AgentJob.from_dict({**base.to_dict(), "status": status}))

            runtime = self._runtime()
            for index in range(3):
                runtime.create_job(kind="debug", objective=f"active {index}", input_query="x")
            with self.assertRaisesRegex(ValueError, "max_persistent_jobs=3"):
                runtime.create_job(kind="debug", objective="blocked by active jobs", input_query="x")
        finally:
            if previous_enforcement is None:
                os.environ.pop("NEXO_LICENSE_ENFORCEMENT", None)
            else:
                os.environ["NEXO_LICENSE_ENFORCEMENT"] = previous_enforcement
            if previous_license_file is None:
                os.environ.pop("NEXO_LICENSE_FILE", None)
            else:
                os.environ["NEXO_LICENSE_FILE"] = previous_license_file

    def test_final_report_action_completes_inspection_job(self) -> None:
        (self.root / ".git").mkdir()
        (self.root / "README.md").write_text("# Demo\n", encoding="utf-8")
        context = ProjectContextManager(self.root, ".chatbot_data")
        executor = JobExecutor(
            action_executor=ActionExecutor(project_context=context),
            step_decider=FakeDecider(
                (
                    JobDecision(
                        status="CONTINUE",
                        next_actions=(AgentAction(action_type="read_file", args={"path": "modulo.py"}),),
                    ),
                )
            ),
            objective_evaluator=JobObjectiveEvaluator(),
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="Inspecciona README.md y cierra con un reporte breve.",
            input_query="README",
            artifacts={
                "actions": [
                    AgentAction(action_type="read_file", args={"path": "README.md"}).to_dict(),
                    AgentAction(action_type="final_report", args={"body": "README inspeccionado."}).to_dict(),
                ]
            },
        )

        runtime.tick()
        runtime.tick()
        runtime.tick()
        completed = runtime.get_job(job.job_id)

        self.assertEqual(completed.status, JobStatus.COMPLETED.value)
        self.assertEqual(completed.final_result, "README inspeccionado.")

    def test_runtime_picks_highest_priority_job(self) -> None:
        runtime = self._runtime()
        low = runtime.create_job(kind="debug", objective="low", input_query="low", priority=1)
        high = runtime.create_job(kind="debug", objective="high", input_query="high", priority=8)

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.job_id, high.job_id)
        self.assertEqual(runtime.get_job(low.job_id).status, JobStatus.QUEUED.value)
        self.assertEqual(runtime.get_job(high.job_id).status, JobStatus.BLOCKED.value)
        self.assertEqual(runtime.get_job(high.job_id).blocked_reason, "job_planner_unavailable")

    def test_runtime_prioritizes_explicit_active_job_during_recovery(self) -> None:
        runtime = self._runtime()
        active = AgentJob.create(kind="debug", objective="resume me", input_query="resume", priority=0)
        active = active.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.create(active)
        runtime.create_job(kind="debug", objective="new high priority", input_query="new", priority=99)
        runtime.active_job_id = active.job_id
        runtime.interrupted_recovery_job_id = active.job_id

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.job_id, active.job_id)

    def test_interrupted_recovery_does_not_repeat_completed_action(self) -> None:
        action_executor = FakeActionExecutor()
        runtime = AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(action_executor=action_executor),
        )
        completed = AgentAction(action_type="read_file", args={"path": "done.txt"}).with_status(
            "completed",
            result={"content": "already done"},
        )
        pending = AgentAction(action_type="read_file", args={"path": "next.txt"})
        job = AgentJob.create(
            kind="debug",
            objective="resume without duplicates",
            input_query="resume",
            artifacts={
                "actions": [completed.to_dict(), pending.to_dict()],
                "interrupted_checkpoint": {"job_id": "placeholder"},
            },
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.create(job)
        runtime.active_job_id = job.job_id

        runtime.run_next()

        self.assertEqual([action.args["path"] for action in action_executor.executed], ["next.txt"])
        restored = runtime.get_job(job.job_id)
        self.assertNotIn("interrupted_checkpoint", restored.artifacts)

    def test_runtime_skips_awaiting_approval(self) -> None:
        runtime = self._runtime()
        awaiting = (
            AgentJob.create(
                kind="patch",
                objective="needs approval",
                input_query="patch",
                requires_approval=True,
            )
            .transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.AWAITING_APPROVAL.value)
        )
        self.store.create(awaiting)
        runnable = runtime.create_job(kind="debug", objective="safe", input_query="safe", priority=0)

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.job_id, runnable.job_id)
        self.assertEqual(runtime.get_job(awaiting.job_id).status, JobStatus.AWAITING_APPROVAL.value)

    def test_runtime_falls_back_when_explicit_active_job_is_not_runnable(self) -> None:
        runtime = self._runtime()
        awaiting = (
            AgentJob.create(
                kind="patch",
                objective="needs approval",
                input_query="patch",
                requires_approval=True,
            )
            .transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.AWAITING_APPROVAL.value)
        )
        self.store.create(awaiting)
        runnable = runtime.create_job(kind="debug", objective="safe", input_query="safe", priority=0)
        runtime.active_job_id = awaiting.job_id

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.job_id, runnable.job_id)
        self.assertEqual(runtime.get_job(awaiting.job_id).status, JobStatus.AWAITING_APPROVAL.value)

    def test_runtime_resume_after_reload(self) -> None:
        running = AgentJob.create(kind="debug", objective="resume", input_query="resume")
        running = running.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.create(running)
        reloaded_runtime = AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())

        resumed = reloaded_runtime.resume_jobs()
        reloaded = reloaded_runtime.get_job(running.job_id)

        self.assertEqual([job.job_id for job in resumed], [running.job_id])
        self.assertEqual(reloaded.status, JobStatus.RUNNING.value)
        self.assertEqual(reloaded.execution_trace[-1]["event_type"], "resume_checkpoint")

    def test_resume_cancels_stale_empty_planning_jobs(self) -> None:
        stale = AgentJob.create(
            kind="general",
            objective="old empty planning",
            input_query="old",
            artifacts={},
        )
        stale = stale.transition_to(JobStatus.PLANNING.value)
        stale = stale.__class__(**{**stale.to_dict(), "created_at": "2000-01-01T00:00:00Z"})
        self.store.save(stale)
        reloaded_runtime = AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())

        resumed = reloaded_runtime.resume_jobs()
        cancelled = reloaded_runtime.get_job(stale.job_id)

        self.assertEqual(resumed, ())
        self.assertEqual(cancelled.status, JobStatus.CANCELLED.value)
        self.assertIn("planning huerfano", cancelled.execution_trace[-1]["reason"])

    def test_reconcile_releases_workspace_locks_for_cancelled_stale_job(self) -> None:
        runtime = AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())
        stale = runtime.create_job(
            kind="patch",
            objective="old locked planning",
            input_query="old",
            affected_paths=("app.py",),
            artifacts={},
        )
        stale = stale.transition_to(JobStatus.PLANNING.value)
        stale = stale.__class__(**{**stale.to_dict(), "created_at": "2000-01-01T00:00:00Z"})
        self.store.save(stale)

        self.assertTrue(any(lock.owner_job_id == stale.job_id for lock in runtime.workspace_locks.list_locks()))

        cancelled = runtime.reconcile_stale_jobs()

        self.assertEqual([job.job_id for job in cancelled], [stale.job_id])
        self.assertEqual(runtime.get_job(stale.job_id).status, JobStatus.CANCELLED.value)
        self.assertFalse(any(lock.owner_job_id == stale.job_id for lock in runtime.workspace_locks.list_locks()))

    def test_reconcile_keeps_recent_empty_planning_and_nonactionable_blocked_jobs(self) -> None:
        recent_planning = AgentJob.create(
            kind="general",
            objective="recent empty planning",
            input_query="recent",
            artifacts={},
        ).transition_to(JobStatus.PLANNING.value)
        recent_blocked = AgentJob.create(
            kind="general",
            objective="recent blocked",
            input_query="recent",
            artifacts={"agentic_layer": "turn_prepass"},
        )
        recent_blocked = recent_blocked.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.BLOCKED.value,
            reason="ciclo bloqueado",
        )
        self.store.save(recent_planning)
        self.store.save(recent_blocked)
        runtime = AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())

        cancelled = (
            *runtime.reconcile_stale_planning_jobs(max_age_seconds=24 * 60 * 60),
            *runtime.reconcile_stale_blocked_jobs(max_age_seconds=24 * 60 * 60),
        )

        self.assertEqual(cancelled, ())
        self.assertEqual(runtime.get_job(recent_planning.job_id).status, JobStatus.PLANNING.value)
        self.assertEqual(runtime.get_job(recent_blocked.job_id).status, JobStatus.BLOCKED.value)

    def test_resume_cancels_stale_nonactionable_blocked_jobs(self) -> None:
        stale = AgentJob.create(
            kind="general",
            objective="old blocked",
            input_query="old",
            artifacts={"agentic_layer": "turn_prepass"},
        )
        stale = stale.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.BLOCKED.value,
            reason="ciclo bloqueado",
        )
        stale = stale.__class__(
            **{
                **stale.to_dict(),
                "created_at": "2000-01-01T00:00:00Z",
                "updated_at": "2000-01-01T00:00:00Z",
            }
        )
        self.store.save(stale)
        reloaded_runtime = AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())

        resumed = reloaded_runtime.resume_jobs()
        cancelled = reloaded_runtime.get_job(stale.job_id)

        self.assertEqual(resumed, ())
        self.assertEqual(cancelled.status, JobStatus.CANCELLED.value)
        self.assertIn("bloqueo huerfano", cancelled.execution_trace[-1]["reason"])

    def test_resume_keeps_stale_blocked_jobs_with_pending_work(self) -> None:
        with_patch = AgentJob.create(kind="patch", objective="patch", input_query="patch")
        with_patch = with_patch.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.BLOCKED.value,
            reason="ciclo bloqueado",
        )
        with_patch = with_patch.with_runtime_payload(pending_patch={"changes": []})
        with_patch = with_patch.__class__(
            **{
                **with_patch.to_dict(),
                "created_at": "2000-01-01T00:00:00Z",
                "updated_at": "2000-01-01T00:00:00Z",
            }
        )
        with_action = AgentJob.create(
            kind="debug",
            objective="action",
            input_query="action",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )
        with_action = with_action.transition_to(JobStatus.PLANNING.value).transition_to(
            JobStatus.BLOCKED.value,
            reason="ciclo bloqueado",
        )
        with_action = with_action.__class__(
            **{
                **with_action.to_dict(),
                "created_at": "2000-01-01T00:00:00Z",
                "updated_at": "2000-01-01T00:00:00Z",
            }
        )
        self.store.save(with_patch)
        self.store.save(with_action)
        reloaded_runtime = AgentRuntime(job_store=JobStore(self.root / "jobs"), executor=JobExecutor())

        resumed = reloaded_runtime.resume_jobs()

        self.assertEqual(resumed, ())
        self.assertEqual(reloaded_runtime.get_job(with_patch.job_id).status, JobStatus.BLOCKED.value)
        self.assertEqual(reloaded_runtime.get_job(with_action.job_id).status, JobStatus.BLOCKED.value)

    def test_approval_event_resumes_awaiting_job(self) -> None:
        bus = EventBus()
        runtime = self._runtime(event_bus=bus)
        job = runtime.create_job(kind="patch", objective="approve me", input_query="patch", requires_approval=True)
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.store.save(job)

        bus.emit(AgentEvent(event_type="approval_received", source="test", job_id=job.job_id))

        approved = runtime.get_job(job.job_id)
        self.assertEqual(approved.status, JobStatus.RUNNING.value)
        self.assertIsNotNone(approved.approved_at)

    def test_redundant_approval_event_does_not_approve_twice(self) -> None:
        bus = EventBus()
        runtime = self._runtime(event_bus=bus)
        job = runtime.create_job(kind="patch", objective="approve me", input_query="patch", requires_approval=True)
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.store.save(job)

        approved = runtime.approve_job(job.job_id)
        before_events = len(approved.execution_trace)
        bus.emit(AgentEvent(event_type="approval_received", source="command", job_id=job.job_id))
        after = runtime.get_job(job.job_id)

        self.assertEqual(after.status, JobStatus.RUNNING.value)
        self.assertEqual(len(after.execution_trace), before_events)

    def test_approve_rejects_blocked_job_without_pending_approval(self) -> None:
        runtime = self._runtime()
        job = runtime.create_job(kind="debug", objective="blocked", input_query="blocked")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.BLOCKED.value, reason="sin ruta")
        self.store.save(job)

        with self.assertRaisesRegex(ValueError, "No hay aprobacion pendiente"):
            runtime.approve_job(job.job_id)

        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.BLOCKED.value)

    def test_patch_failure_event_moves_validating_job_to_repairing(self) -> None:
        bus = EventBus()
        runtime = self._runtime(event_bus=bus)
        job = AgentJob.create(kind="patch", objective="repair me", input_query="patch")
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
        )
        self.store.create(job)

        bus.emit(
            AgentEvent(
                event_type="patch_failed",
                source="post_patch",
                job_id=job.job_id,
                payload={"applied_paths": ["app.py"]},
            )
        )

        repaired = runtime.get_job(job.job_id)
        self.assertEqual(repaired.status, JobStatus.REPAIRING.value)
        self.assertEqual(repaired.execution_trace[-1]["event_type"], "transition")

    def test_drift_event_blocks_active_job_touching_changed_path(self) -> None:
        bus = EventBus()
        runtime = self._runtime(event_bus=bus)
        job = AgentJob.create(
            kind="debug",
            objective="watch app",
            input_query="fix app",
            affected_paths=("app.py",),
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.create(job)

        bus.emit(
            AgentEvent(
                event_type="drift_detected",
                source="context_drift",
                payload={"paths": ["app.py"]},
                severity="warning",
            )
        )

        blocked = runtime.get_job(job.job_id)
        self.assertEqual(blocked.status, JobStatus.BLOCKED.value)
        self.assertEqual(blocked.blocked_reason, "drift detectado en archivos afectados")

    def test_runtime_scheduler_uses_operational_memory_priority(self) -> None:
        memory = OperationalMemory(self.root / "operational_memory.json")
        memory.record_failure(module_path="chatbot/risky.py", error_signature="AssertionError: boom", rollback=True)
        memory.record_failure(module_path="chatbot/risky.py", error_signature="AssertionError: boom", rollback=True)
        scheduler = RuntimeScheduler(memory)
        normal = AgentJob.create(
            kind="debug", objective="normal", input_query="normal", affected_paths=("chatbot/normal.py",)
        )
        risky = AgentJob.create(
            kind="debug", objective="risky", input_query="risky", affected_paths=("chatbot/risky.py",)
        )

        selected = scheduler.select_next((normal, risky))

        self.assertIsNotNone(selected)
        self.assertEqual(selected.job_id, risky.job_id)

    def test_runtime_planning_calls_job_planner(self) -> None:
        planner = FakePlanner((AgentAction(action_type="read_file", args={"path": "app.py"}),))
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            planner=planner,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(kind="debug", objective="inspect", input_query="inspect")

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(planner.called, 1)
        self.assertIn("actions", executed.artifacts)
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.COMPLETED.value)

    def test_terminal_worktree_job_prepares_cleanup_request(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor(), project_root=main_root)
        job = AgentJob.create(
            kind="debug",
            objective="isolate",
            input_query="isolate",
            artifacts={"worktree": {"name": "feature/x"}},
        )
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
            .transition_to(JobStatus.COMPLETED.value)
        )

        finalized = runtime._finalize_terminal_job(job)

        cleanup = finalized.artifacts["worktree_cleanup"]
        self.assertEqual(cleanup["status"], "pending_confirmation")
        self.assertEqual(cleanup["action"], "remove")
        self.assertEqual(cleanup["name"], "feature-x")
        self.assertEqual(cleanup["job_id"], job.job_id)
        self.assertEqual(cleanup["terminal_status"], JobStatus.COMPLETED.value)
        self.assertEqual(cleanup["risk_class"], "SHELL_GIT_WRITE")
        self.assertTrue(cleanup["requires_confirmation"])
        self.assertEqual(cleanup["confirmation_policy"], "confirm_strict")
        self.assertEqual(cleanup["confirmation_token"], "git worktree")
        self.assertEqual(cleanup["argv"][:3], ["git", "worktree", "remove"])
        self.assertNotIn("--force", cleanup["argv"])
        self.assertNotIn("pending_action", finalized.artifacts)
        self.assertTrue(any(event["event_type"] == "worktree_cleanup_prepared" for event in finalized.execution_trace))

    def test_worktree_cleanup_request_is_idempotent(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor(), project_root=main_root)
        existing = {"status": "pending_confirmation", "name": "feature-x", "sentinel": True}
        job = AgentJob.create(
            kind="debug",
            objective="isolate",
            input_query="isolate",
            artifacts={"worktree": {"name": "feature-x"}, "worktree_cleanup": existing},
        )
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
            .transition_to(JobStatus.COMPLETED.value)
        )

        finalized = runtime._finalize_terminal_job(job)

        self.assertEqual(finalized.artifacts["worktree_cleanup"], existing)
        self.assertFalse(any(event["event_type"] == "worktree_cleanup_prepared" for event in finalized.execution_trace))

    def test_worktree_cleanup_request_blocks_invalid_plan(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor(), project_root=main_root)
        job = AgentJob.create(
            kind="debug",
            objective="isolate",
            input_query="isolate",
            artifacts={"worktree": {"name": "../bad"}},
        )
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
            .transition_to(JobStatus.FAILED.value)
        )

        finalized = runtime._finalize_terminal_job(job)

        cleanup = finalized.artifacts["worktree_cleanup"]
        self.assertEqual(cleanup["status"], "blocked")
        self.assertEqual(cleanup["reason"], "invalid_worktree_cleanup_plan")
        self.assertFalse(cleanup["cleanup_available"])
        self.assertNotIn("argv", cleanup)
        self.assertTrue(any(event["event_type"] == "worktree_cleanup_blocked" for event in finalized.execution_trace))

    def test_blocked_worktree_job_does_not_offer_cleanup(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor(), project_root=main_root)
        job = AgentJob.create(
            kind="debug",
            objective="isolate",
            input_query="isolate",
            artifacts={"worktree": {"name": "feature-x"}},
        )
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.BLOCKED.value)
        )

        finalized = runtime._finalize_terminal_job(job)

        self.assertNotIn("worktree_cleanup", finalized.artifacts)

    def test_runtime_actions_use_managed_worktree_root_when_job_declares_isolation(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        (main_root / ".git").mkdir()
        (main_root / "app.py").write_text("main root\n", encoding="utf-8")
        isolated_root = managed_worktree_root(main_root) / "feature-x"
        isolated_root.mkdir(parents=True)
        # Como git: el worktree linkeado apunta a <base>/.git/worktrees/<name>.
        (isolated_root / ".git").write_text(
            f"gitdir: {main_root / '.git' / 'worktrees' / 'feature-x'}\n", encoding="utf-8"
        )
        (isolated_root / "app.py").write_text("isolated root\n", encoding="utf-8")
        context = ProjectContextManager(main_root, ".chatbot_data")
        executor = JobExecutor(
            action_executor=ActionExecutor(project_context=context),
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="read isolated",
            input_query="read isolated",
            artifacts={
                "worktree": {"name": "feature-x", "isolated_root": str(isolated_root)},
                "actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()],
            },
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        reloaded = runtime.get_job(job.job_id)
        self.assertEqual(reloaded.status, JobStatus.COMPLETED.value)
        result = reloaded.artifacts["actions"][0]["result"]
        self.assertEqual(result["content"], "isolated root\n")
        self.assertIn("main.worktrees", result["path"])
        self.assertIn("feature-x", result["path"])
        self.assertNotIn("main root", result["content"])

    def test_runtime_blocks_job_when_worktree_root_is_unmanaged(self) -> None:
        main_root = self.root / "main"
        outside_root = self.root / "outside"
        main_root.mkdir()
        outside_root.mkdir()
        (main_root / ".git").mkdir()
        context = ProjectContextManager(main_root, ".chatbot_data")
        executor = JobExecutor(
            action_executor=ActionExecutor(project_context=context),
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="reject unmanaged",
            input_query="reject unmanaged",
            artifacts={
                "worktree": {"name": "feature-x", "isolated_root": str(outside_root)},
                "actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()],
            },
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        reloaded = runtime.get_job(job.job_id)
        self.assertEqual(reloaded.status, JobStatus.BLOCKED.value)
        self.assertEqual(reloaded.blocked_reason, "worktree_isolated_root_unmanaged")
        self.assertEqual(reloaded.artifacts["actions"][0]["status"], "pending")

    def test_runtime_blocks_impostor_worktree_dir_without_repo_provenance(self) -> None:
        # Provenance (defensa en profundidad): un directorio colocado a mano bajo
        # <repo>.worktrees/ con un .git que apunta a OTRO repo NO debe confiarse,
        # aunque este fisicamente dentro del arbol gestionado.
        main_root = self.root / "main"
        main_root.mkdir()
        (main_root / ".git").mkdir()
        impostor = managed_worktree_root(main_root) / "feature-x"
        impostor.mkdir(parents=True)
        (impostor / ".git").write_text("gitdir: /some/OTHER/repo/.git/worktrees/x\n", encoding="utf-8")
        context = ProjectContextManager(main_root, ".chatbot_data")
        executor = JobExecutor(
            action_executor=ActionExecutor(project_context=context),
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="reject impostor",
            input_query="reject impostor",
            artifacts={
                "worktree": {"name": "feature-x", "isolated_root": str(impostor)},
                "actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()],
            },
        )

        runtime.run_next()

        reloaded = runtime.get_job(job.job_id)
        self.assertEqual(reloaded.status, JobStatus.BLOCKED.value)
        self.assertEqual(reloaded.blocked_reason, "worktree_isolated_root_not_repo_worktree")
        self.assertEqual(reloaded.artifacts["actions"][0]["status"], "pending")

    def test_isolated_root_belongs_to_repo_provenance_matrix(self) -> None:
        main_root = self.root / "main"
        (main_root / ".git").mkdir(parents=True)
        managed = managed_worktree_root(main_root)
        wt = managed / "feature-x"
        wt.mkdir(parents=True)
        belongs = JobExecutor._isolated_root_belongs_to_repo

        # Sin .git: no es worktree del repo.
        self.assertFalse(belongs(main_root, wt))
        # gitdir absoluto bajo <base>/.git/worktrees: aceptado.
        (wt / ".git").write_text(f"gitdir: {main_root / '.git' / 'worktrees' / 'feature-x'}\n", encoding="utf-8")
        self.assertTrue(belongs(main_root, wt))
        # gitdir a otro repo: rechazado.
        (wt / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n", encoding="utf-8")
        self.assertFalse(belongs(main_root, wt))
        # .git como directorio (checkout principal, no worktree linkeado): rechazado.
        shutil.rmtree(wt)
        wt.mkdir()
        (wt / ".git").mkdir()
        self.assertFalse(belongs(main_root, wt))
        # .git sin prefijo gitdir:: rechazado.
        shutil.rmtree(wt)
        wt.mkdir()
        (wt / ".git").write_text("basura\n", encoding="utf-8")
        self.assertFalse(belongs(main_root, wt))

    def test_effective_executor_worktree_error_paths_fail_closed(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        (main_root / ".git").mkdir()
        context = ProjectContextManager(main_root, ".chatbot_data")
        executor = JobExecutor(action_executor=ActionExecutor(project_context=context))

        def job_with(worktree: object) -> AgentJob:
            return AgentJob(
                job_id="job_wt",
                kind="task",
                objective="x",
                input_query="x",
                status=JobStatus.RUNNING.value,
                artifacts={"worktree": worktree},
            )

        # Sin executor configurado: error explicito.
        resolved, error = JobExecutor()._effective_action_executor(job_with({"name": "feature-x"}))
        self.assertIsNone(resolved)
        self.assertEqual(error, "no hay executor de acciones configurado")

        # Artifact no-dict o dict sin root/name: executor base sin error.
        base, error = executor._effective_action_executor(job_with("feature-x"))
        self.assertIs(base, executor.action_executor)
        self.assertEqual(error, "")
        base, error = executor._effective_action_executor(job_with({"otro": "campo"}))
        self.assertIs(base, executor.action_executor)
        self.assertEqual(error, "")

        # Executor sin project_context.profile.root_path: no se puede aislar.
        class _SinContexto:
            pass

        _, error = JobExecutor(action_executor=_SinContexto())._effective_action_executor(  # type: ignore[arg-type]
            job_with({"name": "feature-x"})
        )
        self.assertEqual(error, "worktree_executor_unavailable")

        # Nombre valido pero el worktree no existe en disco: bloqueo.
        _, error = executor._effective_action_executor(job_with({"name": "feature-x"}))
        self.assertEqual(error, "worktree_isolated_root_missing")

        # El worktree existe (con provenance valida) pero el executor no sabe
        # clonarse: bloqueo.
        isolated = managed_worktree_root(main_root) / "feature-x"
        isolated.mkdir(parents=True)
        (isolated / ".git").write_text(f"gitdir: {main_root / '.git' / 'worktrees' / 'feature-x'}\n", encoding="utf-8")

        class _SinClone:
            def __init__(self, ctx: ProjectContextManager) -> None:
                self.project_context = ctx

        _, error = JobExecutor(action_executor=_SinClone(context))._effective_action_executor(  # type: ignore[arg-type]
            job_with({"name": "feature-x"})
        )
        self.assertEqual(error, "worktree_executor_clone_unavailable")

    def test_resolve_job_worktree_root_scopes_and_mismatches(self) -> None:
        main_root = self.root / "main"
        main_root.mkdir()
        managed = managed_worktree_root(main_root)
        resolve = JobExecutor._resolve_job_worktree_root

        # Nombre que slugifica a vacio: rechazado como no gestionado.
        _, error = resolve(main_root, "", "...")
        self.assertEqual(error, "worktree_isolated_root_unmanaged")

        # Root redactado que coincide estructuralmente con el nombre: aceptado.
        path, error = resolve(main_root, "[REDACTED]/main.worktrees/feature-x", "feature-x")
        self.assertEqual(error, "")
        self.assertEqual(path.name, "feature-x")

        # Root redactado que NO coincide: rechazado.
        _, error = resolve(main_root, "[REDACTED]/otra-carpeta/feature-x", "feature-x")
        self.assertEqual(error, "worktree_isolated_root_unmanaged")

        # Root persistido coherente con el nombre: aceptado.
        path, error = resolve(main_root, str(managed / "feature-x"), "feature-x")
        self.assertEqual(error, "")
        self.assertEqual(path.name, "feature-x")

        # Root persistido que apunta a OTRO worktree gestionado: mismatch.
        _, error = resolve(main_root, str(managed / "otro"), "feature-x")
        self.assertEqual(error, "worktree_isolated_root_mismatch")

        # Root persistido fuera del directorio gestionado: rechazado.
        _, error = resolve(main_root, str(self.root / "outside"), "feature-x")
        self.assertEqual(error, "worktree_isolated_root_unmanaged")

        # Solo root (sin nombre) dentro del directorio gestionado: se resuelve.
        path, error = resolve(main_root, str(managed / "feature-y"), "")
        self.assertEqual(error, "")
        self.assertEqual(path.name, "feature-y")

        # Solo root (sin nombre) FUERA del directorio gestionado: rechazado.
        _, error = resolve(main_root, str(self.root / "outside"), "")
        self.assertEqual(error, "worktree_isolated_root_unmanaged")

        # El matcher de roots redactados exige <repo>.worktrees/<name> al final.
        self.assertFalse(JobExecutor._redacted_worktree_root_matches_name(main_root, "feature-x", "feature-x"))

    def test_runtime_blocks_before_planner_when_llm_token_budget_is_spent(self) -> None:
        planner = FakePlanner((AgentAction(action_type="read_file", args={"path": "app.py"}),))
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            planner=planner,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
            default_llm_token_budget=10,
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"llm_usage": {"estimated_tokens": 10}},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(planner.called, 0)
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.BLOCKED.value)
        self.assertIn("llm_token_budget_exceeded", runtime.get_job(job.job_id).blocked_reason)

    def test_runtime_blocks_after_planner_when_budget_exhausted(self) -> None:
        # NEXO-AUDIT-016: si el planner consume mas alla del presupuesto, se bloquea
        # DESPUES del planner sin encolar las acciones planificadas.
        class _TokenHungryPlanner:
            def __init__(self) -> None:
                self.called = 0

            def plan(self, job, *, working_memory=None, max_actions: int = 6):
                self.called += 1
                return JobPlannerResult(
                    status="PASS",
                    plan=JobPlan(
                        actions=(AgentAction(action_type="read_file", args={"path": "app.py"}),),
                        rationale="x",
                        confidence=0.8,
                    ),
                    raw_response="{}",
                    estimated_tokens=50,
                )

        planner = _TokenHungryPlanner()
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            planner=planner,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
            default_llm_token_budget=10,
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(kind="debug", objective="inspect", input_query="inspect")

        runtime.run_next()
        final = runtime.get_job(job.job_id)

        self.assertEqual(planner.called, 1)
        self.assertEqual(final.status, JobStatus.BLOCKED.value)
        self.assertIn("llm_token_budget_exceeded after planner", final.blocked_reason)
        self.assertFalse(final.artifacts.get("actions"))

    def test_runtime_blocks_after_decider_when_budget_exhausted(self) -> None:
        # NEXO-AUDIT-016: si el decider consume mas alla del presupuesto, se bloquea
        # DESPUES del decider sin encolar las nuevas acciones (CONTINUE).
        next_action = AgentAction(action_type="search_repo", args={"query": "more"})
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=FakeDecider(  # type: ignore[arg-type]
                (JobDecision(status="CONTINUE", next_actions=(next_action,), estimated_tokens=50),)
            ),
            default_llm_token_budget=10,
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            autonomous=True,
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        runtime.tick()
        final = runtime.get_job(job.job_id)

        self.assertEqual(final.status, JobStatus.BLOCKED.value)
        self.assertIn("llm_token_budget_exceeded after decider", final.blocked_reason)

    def test_llm_budget_checks_noop_when_budget_is_disabled(self) -> None:
        executor = JobExecutor(default_llm_token_budget=0)
        job = AgentJob(
            job_id="budget-disabled",
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"llm_usage": {"estimated_tokens": 999}},
        )

        self.assertIsNone(executor._block_if_llm_budget_exceeded(job, "planner"))
        self.assertIsNone(executor._block_if_llm_budget_exhausted(job, "decider"))

    def test_runtime_does_not_replan_when_actions_exist(self) -> None:
        planner = FakePlanner((AgentAction(action_type="search_repo", args={"query": "never"}),))
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            planner=planner,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(planner.called, 0)
        self.assertEqual(executed.artifacts["actions"][0]["action_type"], "read_file")

    def test_reactive_loop_executes_action_then_decides_next(self) -> None:
        decider = FakeDecider(
            (
                JobDecision(
                    status="CONTINUE", next_actions=(AgentAction(action_type="search_repo", args={"query": "tests"}),)
                ),
            )
        )
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=decider,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.RUNNING.value)
        self.assertEqual(executed.artifacts["actions"][1]["action_type"], "search_repo")
        self.assertIn("result for read_file", decider.memory_summaries[0])

    def test_reactive_loop_completes_when_decider_returns_complete(self) -> None:
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=FakeDecider((JobDecision(status="COMPLETE", completion_summary="goal done"),)),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.COMPLETED.value)
        self.assertEqual(executed.final_result, "complete")

    def test_reactive_loop_blocks_on_invalid_decision(self) -> None:
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=FakeDecider((JobDecision(status="BLOCKED", blocked_reason="bad decision"),)),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"actions": [AgentAction(action_type="read_file").to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.BLOCKED.value)
        self.assertEqual(executed.blocked_reason, "bad decision")

    def test_reactive_loop_stops_at_max_steps(self) -> None:
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=FakeDecider(
                (
                    JobDecision(
                        status="CONTINUE",
                        next_actions=(AgentAction(action_type="search_repo", args={"query": "more"}),),
                    ),
                )
            ),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(
                (ObjectiveEvaluation(status="INCOMPLETE", confidence=0.2, summary="more needed"),)
            ),  # type: ignore[arg-type]
            max_decision_steps=1,
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"actions": [AgentAction(action_type="read_file").to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.BLOCKED.value)
        self.assertEqual(executed.blocked_reason, "max_decision_steps_reached")

    def test_sensitive_next_action_pauses_for_approval(self) -> None:
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="patch",
            objective="apply",
            input_query="apply",
            autonomous=True,
            artifacts={
                "actions": [
                    AgentAction(
                        action_type="apply_patch", args={}, requires_confirmation=True, risk_class="FILE_WRITE"
                    ).to_dict()
                ]
            },
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertIn("pending_action", executed.artifacts)

    def test_need_approval_decision_materializes_pending_action(self) -> None:
        action = AgentAction(action_type="apply_patch", args={}, requires_confirmation=True, risk_class="FILE_WRITE")
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=FakeDecider((JobDecision(status="NEED_APPROVAL", next_actions=(action,)),)),
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        job = (
            AgentJob.create(kind="patch", objective="apply", input_query="apply")
            .transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
        )

        paused = executor.execute(job)

        self.assertEqual(paused.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertTrue(paused.requires_approval)
        self.assertEqual(paused.artifacts["pending_action"]["action_id"], action.action_id)
        self.assertEqual(paused.artifacts["pending_action"]["action_type"], "apply_patch")

    def test_wellformed_stale_pending_action_pauses_at_gate_before_executing(self) -> None:
        # Defensa primaria contra pending stale: el ApprovalGate de entrada de
        # execute() pausa fail-closed ante cualquier pending_action bien formado
        # (requires_confirmation=True) SIN ejecutar acciones nuevas.
        fake = FakeApprovalActionExecutor()
        action = AgentAction(action_type="run_safe_command", args={"command": "git status"})
        executor = JobExecutor(
            action_executor=fake,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        job = (
            AgentJob.create(kind="debug", objective="run", input_query="run")
            .with_runtime_payload(
                artifacts={
                    "actions": [action.to_dict()],
                    "pending_action": {
                        "action_id": "stale-old-id",
                        "action_type": "apply_patch",
                        "requires_confirmation": True,
                    },
                }
            )
            .transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
        )

        paused = executor.execute(job)

        self.assertEqual(paused.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(fake.executed, [])

    def test_stale_pending_action_is_replaced_on_new_pause(self) -> None:
        # R3 (defensa en profundidad): un pending stale MALFORMADO
        # (requires_confirmation falsy) pasa el ApprovalGate de entrada; cuando
        # la accion nueva pausa por el camino inline, el pending debe
        # reconstruirse con el action_id ACTUAL. Sin el fix, approve()
        # concederia el action_id viejo con el mensaje de la accion nueva.
        action = AgentAction(action_type="run_safe_command", args={"command": "git status"})
        executor = JobExecutor(
            action_executor=FakeApprovalActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        job = (
            AgentJob.create(kind="debug", objective="run", input_query="run")
            .with_runtime_payload(
                artifacts={
                    "actions": [action.to_dict()],
                    "pending_action": {"action_id": "stale-old-id", "action_type": "apply_patch"},
                }
            )
            .transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
        )

        paused = executor.execute(job)

        self.assertEqual(paused.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(paused.artifacts["pending_action"]["action_id"], action.action_id)
        # El contrato normaliza run_safe_command(git status) a run_read_only_command;
        # lo relevante es que el pending ya NO es el apply_patch stale.
        self.assertEqual(paused.artifacts["pending_action"]["action_type"], "run_read_only_command")

    def test_need_approval_without_new_actions_blocks(self) -> None:
        # R5: NEED_APPROVAL sin next_actions no debe pausar sobre una accion
        # arbitraria de la cola previa (actions[-1]); debe bloquear.
        done_action = AgentAction(action_type="read_file").with_status("completed", result={"content": "x"})
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=FakeDecider((JobDecision(status="NEED_APPROVAL", next_actions=()),)),
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="run",
            input_query="run",
            artifacts={"actions": [done_action.to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.BLOCKED.value)
        self.assertNotIn("pending_action", executed.artifacts)

    def test_pre_execute_apply_patch_pause_carries_strict_token_metadata(self) -> None:
        (self.root / ".git").mkdir()
        context = ProjectContextManager(self.root, ".chatbot_data")
        action_executor = ActionExecutor(project_context=context, patcher=RepoPatcher(context))
        executor = JobExecutor(
            action_executor=action_executor,
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="patch",
            objective="apply",
            input_query="apply",
            artifacts={
                "actions": [
                    AgentAction(
                        action_type="apply_patch",
                        args={"changes": [{"path": ".env", "content": "API_KEY=x\n", "operation": "create"}]},
                        requires_confirmation=True,
                        risk_class="FILE_WRITE",
                    ).to_dict()
                ]
            },
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        pending_action = executed.artifacts["pending_action"]
        self.assertEqual(pending_action["confirmation_policy"], "confirm_strict")
        self.assertEqual(pending_action["confirmation_token"], ".env")
        self.assertFalse((self.root / ".env").exists())

    def test_autonomous_job_auto_approves_read_file(self) -> None:
        action = AgentAction(action_type="read_file", requires_confirmation=True)
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="read",
            input_query="read",
            autonomous=True,
            artifacts={"actions": [action.to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.COMPLETED.value)
        self.assertIn("auto_approved_action", [event["event_type"] for event in executed.execution_trace])

    def test_autonomous_job_auto_approves_run_tests_sandbox(self) -> None:
        action = AgentAction(action_type="run_tests", requires_confirmation=True, risk_class="SANDBOX")
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="validation",
            objective="test",
            input_query="test",
            autonomous=True,
            artifacts={"actions": [action.to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.COMPLETED.value)
        self.assertIn("auto_approved_action", [event["event_type"] for event in executed.execution_trace])

    def test_autonomous_job_does_not_auto_approve_apply_patch(self) -> None:
        action = AgentAction(action_type="apply_patch", requires_confirmation=True, risk_class="FILE_WRITE")
        executor = JobExecutor(action_executor=FakeActionExecutor())  # type: ignore[arg-type]
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="patch",
            objective="apply",
            input_query="apply",
            autonomous=True,
            artifacts={"actions": [action.to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.AWAITING_APPROVAL.value)

    def test_autonomous_job_does_not_auto_approve_confirm_strict(self) -> None:
        action = AgentAction(action_type="run_safe_command", requires_confirmation=True, risk_class="SHELL_UNSAFE")
        executor = JobExecutor(action_executor=FakeActionExecutor())  # type: ignore[arg-type]
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="shell",
            objective="run",
            input_query="run",
            autonomous=True,
            artifacts={"actions": [action.to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.AWAITING_APPROVAL.value)

    def test_non_autonomous_job_requires_approval_for_non_readonly_action(self) -> None:
        action = AgentAction(action_type="run_tests", requires_confirmation=True, risk_class="SANDBOX")
        executor = JobExecutor(action_executor=FakeActionExecutor())  # type: ignore[arg-type]
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="validation",
            objective="test",
            input_query="test",
            artifacts={"actions": [action.to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.AWAITING_APPROVAL.value)

    def test_runtime_appends_recommended_actions_before_completion(self) -> None:
        evaluator = FakeEvaluator(
            (
                ObjectiveEvaluation(
                    status="INCOMPLETE",
                    confidence=0.5,
                    summary="faltan tests",
                    recommended_actions=(AgentAction(action_type="run_tests"),),
                ),
            )
        )
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=evaluator,  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="inspect",
            input_query="inspect",
            artifacts={"actions": [AgentAction(action_type="read_file").to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.status, JobStatus.RUNNING.value)
        self.assertEqual(executed.artifacts["actions"][1]["action_type"], "run_tests")

    def test_runtime_records_semantic_checkpoint_after_action(self) -> None:
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(
                (ObjectiveEvaluation(status="INCOMPLETE", confidence=0.4, summary="more"),)
            ),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="read app",
            input_query="read app",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        memory = executed.artifacts["working_memory"]
        self.assertTrue(memory["semantic_checkpoints"])
        self.assertEqual(memory["semantic_checkpoints"][0]["phase"], "read_file")

    def test_runtime_records_last_completed_action_index(self) -> None:
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(
                (ObjectiveEvaluation(status="INCOMPLETE", confidence=0.4, summary="more"),)
            ),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="read app",
            input_query="read app",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        executed = runtime.run_next()

        self.assertIsNotNone(executed)
        self.assertEqual(executed.last_completed_action_index, 0)
        self.assertEqual(executed.artifacts["actions"][0]["action_id"], executed.artifacts["last_completed_action_id"])

    def test_tick_blocks_job_when_action_fails_with_reason(self) -> None:
        executor = JobExecutor(action_executor=FakeFailingActionExecutor())  # type: ignore[arg-type]
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="debug",
            objective="fail with reason",
            input_query="fail",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        runtime.tick()
        blocked = runtime.get_job(job.job_id)

        self.assertEqual(blocked.status, JobStatus.BLOCKED.value)
        self.assertEqual(blocked.blocked_reason, "tool_unavailable")
        self.assertEqual(blocked.retry_count, 1)

    def test_autonomous_patch_failure_returns_to_decider(self) -> None:
        next_action = AgentAction(action_type="search_repo", args={"query": "repair patch failure"})
        executor = JobExecutor(
            action_executor=FakeFailingActionExecutor(blocked_reason="patch_contract_invalid"),  # type: ignore[arg-type]
            step_decider=FakeDecider((JobDecision(status="CONTINUE", next_actions=(next_action,)),)),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = runtime.create_job(
            kind="patch",
            objective="repair failed patch",
            input_query="patch",
            autonomous=True,
            artifacts={
                "actions": [
                    AgentAction(action_type="apply_patch", args={"changes": []}).to_dict(),
                    AgentAction(action_type="run_tests", args={"command": "python tests.py"}).to_dict(),
                ]
            },
        )

        runtime.tick()
        recovered = runtime.get_job(job.job_id)

        self.assertEqual(recovered.status, JobStatus.RUNNING.value)
        self.assertEqual(recovered.retry_count, 1)
        self.assertEqual(len(recovered.artifacts["actions"]), 1)
        self.assertEqual(recovered.artifacts["actions"][0]["action_type"], "search_repo")
        self.assertIn("action_failure_recoverable", [event["event_type"] for event in recovered.execution_trace])

    def test_tick_fails_job_when_max_retries_exceeded(self) -> None:
        executor = JobExecutor(action_executor=FakeFailingActionExecutor())  # type: ignore[arg-type]
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        job = AgentJob.create(
            kind="debug",
            objective="retry exhausted",
            input_query="fail",
            max_retries=0,
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )
        self.store.create(job)

        runtime.tick()
        failed = runtime.get_job(job.job_id)

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertIn("max_retries_exceeded", failed.blocked_reason)
        self.assertEqual(failed.retry_count, 1)

    def test_resume_job_from_blocked_adds_checkpoint(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = runtime.create_job(kind="debug", objective="blocked", input_query="blocked")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.BLOCKED.value, reason="limit")
        self.store.save(job)

        resumed = runtime.resume_job(job.job_id)

        self.assertEqual(resumed.status, JobStatus.RUNNING.value)
        memory = resumed.artifacts["working_memory"]
        self.assertEqual(memory["semantic_checkpoints"][-1]["phase"], "resume")

    def test_last_completed_action_index_defaults_to_minus_one(self) -> None:
        job = AgentJob.create(kind="debug", objective="fresh", input_query="fresh")

        self.assertEqual(job.last_completed_action_index, -1)

    def test_last_completed_action_index_persists_in_serialization(self) -> None:
        job = AgentJob.create(kind="debug", objective="persist", input_query="persist")
        job = job.with_runtime_payload(last_completed_action_index=3)

        restored = AgentJob.from_dict(job.to_dict())

        self.assertEqual(restored.last_completed_action_index, 3)

    def test_runtime_lock_helpers_tolerate_missing_or_invalid_payloads(self) -> None:
        self.assertEqual(AgentRuntime._runtime_lock_generation(None), 0)
        self.assertEqual(AgentRuntime._runtime_lock_generation({"generation": "bad"}), 0)
        self.assertEqual(AgentRuntime._runtime_lock_generation({"generation": "3"}), 3)
        self.assertEqual(AgentRuntime._runtime_lock_ttl(None), 30.0)
        self.assertEqual(AgentRuntime._runtime_lock_ttl({"ttl_seconds": "bad"}), 30.0)
        self.assertEqual(AgentRuntime._runtime_lock_ttl({"ttl_seconds": 0}), 30.0)
        self.assertEqual(AgentRuntime._runtime_lock_ttl({"ttl_seconds": 0.01}), 0.05)

    def test_workspace_lock_result_requires_ok_and_acquired_paths(self) -> None:
        empty = AgentJob.create(kind="task", objective="none", input_query="none")
        bad = empty.with_runtime_payload(artifacts={"workspace_lock_result": {"ok": True, "acquired": []}})
        good = empty.with_runtime_payload(
            artifacts={"workspace_lock_result": {"ok": True, "acquired": [{"path": "app.py"}]}}
        )

        self.assertIsNone(AgentRuntime._workspace_lock_result(empty))
        self.assertIsNone(AgentRuntime._workspace_lock_result(bad))
        self.assertEqual(AgentRuntime._workspace_lock_result(good), {"ok": True, "acquired": [{"path": "app.py"}]})

    def test_workspace_lock_fenced_job_blocks_runnable_job(self) -> None:
        job = AgentJob.create(kind="task", objective="fenced", input_query="fenced")

        fenced = AgentRuntime._workspace_lock_fenced_job(job)

        self.assertEqual(fenced.status, JobStatus.BLOCKED.value)
        self.assertEqual(fenced.blocked_reason, "workspace_lock_fenced")

    def test_failed_job_after_executor_error_transitions_to_failed(self) -> None:
        runtime = self._runtime()
        job = AgentJob.create(kind="task", objective="boom", input_query="boom")

        failed = runtime._failed_job_after_executor_error(job, RuntimeError("boom"))

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertEqual(failed.blocked_reason, "boom")

    def test_record_patch_result_blocks_completion_without_required_evidence(self) -> None:
        # NEXO-AUDIT-013: aunque post-patch reporte PASS, no se cierra COMPLETED si el
        # objetivo exige tests y no hay evidencia de tests verdes (gate MissionVerifier).
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = runtime.create_job(kind="patch", objective="deja los tests pasando", input_query="tests")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.save(job)

        result = runtime.record_patch_result(
            job.job_id,
            passed=True,
            applied_paths=("app.py",),
            task_state={"status": "patched"},
            message="post-patch ok",
        )

        self.assertEqual(result.status, JobStatus.BLOCKED.value)
        self.assertIn("mission_verification", result.artifacts)

    def test_record_patch_result_completes_when_no_required_deliverable_missing(self) -> None:
        # NEXO-AUDIT-013: el gate no sobre-bloquea: un objetivo sin entregables faltantes
        # (no exige tests; patch aplicado) se cierra COMPLETED pese a criterios blandos.
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = runtime.create_job(kind="patch", objective="corrige el bug del parser", input_query="fix")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.store.save(job)

        result = runtime.record_patch_result(
            job.job_id,
            passed=True,
            applied_paths=("parser.py",),
            task_state={"status": "patched"},
            message="post-patch ok",
        )

        self.assertEqual(result.status, JobStatus.COMPLETED.value)

    def test_record_patch_result_rejects_awaiting_approval_without_mutation(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = runtime.create_job(
            kind="patch",
            objective="aplica el patch",
            input_query="patch",
            requires_approval=True,
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.store.save(job)

        with self.assertRaisesRegex(ValueError, "decision humana"):
            runtime.record_patch_result(
                job.job_id,
                passed=True,
                applied_paths=("app.py",),
                task_state={"status": "patched"},
                message="callback tardio",
            )

        persisted = self.store.get(job.job_id)
        self.assertEqual(persisted.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertTrue(persisted.requires_approval)
        self.assertEqual(persisted.final_result, "")
        self.assertEqual(persisted.affected_paths, ())

    def test_record_patch_result_accepts_explicit_patch_confirmation(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        pending_patch = PendingPatch(
            changes=(ProposedFileChange(path="app.py", content="fixed\n"),),
            confirmation_policy="confirm",
        )
        job = runtime.create_job(
            kind="patch",
            objective="aplica el patch confirmado",
            input_query="patch",
            requires_approval=True,
        )
        job = job.with_runtime_payload(pending_patch=pending_patch.to_dict())
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.store.save(job)

        result = runtime.record_patch_result(
            job.job_id,
            passed=False,
            applied_paths=("app.py",),
            task_state={"status": "rolled_back"},
            message="post-patch fallo despues de confirmacion",
            approval_confirmed=True,
        )

        self.assertEqual(result.status, JobStatus.FAILED.value)
        self.assertFalse(result.requires_approval)
        self.assertIsNotNone(result.approved_at)

    def test_reject_approval_rejects_jobs_without_pending_approval(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        running = runtime.create_job(kind="debug", objective="en curso", input_query="debug")
        running = running.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        completed = runtime.create_job(kind="debug", objective="terminado", input_query="debug")
        completed = completed.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        completed = completed.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        self.store.save(running)
        self.store.save(completed)

        for job in (running, completed):
            with self.assertRaisesRegex(ValueError, "no tiene una aprobacion pendiente"):
                runtime.reject_approval(job.job_id)
            self.assertEqual(self.store.get(job.job_id).status, job.status)

    def test_tick_redacts_internal_error_in_status(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        secret = "tick-secret-123"
        runtime.run_next = MagicMock(side_effect=RuntimeError(f"api_key={secret}"))  # type: ignore[method-assign]

        snapshot = runtime.tick()

        self.assertNotIn(secret, snapshot.last_error)
        self.assertIn("[REDACTED]", snapshot.last_error)

    def test_result_callbacks_do_not_mutate_terminal_jobs(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = runtime.create_job(kind="patch", objective="terminal", input_query="patch")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        self.store.save(job)

        patch_result = runtime.record_patch_result(
            job.job_id,
            passed=False,
            applied_paths=("late.py",),
            task_state={"status": "late"},
            message="late patch result",
        )
        for result in (patch_result,):
            self.assertEqual(result.status, JobStatus.COMPLETED.value)
            self.assertEqual(result.final_result, "")
            self.assertEqual(result.affected_paths, ())
            self.assertNotIn("patch_failed", [event["event_type"] for event in result.execution_trace])

    def test_last_completed_action_index_advances_with_second_action(self) -> None:
        second_action = AgentAction(action_type="search_repo", args={"query": "tests"})
        decider = FakeDecider((JobDecision(status="CONTINUE", next_actions=(second_action,)),))
        executor = JobExecutor(
            action_executor=FakeActionExecutor(),  # type: ignore[arg-type]
            step_decider=decider,  # type: ignore[arg-type]
            objective_evaluator=FakeEvaluator(),  # type: ignore[arg-type]
        )
        runtime = AgentRuntime(job_store=self.store, executor=executor)
        runtime.create_job(
            kind="debug",
            objective="two steps",
            input_query="two steps",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
        )

        first = runtime.run_next()
        self.assertIsNotNone(first)
        self.assertEqual(first.last_completed_action_index, 0)

        second = runtime.run_next()
        self.assertIsNotNone(second)
        self.assertEqual(second.last_completed_action_index, 1)

    def test_status_snapshot_includes_operator_detail(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = runtime.create_job(
            kind="debug",
            objective="operator detail",
            input_query="detail",
            artifacts={"actions": [AgentAction(action_type="read_file", args={"path": "app.py"}).to_dict()]},
            affected_paths=("app.py",),
        )
        runtime.active_job_id = job.job_id

        snapshot = runtime.get_status()

        self.assertEqual(snapshot.active_job_id, job.job_id)
        self.assertEqual(snapshot.active_objective, "operator detail")
        self.assertEqual(snapshot.next_action, "read_file")
        self.assertEqual(snapshot.files_modified, ())

        memory = JobWorkingMemory(
            job.job_id,
            observations=(JobObservation("a1", "apply_patch", "patch aplicado", "ok", ("app.py",), "PASS"),),
        )
        runtime.job_store.save(job.with_runtime_payload(artifacts=artifact_with_memory(job, memory)))

        snapshot = runtime.get_status()

        self.assertEqual(snapshot.files_modified, ("app.py",))

    def test_status_snapshot_has_no_active_job_when_only_closed_jobs_exist(self) -> None:
        runtime = AgentRuntime(job_store=self.store, executor=JobExecutor())
        job = AgentJob.create(kind="debug", objective="closed", input_query="closed")
        job = (
            job.transition_to(JobStatus.PLANNING.value)
            .transition_to(JobStatus.RUNNING.value)
            .transition_to(JobStatus.VALIDATING.value)
            .transition_to(JobStatus.COMPLETED.value)
        )
        self.store.create(job)

        snapshot = runtime.get_status()

        self.assertEqual(snapshot.active_job_id, "")
        self.assertEqual(snapshot.active_objective, "")
        self.assertFalse(snapshot.can_continue)


if __name__ == "__main__":
    unittest.main()
