from __future__ import annotations

import unittest

from nexo import action_contracts
from nexo import agent_actions as job_contracts
from nexo import contracts as turn_contracts
from nexo.action_bridge import (
    JOB_TO_TURN_ACTION_NAMES,
    TURN_TO_JOB_ACTION_NAMES,
    _risk_class_to_risk_level,
    _risk_level_to_confirmation_policy,
    _risk_level_to_risk_class,
    job_action_to_turn_action,
    turn_action_to_job_action,
)


class TestRiskConversions(unittest.TestCase):
    def test_risk_level_high_maps_to_confirm(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("high"), "FILE_WRITE")
        self.assertEqual(_risk_level_to_confirmation_policy("high"), "confirm")

    def test_risk_level_dangerous_maps_to_confirm(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("dangerous"), "FILE_WRITE")
        self.assertEqual(_risk_level_to_confirmation_policy("dangerous"), "confirm")

    def test_risk_level_confirm_strict_maps_to_confirm_strict(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("confirm_strict"), "FILE_WRITE")
        self.assertEqual(_risk_level_to_confirmation_policy("confirm_strict"), "confirm_strict")

    def test_risk_level_medium_maps_to_sandbox(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("medium"), "SANDBOX")

    def test_risk_level_sandbox_maps_to_sandbox(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("sandbox"), "SANDBOX")

    def test_risk_level_low_maps_to_read_only(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("low"), "READ_ONLY")

    def test_risk_level_empty_maps_to_file_write(self) -> None:
        self.assertEqual(_risk_level_to_risk_class(""), "FILE_WRITE")
        self.assertEqual(_risk_level_to_confirmation_policy(""), "confirm_strict")

    def test_risk_level_none_maps_to_file_write(self) -> None:
        self.assertEqual(_risk_level_to_risk_class(None), "FILE_WRITE")  # type: ignore[arg-type]
        self.assertEqual(_risk_level_to_confirmation_policy(None), "confirm_strict")  # type: ignore[arg-type]

    def test_unknown_risk_level_requires_strict_confirmation(self) -> None:
        self.assertEqual(_risk_level_to_risk_class("surprising"), "FILE_WRITE")
        self.assertEqual(_risk_level_to_confirmation_policy("surprising"), "confirm_strict")

    def test_risk_class_confirm_strict_maps_to_confirm_strict_level(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("CONFIRM_STRICT"), "confirm_strict")

    def test_risk_class_shell_unsafe_maps_to_confirm_strict(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("SHELL_UNSAFE"), "confirm_strict")

    def test_risk_class_confirm_maps_to_confirm(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("CONFIRM"), "confirm")

    def test_file_write_classes_map_to_confirm(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("FILE_WRITE"), "confirm")
        self.assertEqual(_risk_class_to_risk_level("FILE_CREATE"), "confirm")

    def test_risk_class_shell_git_write_maps_to_confirm(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("SHELL_GIT_WRITE"), "confirm")

    def test_risk_class_sandbox_maps_to_medium(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("SANDBOX"), "medium")

    def test_risk_class_read_only_maps_to_low(self) -> None:
        self.assertEqual(_risk_class_to_risk_level("READ_ONLY"), "low")

    def test_risk_class_empty_maps_to_low(self) -> None:
        self.assertEqual(_risk_class_to_risk_level(""), "low")

    def test_risk_class_none_maps_to_low(self) -> None:
        self.assertEqual(_risk_class_to_risk_level(None), "low")  # type: ignore[arg-type]


class TestTurnToJobAction(unittest.TestCase):
    def _turn(self, name: str, **kwargs) -> turn_contracts.AgentAction:
        return turn_contracts.AgentAction(name=name, args=kwargs)

    def test_read_file_converts(self) -> None:
        turn = self._turn("read_file", path="app.py")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.action_type, "read_file")
        self.assertEqual(job.args["path"], "app.py")

    def test_list_directory_converts_to_list_dir(self) -> None:
        turn = self._turn("list_directory", path="src/")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.action_type, "list_dir")

    def test_search_code_converts_to_retrieve_context(self) -> None:
        turn = self._turn("search_code", query="def main")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.action_type, "retrieve_context")

    def test_runtime_risk_classes_are_preserved(self) -> None:
        for risk_class in ("FILE_WRITE", "FILE_DELETE", "SHELL_UNSAFE"):
            with self.subTest(risk_class=risk_class):
                self.assertEqual(_risk_level_to_risk_class(risk_class), risk_class)

    def test_run_relevant_tests_converts_to_run_tests(self) -> None:
        turn = self._turn("run_relevant_tests")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.action_type, "run_tests")

    def test_request_approval_converts(self) -> None:
        turn = self._turn("request_approval")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.action_type, "request_approval")

    def test_stop_converts_to_close_mission(self) -> None:
        turn = self._turn("stop")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.action_type, "close_mission")

    def test_risk_level_preserved(self) -> None:
        turn = turn_contracts.AgentAction(name="propose_patch", args={}, risk_level="high")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.risk_class, "FILE_WRITE")
        self.assertEqual(job.confirmation_policy, "confirm")

    def test_requires_confirmation_preserved(self) -> None:
        turn = turn_contracts.AgentAction(name="read_file", args={}, requires_confirmation=True)
        job = turn_action_to_job_action(turn)
        self.assertTrue(job.requires_confirmation)

    def test_unknown_risk_level_does_not_fail_open(self) -> None:
        turn = turn_contracts.AgentAction(name="propose_patch", args={}, risk_level="surprising")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.risk_class, "FILE_WRITE")
        self.assertEqual(job.confirmation_policy, "confirm_strict")
        self.assertTrue(job.requires_confirmation)

    def test_expected_output_preserved(self) -> None:
        turn = turn_contracts.AgentAction(name="read_file", args={}, expected_output="file content")
        job = turn_action_to_job_action(turn)
        self.assertEqual(job.expected_output, "file content")

    def test_unknown_name_raises_value_error(self) -> None:
        turn = self._turn("nonexistent_action")
        with self.assertRaises(ValueError):
            turn_action_to_job_action(turn)

    def test_all_turn_to_job_names_are_mapped(self) -> None:
        for turn_name in TURN_TO_JOB_ACTION_NAMES:
            with self.subTest(turn_name=turn_name):
                turn = self._turn(turn_name)
                job = turn_action_to_job_action(turn)
                self.assertIsInstance(job, job_contracts.AgentAction)

    def test_turn_bridge_uses_action_contracts_normalizer(self) -> None:
        for turn_name, job_name in TURN_TO_JOB_ACTION_NAMES.items():
            with self.subTest(turn_name=turn_name):
                self.assertEqual(job_name, action_contracts.normalize_action_kind(turn_name))


class TestJobToTurnAction(unittest.TestCase):
    def _job(self, action_type: str, **kwargs) -> job_contracts.AgentAction:
        return job_contracts.AgentAction(action_type=action_type, args=kwargs)

    def test_read_file_converts(self) -> None:
        job = self._job("read_file", path="core.py")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.name, "read_file")
        self.assertEqual(turn.args["path"], "core.py")

    def test_list_dir_converts_to_list_directory(self) -> None:
        job = self._job("list_dir")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.name, "list_directory")

    def test_search_repo_preserves_search_repo_kind(self) -> None:
        job = self._job("search_repo")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.name, "search_repo")

    def test_run_tests_converts(self) -> None:
        job = self._job("run_tests")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.name, "run_tests")

    def test_close_mission_converts_to_stop(self) -> None:
        job = self._job("close_mission")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.name, "stop")

    def test_close_job_converts_to_stop(self) -> None:
        job = self._job("close_job")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.name, "stop")

    def test_risk_class_to_risk_level_in_turn(self) -> None:
        job = job_contracts.AgentAction(action_type="verify_patch", args={}, risk_class="CONFIRM_STRICT")
        turn = job_action_to_turn_action(job)
        self.assertEqual(turn.risk_level, "confirm_strict")

    def test_requires_confirmation_preserved(self) -> None:
        job = job_contracts.AgentAction(action_type="read_file", args={}, requires_confirmation=True)
        turn = job_action_to_turn_action(job)
        self.assertTrue(turn.requires_confirmation)

    def test_reason_is_set(self) -> None:
        job = self._job("read_file")
        turn = job_action_to_turn_action(job)
        self.assertIn("runtime persistente", turn.reason)

    def test_unknown_action_type_raises_value_error(self) -> None:
        # build a valid job action then mutate its action_type via object.__setattr__
        # because AgentAction validates on __init__
        job = self._job("read_file")
        object.__setattr__(job, "action_type", "totally_unknown_for_bridge")
        with self.assertRaises(ValueError):
            job_action_to_turn_action(job)

    def test_all_job_to_turn_names_are_mapped(self) -> None:
        for job_name in JOB_TO_TURN_ACTION_NAMES:
            with self.subTest(job_name=job_name):
                job = self._job(job_name)
                turn = job_action_to_turn_action(job)
                self.assertIsInstance(turn, turn_contracts.AgentAction)

    def test_job_bridge_keeps_runtime_contract_coverage(self) -> None:
        self.assertEqual(set(JOB_TO_TURN_ACTION_NAMES), action_contracts.RUNTIME_ACTION_TYPES)

    def test_job_bridge_returns_known_turn_name_for_each_runtime_action(self) -> None:
        for job_name, turn_name in JOB_TO_TURN_ACTION_NAMES.items():
            with self.subTest(job_name=job_name):
                self.assertIn(action_contracts.normalize_action_kind(job_name), action_contracts.ACTION_KIND_VALUES)
                self.assertIn(action_contracts.normalize_action_kind(turn_name), action_contracts.ACTION_KIND_VALUES)


class TestRoundTrip(unittest.TestCase):
    def test_read_file_round_trip_preserves_args(self) -> None:
        original = turn_contracts.AgentAction(name="read_file", args={"path": "models.py"})
        job = turn_action_to_job_action(original)
        back = job_action_to_turn_action(job)
        self.assertEqual(back.args["path"], "models.py")

    def test_propose_patch_round_trip_preserves_confirmation(self) -> None:
        original = turn_contracts.AgentAction(
            name="propose_patch", args={}, requires_confirmation=True, risk_level="high"
        )
        job = turn_action_to_job_action(original)
        back = job_action_to_turn_action(job)
        self.assertTrue(back.requires_confirmation)


if __name__ == "__main__":
    unittest.main()
