from __future__ import annotations

import unittest

from nexo.mission_state import UnifiedMissionState, can_transition_unified, normalize_agent_state


class MissionStateTests(unittest.TestCase):
    def test_maps_legacy_states_to_unified_state(self) -> None:
        self.assertEqual(normalize_agent_state("executing"), UnifiedMissionState.RUNNING.value)
        self.assertEqual(normalize_agent_state("awaiting_confirmation"), UnifiedMissionState.AWAITING_APPROVAL.value)
        self.assertEqual(normalize_agent_state("replanning"), UnifiedMissionState.PLANNING.value)

    def test_valid_transition(self) -> None:
        self.assertTrue(can_transition_unified("queued", "planning"))
        self.assertTrue(can_transition_unified("running", "validating"))

    def test_invalid_transition(self) -> None:
        self.assertFalse(can_transition_unified("completed", "running"))


if __name__ == "__main__":
    unittest.main()
