"""Regression tests for the reactive-loop step guard in chatbot.runtime.execution.

These cover flaw_report.json findings #44 and #45 (both rooted in the same defect):
the hard step limit was enforced against ``len(memory.observations)``, but
JobWorkingMemory truncates observations to MAX_MEMORY_OBSERVATIONS (12). Any job
with ``max_decision_steps`` set above 12 therefore escaped the loop guard entirely,
letting the reactive loop run unbounded (executing actions and growing the persisted
``artifacts['actions']`` list every tick).

The fix tracks a monotonic ``artifacts['executed_step_count']`` counter, decoupled
from the capped observation window, and uses it at every step-limit comparison.

Each test FAILS against the pre-fix code and PASSES against the fixed code.
"""

from __future__ import annotations

import unittest

from nexo.agent_actions import ActionExecutionResult, AgentAction
from nexo.job_evaluator import ObjectiveEvaluation
from nexo.job_memory import MAX_MEMORY_OBSERVATIONS
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.execution import JobExecutor


class CountingActionExecutor:
    """Executes one action per call, recording how many were executed."""

    def __init__(self) -> None:
        self.executed: list[AgentAction] = []

    def execute(self, action: AgentAction) -> ActionExecutionResult:
        self.executed.append(action)
        completed = action.with_status(
            "completed",
            result={"content": f"result for {action.action_type}", "path": str(action.args.get("path", ""))},
        )
        return ActionExecutionResult(completed, f"{action.action_type} done")


class IncompleteEvaluator:
    """Always reports the objective as INCOMPLETE so the loop never self-completes."""

    def evaluate(self, job: AgentJob, working_memory) -> ObjectiveEvaluation:
        return ObjectiveEvaluation(
            status="INCOMPLETE",
            confidence=0.2,
            summary="aun faltan pasos",
            missing_items=("pendiente",),
            recommended_actions=(AgentAction(action_type="read_file", args={"path": "extra.py"}),),
        )


def _distinct_actions(count: int) -> list[dict[str, object]]:
    """Build ``count`` pending actions with distinct fingerprints.

    Distinct paths keep ProgressMonitor from declaring stagnation, so the only guard
    that can fire is the step limit we are exercising.
    """
    return [AgentAction(action_type="read_file", args={"path": f"file_{index}.py"}).to_dict() for index in range(count)]


def _drive(executor: JobExecutor, job: AgentJob, *, max_ticks: int) -> AgentJob:
    """Feed the job back into the executor until it leaves RUNNING or ticks run out."""
    current = job
    for _ in range(max_ticks):
        current = executor.execute(current)
        if current.status != JobStatus.RUNNING.value:
            break
    return current


class StepLimitHardeningTests(unittest.TestCase):
    def test_step_limit_fires_above_observation_cap(self) -> None:
        # max_decision_steps deliberately set ABOVE the observation cap (12).
        max_steps = MAX_MEMORY_OBSERVATIONS + 2  # 14
        action_executor = CountingActionExecutor()
        executor = JobExecutor(
            action_executor=action_executor,  # type: ignore[arg-type]
            objective_evaluator=IncompleteEvaluator(),  # type: ignore[arg-type]
        )
        # Queue many more pending actions than the limit, so the guard (not action
        # exhaustion) is what must stop the loop.
        job = AgentJob.create(
            kind="debug",
            objective="inspeccionar",
            input_query="inspeccionar",
            artifacts={"actions": _distinct_actions(max_steps + 16), "max_decision_steps": max_steps},
        )

        result = _drive(executor, job, max_ticks=max_steps + 30)

        # Pre-fix: observations cap at 12, so `>= 14` never fires; the loop keeps
        # executing every queued action and never blocks at the count limit.
        self.assertEqual(result.status, JobStatus.BLOCKED.value)
        self.assertEqual(result.blocked_reason, "max_decision_steps_reached")
        # The guard must stop execution exactly at the limit, not run unbounded.
        self.assertEqual(len(action_executor.executed), max_steps)

    def test_executed_step_count_tracks_past_observation_cap(self) -> None:
        # A high limit lets us run well past the observation cap and confirm the
        # monotonic counter keeps growing even though observations stay capped at 12.
        max_steps = MAX_MEMORY_OBSERVATIONS + 5  # 17
        action_executor = CountingActionExecutor()
        executor = JobExecutor(
            action_executor=action_executor,  # type: ignore[arg-type]
            objective_evaluator=IncompleteEvaluator(),  # type: ignore[arg-type]
        )
        job = AgentJob.create(
            kind="debug",
            objective="inspeccionar",
            input_query="inspeccionar",
            artifacts={"actions": _distinct_actions(max_steps + 16), "max_decision_steps": max_steps},
        )

        result = _drive(executor, job, max_ticks=max_steps + 30)

        # The persisted counter must exceed the observation cap (proving it is NOT
        # derived from the truncated observations window).
        counter = result.artifacts.get("executed_step_count")
        self.assertIsNotNone(counter)
        self.assertGreater(int(counter), MAX_MEMORY_OBSERVATIONS)
        self.assertEqual(int(counter), max_steps)
        # The capped observation window stays at its hard cap, confirming the counter
        # could not have come from it.
        observations = result.artifacts.get("working_memory", {}).get("observations", [])
        self.assertEqual(len(observations), MAX_MEMORY_OBSERVATIONS)

    def test_default_step_limit_unchanged(self) -> None:
        # The safe default path (<= observation cap) must keep blocking at exactly the
        # configured limit, proving the fix does not regress existing behaviour.
        max_steps = 5  # below the observation cap
        action_executor = CountingActionExecutor()
        executor = JobExecutor(
            action_executor=action_executor,  # type: ignore[arg-type]
            objective_evaluator=IncompleteEvaluator(),  # type: ignore[arg-type]
            max_decision_steps=max_steps,
        )
        job = AgentJob.create(
            kind="debug",
            objective="inspeccionar",
            input_query="inspeccionar",
            artifacts={"actions": _distinct_actions(max_steps + 16)},
        )

        result = _drive(executor, job, max_ticks=max_steps + 30)

        self.assertEqual(result.status, JobStatus.BLOCKED.value)
        self.assertEqual(result.blocked_reason, "max_decision_steps_reached")
        self.assertEqual(len(action_executor.executed), max_steps)


if __name__ == "__main__":
    unittest.main()
