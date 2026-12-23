from __future__ import annotations

import unittest
from pathlib import Path

from scripts.measure_core_size import measure


class CoreSizeContractTests(unittest.TestCase):
    def test_measurement_excludes_recovered_extras(self) -> None:
        payload = measure(Path(__file__).resolve().parents[1])
        self.assertGreater(payload["files"], 0)
        self.assertGreater(payload["python_lines"], 0)
        self.assertNotIn("legacy-capabilities", str(payload))


if __name__ == "__main__":
    unittest.main()
