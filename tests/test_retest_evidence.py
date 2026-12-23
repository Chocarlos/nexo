from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace

import pytest

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.execution_isolation import ExecutionIsolation
from nexo.job_evaluator import JobObjectiveEvaluator
from nexo.job_memory import JobWorkingMemory, artifact_with_memory, memory_from_job
from nexo.jobs import AgentJob
from nexo.mission_validation import MissionValidationGate
from nexo.mission_verification import MissionVerifier
from nexo.objective_evaluator import ObjectiveEvaluator
from nexo.project_context import ProjectContextManager
from nexo.runtime.execution import JobExecutor
from nexo.runtime.storage import JobStore
from nexo.shell_runner import SafeShellRunner


def _observe(memory, command, returncode, **extra):
    result = {"command": command, "returncode": returncode, **extra}
    action = AgentAction(action_type="run_tests").with_status("completed", result=result)
    return memory.add_action_result(action)


def _evaluate(memory, **artifacts):
    job = AgentJob.create(kind="mission", objective="deja tests pasando", input_query="tests", artifacts=artifacts)
    return ObjectiveEvaluator().evaluate_job(job, memory)


def _restart(memory):
    return JobWorkingMemory.from_dict(json.loads(json.dumps(memory.to_dict())))


def test_real_unittest_retest_resolves_only_same_command_after_restart(tmp_path):
    target = tmp_path / "test_example.py"
    command = [sys.executable, "-m", "unittest", "test_example"]
    memory = JobWorkingMemory(job_id="job_retest")
    codes = []
    for expected in (False, True):
        target.write_text(
            f"import unittest\nclass T(unittest.TestCase):\n    def test_it(self): self.assertTrue({expected})\n"
        )
        run = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
        codes.append(run.returncode)
        memory = _restart(_observe(memory, command, run.returncode, stderr=run.stderr))
    assert codes == [1, 0]
    assert [item.status for item in memory.observations] == ["PASS", "PASS"]
    assert _evaluate(memory).status == "completed"
    assert (
        JobObjectiveEvaluator._deterministic_evaluation(
            AgentJob.create(kind="mission", objective="deja tests pasando", input_query="tests"), memory
        ).status
        == "COMPLETE"
    )


def test_other_target_does_not_erase_failure_even_after_observation_eviction():
    memory = _observe(JobWorkingMemory(job_id="job_other"), "python -m unittest failing", 1)
    for _ in range(30):
        memory = memory.add_action_result(
            AgentAction(action_type="read_file").with_status("completed", result={"content": "x"})
        )
    memory = _restart(_observe(memory, "python -m unittest unrelated", 0))
    assert _evaluate(memory).status == "failed"


@pytest.mark.parametrize("action_type", ["apply_patch", "write_file", "run_safe_command"])
def test_new_effect_requires_retest_even_when_model_claims_complete(action_type):
    memory = _observe(JobWorkingMemory(job_id="job_stale"), "python -m unittest tests", 0)
    memory = memory.add_action_result(
        AgentAction(action_type=action_type).with_status("completed", result={"path": "app.py"})
    )
    assert _evaluate(_restart(memory), completion_evaluation={"status": "COMPLETE"}).status != "completed"
    assert _evaluate(_observe(memory, "python -m unittest tests", 0)).status == "completed"


def test_read_does_not_invalidate_pass():
    memory = _observe(JobWorkingMemory(job_id="job_read"), "python -m unittest tests", 0)
    memory = memory.add_action_result(
        AgentAction(action_type="read_file").with_status("completed", result={"content": "x"})
    )
    assert _evaluate(_restart(memory)).status == "completed"


def test_explicit_validation_profile_keeps_current_retest_evidence_after_eviction():
    profile = {"task_kind": "change", "expected_actions": ["run_tests"], "artifact_paths": []}
    memory = _observe(JobWorkingMemory(job_id="job_profile_retest"), "python -m unittest tests", 1)
    memory = _observe(memory, "python -m unittest tests", 0)
    for _ in range(30):
        memory = memory.add_action_result(
            AgentAction(action_type="read_file").with_status("completed", result={"content": "x"})
        )
    memory = _restart(memory)
    assert not any(item.action_type == "run_tests" for item in memory.observations)
    assert _evaluate(memory, validation_profile=profile).status == "completed"
    job = AgentJob.create(
        kind="mission", objective="deja tests pasando", input_query="tests", artifacts={"validation_profile": profile}
    )
    assert JobObjectiveEvaluator._deterministic_evaluation(job, memory).status == "COMPLETE"
    changed = memory.add_action_result(
        AgentAction(action_type="write_file").with_status("completed", result={"path": "app.py"})
    )
    assert _evaluate(_restart(changed), validation_profile=profile).status != "completed"


@pytest.mark.parametrize(
    "returncode,extra", [(None, {}), (True, {}), ("0", {}), (1, {"stdout": "returncode: 0"}), (0, {"outcome": "fail"})]
)
def test_ambiguous_or_failed_result_cannot_supersede_failure(returncode, extra):
    memory = _observe(JobWorkingMemory(job_id="job_invalid"), "python -m unittest tests", 1)
    memory = _observe(memory, "python -m unittest tests", returncode, **extra)
    assert _evaluate(_restart(memory)).status != "completed"


def test_unknown_command_does_not_supersede_failure():
    memory = _observe(JobWorkingMemory(job_id="job_unknown"), "", 1)
    memory = _observe(memory, "", 0)
    assert _evaluate(_restart(memory)).status != "completed"


def test_latest_failure_supersedes_prior_pass():
    memory = _observe(JobWorkingMemory(job_id="job_latest"), "python -m unittest tests", 0)
    assert _evaluate(_observe(memory, "python -m unittest tests", 1)).status == "failed"


def test_legacy_observations_retest_and_failed_facts_are_conservative():
    memory = _observe(JobWorkingMemory(job_id="job_legacy"), "python -m unittest tests", 1)
    memory = _observe(memory, "python -m unittest tests", 0)
    payload = memory.to_dict()
    payload.pop("test_history", None)
    assert _evaluate(JobWorkingMemory.from_dict(payload)).status == "completed"
    payload["facts"] = ["run_tests/FAIL: evicted test"]
    assert _evaluate(JobWorkingMemory.from_dict(payload)).status != "completed"


def test_command_identity_keeps_argument_boundaries():
    memory = _observe(JobWorkingMemory(job_id="job_args"), ["python", "a b"], 1)
    assert _evaluate(_observe(memory, ["python", "a", "b"], 0)).status == "failed"


def test_bounded_history_cannot_drop_unresolved_failures():
    memory = _observe(JobWorkingMemory(job_id="job_limit"), "failing", 1)
    for i in range(160):
        memory = _observe(memory, f"test {i}", 0)
    assert _evaluate(_restart(memory)).status != "completed"


def test_executor_retest_and_new_job_store_instance_preserve_validation(tmp_path):
    context = ProjectContextManager(tmp_path, ".nexo_data")
    runner = SafeShellRunner(tmp_path, isolation=ExecutionIsolation(), timeout_seconds=30)
    executor = ActionExecutor(project_context=context, shell_runner=runner)
    jobs_dir = tmp_path / "job-store"
    job = JobStore(jobs_dir).create(
        AgentJob.create(kind="mission", objective="deja tests pasando", input_query="tests")
    )
    target = tmp_path / "test_case.py"
    memory = JobWorkingMemory(job_id=job.job_id)
    for passes in (False, True):
        target.write_text(
            f"import unittest\nclass TestCase(unittest.TestCase):\n    def test_it(self): self.assertTrue({passes})\n"
        )
        # The runtime records the code effect before validating its new revision.
        memory = memory.add_action_result(
            AgentAction(action_type="write_file").with_status("completed", result={"path": str(target)})
        )
        action = AgentAction(action_type="run_tests", args={"command": "python -m unittest test_case"})
        execution = executor.execute(action, job_id=job.job_id)
        assert execution.action.result["returncode"] == (0 if passes else 1)
        assert execution.action.result["cwd"] == str(tmp_path)
        memory = memory.add_action_result(action, execution)
        JobStore(jobs_dir).save(replace(job, artifacts=artifact_with_memory(job, memory)))
        job = JobStore(jobs_dir).get(job.job_id)
        memory = memory_from_job(job)
        evaluated = JobObjectiveEvaluator().evaluate(job, memory)
        assert evaluated.status == ("COMPLETE" if passes else "INCOMPLETE"), memory.test_history
        running = job.transition_to("planning").transition_to("running")
        final = JobExecutor(
            action_executor=executor,
            objective_evaluator=JobObjectiveEvaluator(),
            validation_gate=MissionValidationGate(),
        )._evaluate_completion(running, memory)
        assert final.status == ("completed" if passes else "blocked"), final.blocked_reason
    assert [item.status for item in memory.observations if item.action_type == "run_tests"] == ["FAIL", "PASS"]


@pytest.mark.parametrize("status", ["blocked", "awaiting_approval"])
def test_unexecuted_write_does_not_invalidate_pass(status):
    memory = _observe(JobWorkingMemory(job_id="job_wait"), "test", 0)
    memory = memory.add_action_result(AgentAction(action_type="write_file").with_status(status))
    assert _evaluate(_restart(memory)).status == "completed"


@pytest.mark.parametrize("payload", [None, [], {"revision": -1, "runs": []}, {"revision": 0, "runs": [{}]}])
def test_corrupt_history_cannot_be_read_as_no_failures(payload):
    memory = _observe(JobWorkingMemory(job_id="job_corrupt"), "test", 0)
    serialized = memory.to_dict()
    serialized["test_history"] = payload
    assert _evaluate(JobWorkingMemory.from_dict(serialized)).status != "completed"


def test_identical_command_in_different_cwd_does_not_resolve_failure():
    memory = _observe(JobWorkingMemory(job_id="job_cwd"), "test", 1, cwd="a")
    assert _evaluate(_observe(memory, "test", 0, cwd="b")).status == "failed"


def test_final_validation_gate_uses_latest_retest_instead_of_first_failure():
    memory = _observe(JobWorkingMemory(job_id="job_gate"), "test", 1)
    memory = _restart(_observe(memory, "test", 0))
    job = AgentJob.create(kind="mission", objective="deja tests pasando", input_query="tests")
    assert MissionValidationGate._tests_status(job, memory)[0]


def test_verification_report_cannot_accept_unresolved_other_target():
    memory = _observe(JobWorkingMemory(job_id="job_verify"), "failing", 1)
    memory = _observe(memory, "other", 0)
    assert not MissionVerifier._tests_passed(memory)


@pytest.mark.parametrize("code", ["0", True, None, 1])
def test_stdout_cannot_supply_success_returncode(code):
    memory = _observe(JobWorkingMemory(job_id="job_stdout"), "test", code, stdout="returncode: 0")
    assert _evaluate(memory).status != "completed"
