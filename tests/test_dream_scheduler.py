from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from nexo.dream_scheduler import DreamScheduler


class DreamSchedulerTests(unittest.TestCase):
    def test_scheduler_triggers_on_turn_interval(self) -> None:
        scheduler = DreamScheduler(turn_interval=5, interval_seconds=3600, min_turns_before_idle=2)

        status = scheduler.evaluate(turn_count=8, last_dream_turn=3, last_dream_at="")

        self.assertTrue(status.due)
        self.assertIn("intervalo de turnos cumplido", status.reasons)

    def test_scheduler_triggers_on_idle_interval(self) -> None:
        scheduler = DreamScheduler(turn_interval=10, interval_seconds=60, min_turns_before_idle=2)
        last_dream_at = (datetime.now() - timedelta(seconds=90)).isoformat(timespec="seconds")

        status = scheduler.evaluate(turn_count=4, last_dream_turn=1, last_dream_at=last_dream_at)

        self.assertTrue(status.due)
        self.assertIn("intervalo autonomo cumplido", status.reasons)


if __name__ == "__main__":
    unittest.main()
