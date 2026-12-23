from __future__ import annotations

import unittest

from nexo.job_memory import JobObservation, JobWorkingMemory, SemanticCheckpoint
from nexo.jobs import utc_now
from nexo.progress_monitor import (
    ProgressAssessment,
    ProgressMonitor,
    _action_fingerprint,
    _output_fingerprint,
    assess_progress,
)


def _obs(action_type: str, paths: tuple[str, ...] = (), output: str = "ok", status: str = "PASS") -> JobObservation:
    return JobObservation(
        action_id=f"a_{action_type}_{id(paths)}",
        action_type=action_type,
        summary=f"{action_type} ok",
        output_excerpt=output,
        paths=paths,
        status=status,
        created_at=utc_now(),
    )


def _chk(phase: str) -> SemanticCheckpoint:
    return SemanticCheckpoint(
        checkpoint_id=f"chk_{phase}",
        phase=phase,
        summary=f"checkpoint {phase}",
        created_at=utc_now(),
    )


def _mem(**kwargs) -> JobWorkingMemory:
    base = {"job_id": "job_test"}
    base.update(kwargs)
    return JobWorkingMemory(**base)


class TestActionFingerprint(unittest.TestCase):
    def test_same_action_same_paths_same_fingerprint(self) -> None:
        fp1 = _action_fingerprint("run_tests", ("app.py",))
        fp2 = _action_fingerprint("run_tests", ("app.py",))
        self.assertEqual(fp1, fp2)

    def test_different_action_different_fingerprint(self) -> None:
        fp1 = _action_fingerprint("run_tests", ("app.py",))
        fp2 = _action_fingerprint("read_file", ("app.py",))
        self.assertNotEqual(fp1, fp2)

    def test_different_paths_different_fingerprint(self) -> None:
        fp1 = _action_fingerprint("read_file", ("app.py",))
        fp2 = _action_fingerprint("read_file", ("other.py",))
        self.assertNotEqual(fp1, fp2)


class TestOutputFingerprint(unittest.TestCase):
    def test_same_output_same_fingerprint(self) -> None:
        fp1 = _output_fingerprint("FAILED 3 tests")
        fp2 = _output_fingerprint("FAILED 3 tests")
        self.assertEqual(fp1, fp2)

    def test_different_output_different_fingerprint(self) -> None:
        fp1 = _output_fingerprint("FAILED 3 tests")
        fp2 = _output_fingerprint("OK 10 tests")
        self.assertNotEqual(fp1, fp2)

    def test_normalizes_whitespace(self) -> None:
        fp1 = _output_fingerprint("FAILED  3   tests")
        fp2 = _output_fingerprint("FAILED 3 tests")
        self.assertEqual(fp1, fp2)


class TestProgressMonitorNoObservations(unittest.TestCase):
    def test_empty_memory_returns_continue(self) -> None:
        monitor = ProgressMonitor()
        mem = _mem()
        result = monitor.assess(mem)
        self.assertEqual(result.recommendation, "continue")
        self.assertGreater(result.progress_score, 0.0)

    def test_has_progress_with_diverse_observations(self) -> None:
        monitor = ProgressMonitor()
        mem = _mem(
            observations=(
                _obs("read_file", ("app.py",)),
                _obs("search_repo", ("router.py",)),
                _obs("retrieve_context", ("tests/",)),
            ),
            facts=("fact1", "fact2"),
        )
        result = monitor.assess(mem)
        self.assertEqual(result.recommendation, "continue")
        self.assertTrue(result.has_progress)


class TestProgressMonitorRepeatedActions(unittest.TestCase):
    def test_detects_repeated_action_type(self) -> None:
        monitor = ProgressMonitor(max_repeated_actions=2)
        same_obs = _obs("run_tests", ("tests/",), "FAILED")
        mem = _mem(observations=(same_obs, same_obs, same_obs))
        result = monitor.assess(mem)
        self.assertIn("run_tests", result.repeated_actions)
        self.assertFalse(result.has_progress)

    def test_no_repeat_below_threshold(self) -> None:
        monitor = ProgressMonitor(max_repeated_actions=3)
        obs = _obs("run_tests", ("tests/",))
        mem = _mem(observations=(obs, obs))
        result = monitor.assess(mem)
        self.assertEqual(result.repeated_actions, ())


class TestProgressMonitorRepeatedTestOutputs(unittest.TestCase):
    def test_detects_identical_test_output(self) -> None:
        monitor = ProgressMonitor()
        obs1 = _obs("run_tests", ("tests/",), "FAILED 5 assertions error returncode 1")
        obs2 = _obs("run_tests", ("tests/",), "FAILED 5 assertions error returncode 1")
        mem = _mem(observations=(obs1, _obs("read_file"), obs2))
        result = monitor.assess(mem)
        self.assertGreater(len(result.repeated_outputs), 0)
        self.assertEqual(result.recommendation, "enter_repair")

    def test_different_test_outputs_no_repeat(self) -> None:
        monitor = ProgressMonitor()
        obs1 = _obs("run_tests", ("tests/",), "FAILED 5 errors returncode 1")
        obs2 = _obs("run_tests", ("tests/",), "OK 10 passed returncode 0")
        mem = _mem(observations=(obs1, obs2))
        result = monitor.assess(mem)
        self.assertEqual(result.repeated_outputs, ())


class TestProgressMonitorPhaseStagnation(unittest.TestCase):
    def test_detects_stagnant_phase(self) -> None:
        monitor = ProgressMonitor(max_stagnant_phases=3)
        checkpoints = tuple(_chk("verification") for _ in range(3))
        mem = _mem(
            observations=(_obs("run_tests"),),
            semantic_checkpoints=checkpoints,
        )
        result = monitor.assess(mem, current_phase="verification")
        self.assertIn(result.recommendation, {"block", "request_user_input"})

    def test_no_stagnation_with_phase_changes(self) -> None:
        monitor = ProgressMonitor(max_stagnant_phases=3)
        checkpoints = (_chk("planning"), _chk("running"), _chk("verification"))
        mem = _mem(
            observations=(_obs("read_file"),),
            semantic_checkpoints=checkpoints,
        )
        result = monitor.assess(mem, current_phase="reporting")
        self.assertEqual(result.recommendation, "continue")


class TestProgressMonitorCriteriaStagnation(unittest.TestCase):
    def test_many_pending_criteria_requests_input(self) -> None:
        monitor = ProgressMonitor(max_stagnant_phases=2)
        checkpoints = tuple(_chk("verification") for _ in range(2))
        mem = _mem(
            observations=(_obs("run_tests"),),
            semantic_checkpoints=checkpoints,
        )
        criteria = {f"crit_{i}": "pending" for i in range(5)}
        result = monitor.assess(mem, current_phase="verification", criteria_status=criteria)
        self.assertIn(result.recommendation, {"block", "request_user_input"})
        self.assertGreater(len(result.stagnant_criteria), 0)

    def test_no_stagnation_with_satisfied_criteria(self) -> None:
        monitor = ProgressMonitor()
        mem = _mem(observations=(_obs("read_file"),))
        criteria = {"crit_0": "satisfied", "crit_1": "satisfied"}
        result = monitor.assess(mem, criteria_status=criteria)
        self.assertEqual(result.stagnant_criteria, ())


class TestProgressMonitorHelpers(unittest.TestCase):
    def test_is_stalled_block(self) -> None:
        monitor = ProgressMonitor()
        assessment = ProgressAssessment(
            has_progress=False,
            progress_score=0.0,
            repeated_actions=(),
            repeated_outputs=(),
            stagnant_criteria=(),
            recommendation="block",
            reason="test",
        )
        self.assertTrue(monitor.is_stalled(assessment))
        self.assertTrue(monitor.should_block(assessment))
        self.assertFalse(monitor.should_enter_repair(assessment))

    def test_continue_not_stalled(self) -> None:
        monitor = ProgressMonitor()
        assessment = ProgressAssessment(
            has_progress=True,
            progress_score=0.8,
            repeated_actions=(),
            repeated_outputs=(),
            stagnant_criteria=(),
            recommendation="continue",
            reason="ok",
        )
        self.assertFalse(monitor.is_stalled(assessment))


class TestAssessProgressFunction(unittest.TestCase):
    def test_function_delegates_to_monitor(self) -> None:
        mem = _mem(observations=(_obs("read_file", ("x.py",)),))
        result = assess_progress(mem)
        self.assertIsInstance(result, ProgressAssessment)
        self.assertIn(
            result.recommendation, {"continue", "change_strategy", "enter_repair", "request_user_input", "block"}
        )


class TestProgressAssessmentToDict(unittest.TestCase):
    def test_to_dict_complete(self) -> None:
        assessment = ProgressAssessment(
            has_progress=True,
            progress_score=0.75,
            repeated_actions=("run_tests",),
            repeated_outputs=("abc123",),
            stagnant_criteria=("crit_0",),
            recommendation="change_strategy",
            reason="repeated actions",
        )
        d = assessment.to_dict()
        self.assertEqual(d["recommendation"], "change_strategy")
        self.assertEqual(d["repeated_actions"], ["run_tests"])
        self.assertEqual(d["progress_score"], 0.75)
        self.assertIn("reason", d)


if __name__ == "__main__":
    unittest.main()
