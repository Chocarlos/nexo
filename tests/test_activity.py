from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.activity import ActivityLogger


class TestActivityLogger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.log_file = Path(self.tmp) / "sub" / "activity.log"
        self.logger = ActivityLogger(log_file=self.log_file)

    def _lines(self) -> list[str]:
        return self.log_file.read_text(encoding="utf-8").splitlines()

    def test_creates_parent_directory(self) -> None:
        self.assertTrue(self.log_file.parent.exists())

    def test_info_writes_info_level(self) -> None:
        self.logger.info("hello info")
        line = self._lines()[-1]
        self.assertIn("INFO", line)
        self.assertIn("hello info", line)

    def test_warning_writes_warn_level(self) -> None:
        self.logger.warning("caution")
        line = self._lines()[-1]
        self.assertIn("WARN", line)
        self.assertIn("caution", line)

    def test_error_writes_error_level(self) -> None:
        self.logger.error("boom")
        line = self._lines()[-1]
        self.assertIn("ERROR", line)
        self.assertIn("boom", line)

    def test_command_writes_command_level(self) -> None:
        self.logger.command("git status")
        line = self._lines()[-1]
        self.assertIn("COMMAND", line)
        self.assertIn("git status", line)

    def test_progress_writes_progress_level(self) -> None:
        self.logger.progress("loading files")
        line = self._lines()[-1]
        self.assertIn("PROGRESS", line)
        self.assertIn("loading files", line)

    def test_progress_calls_listener(self) -> None:
        received: list[str] = []
        logger = ActivityLogger(log_file=self.log_file, progress_listener=received.append)
        logger.progress("step 1")
        self.assertEqual(received, ["step 1"])

    def test_progress_listener_exception_is_swallowed(self) -> None:
        def bad_listener(msg: str) -> None:
            raise RuntimeError("listener crash")

        logger = ActivityLogger(log_file=self.log_file, progress_listener=bad_listener)
        logger.progress("step 2")
        lines = self._lines()
        self.assertTrue(any("Fallo el progress_listener" in l for l in lines))

    def test_multiple_writes_append_to_file(self) -> None:
        self.logger.info("first")
        self.logger.info("second")
        lines = self._lines()
        self.assertEqual(len(lines), 2)
        self.assertIn("first", lines[0])
        self.assertIn("second", lines[1])

    def test_log_includes_timestamp(self) -> None:
        self.logger.info("ts test")
        line = self._lines()[-1]
        self.assertTrue(line.startswith("[20"))

    def test_no_listener_progress_still_writes_to_file(self) -> None:
        self.logger.progress("silent progress")
        self.assertIn("PROGRESS", self._lines()[-1])


if __name__ == "__main__":
    unittest.main()
