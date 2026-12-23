from __future__ import annotations

import unittest


class TestRebalancePhases(unittest.TestCase):
    PHASE1 = ("tests.test_pin_a", "tests.test_fast", "tests.test_slow", "tests.test_unknown")
    PHASE2 = ("tests.test_runtime", "tests.test_http")
    PINNED = ("tests.test_pin_a",)

    def _rebalance(self, timings, target: float):
        from nexo.test_strategy import rebalance_phases

        return rebalance_phases(
            timings,
            phase1=self.PHASE1,
            phase2=self.PHASE2,
            pinned=self.PINNED,
            phase1_target_seconds=target,
        )

    def test_empty_timings_keeps_static_partition(self) -> None:
        phase1, phase2 = self._rebalance({}, target=10.0)
        self.assertEqual(phase1, self.PHASE1)
        self.assertEqual(phase2, self.PHASE2)

    def test_demotes_slowest_module_when_over_budget(self) -> None:
        timings = {"tests.test_pin_a": 2.0, "tests.test_fast": 1.0, "tests.test_slow": 30.0}
        phase1, phase2 = self._rebalance(timings, target=10.0)
        self.assertNotIn("tests.test_slow", phase1)
        self.assertIn("tests.test_slow", phase2)
        self.assertIn("tests.test_fast", phase1)

    def test_pinned_modules_never_demoted(self) -> None:
        timings = {"tests.test_pin_a": 500.0, "tests.test_fast": 1.0, "tests.test_slow": 1.0}
        phase1, _ = self._rebalance(timings, target=10.0)
        self.assertIn("tests.test_pin_a", phase1)

    def test_modules_without_timing_stay_in_phase1(self) -> None:
        timings = {"tests.test_pin_a": 2.0, "tests.test_slow": 100.0}
        phase1, _ = self._rebalance(timings, target=10.0)
        self.assertIn("tests.test_unknown", phase1)

    def test_phase2_modules_never_promoted(self) -> None:
        timings = {"tests.test_runtime": 0.1, "tests.test_http": 0.1}
        phase1, phase2 = self._rebalance(timings, target=100.0)
        self.assertNotIn("tests.test_runtime", phase1)
        self.assertIn("tests.test_runtime", phase2)

    def test_union_preserved_and_deterministic(self) -> None:
        timings = {"tests.test_fast": 4.0, "tests.test_slow": 9.0, "tests.test_pin_a": 3.0}
        first = self._rebalance(timings, target=8.0)
        second = self._rebalance(dict(reversed(list(timings.items()))), target=8.0)
        self.assertEqual(first, second)
        phase1, phase2 = first
        self.assertEqual(set(phase1) | set(phase2), set(self.PHASE1) | set(self.PHASE2))
        self.assertEqual(len(phase1) + len(phase2), len(self.PHASE1) + len(self.PHASE2))

    def test_invalid_timing_values_ignored(self) -> None:
        timings = {"tests.test_slow": "no-numerico", "tests.test_fast": -5.0}
        phase1, phase2 = self._rebalance(timings, target=10.0)
        self.assertEqual(phase1, self.PHASE1)
        self.assertEqual(phase2, self.PHASE2)

    def test_default_pinned_modules_live_in_phase1(self) -> None:
        from nexo.test_strategy import PHASE1_PINNED_MODULES, PHASE1_TEST_MODULES

        for module in PHASE1_PINNED_MODULES:
            self.assertIn(module, PHASE1_TEST_MODULES)


if __name__ == "__main__":
    unittest.main()
