from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from nexo.shell_runner import ShellExecutionResult
from nexo.test_runner import (
    FailureClassifier,
    TestFramework,
    TestFrameworkDetector,
    TestOutputParser,
    TestRunner,
)
from nexo.test_runner.models import TestRunResult


class DetectorTests(unittest.TestCase):
    def test_detects_pytest_from_pytest_ini(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
            (root / "tests").mkdir()
            detected = TestFrameworkDetector().detect(root)
            self.assertEqual(detected.framework, TestFramework.PYTEST)
            self.assertIn("pytest", detected.default_command)

    def test_detects_unittest_when_only_tests_dir(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            detected = TestFrameworkDetector().detect(root)
            self.assertEqual(detected.framework, TestFramework.UNITTEST)
            self.assertIn("unittest", detected.default_command)

    def test_detects_jest_from_package_json(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(
                json.dumps({"devDependencies": {"jest": "^29"}, "scripts": {"test": "jest"}}),
                encoding="utf-8",
            )
            detected = TestFrameworkDetector().detect(root)
            self.assertEqual(detected.framework, TestFramework.JEST)

    def test_detects_django(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "manage.py").write_text("# django", encoding="utf-8")
            detected = TestFrameworkDetector().detect(root)
            self.assertEqual(detected.framework, TestFramework.DJANGO)

    def test_unknown_when_no_signal(self) -> None:
        with TemporaryDirectory() as tmp:
            detected = TestFrameworkDetector().detect(Path(tmp))
            self.assertEqual(detected.framework, TestFramework.UNKNOWN)


class ParserTests(unittest.TestCase):
    def test_parses_pytest_summary(self) -> None:
        out = "2 failed, 10 passed, 1 skipped in 3.00s\nFAILED tests/test_a.py::t1\nERROR tests/test_b.py::t2"
        result = TestOutputParser().parse(
            framework=TestFramework.PYTEST, command="pytest", returncode=1, stdout=out, stderr=""
        )
        self.assertEqual(result.passed, 10)
        self.assertEqual(result.failed, 2)
        self.assertIn("tests/test_a.py::t1", result.failed_tests)
        self.assertFalse(result.ok)

    def test_parses_unittest_summary(self) -> None:
        out = "Ran 5 tests in 0.10s\n\nFAILED (failures=1, errors=1)\nFAIL: test_x (mod.Case)\nERROR: test_y (mod.Case)"
        result = TestOutputParser().parse(
            framework=TestFramework.UNITTEST, command="unittest", returncode=1, stdout=out, stderr=""
        )
        self.assertEqual(result.total, 5)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.errors, 1)
        self.assertEqual(result.passed, 3)

    def test_parses_jest_summary(self) -> None:
        out = "Tests:       1 failed, 4 passed, 5 total"
        result = TestOutputParser().parse(
            framework=TestFramework.JEST, command="npm test", returncode=1, stdout=out, stderr=""
        )
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.passed, 4)
        self.assertEqual(result.total, 5)


class FailureClassifierTests(unittest.TestCase):
    @staticmethod
    def _result(failed: tuple[str, ...]) -> TestRunResult:
        return TestRunResult(
            command="pytest",
            returncode=0 if not failed else 1,
            passed=10,
            failed=len(failed),
            errors=0,
            skipped=0,
            total=10 + len(failed),
            failed_tests=failed,
        )

    def test_separates_introduced_from_preexisting(self) -> None:
        baseline = self._result(("t_old",))
        after = self._result(("t_old", "t_new"))
        cls = FailureClassifier().classify(baseline=baseline, after=after)
        self.assertEqual(cls.introduced, ("t_new",))
        self.assertEqual(cls.preexisting, ("t_old",))
        self.assertTrue(cls.has_introduced)

    def test_detects_fixed_tests(self) -> None:
        baseline = self._result(("t_old",))
        after = self._result(())
        cls = FailureClassifier().classify(baseline=baseline, after=after)
        self.assertEqual(cls.fixed, ("t_old",))
        self.assertFalse(cls.has_introduced)

    def test_no_baseline_treats_failures_as_introduced(self) -> None:
        after = self._result(("t1",))
        cls = FailureClassifier().classify(baseline=None, after=after)
        self.assertEqual(cls.introduced, ("t1",))


class TestRunnerOrchestrationTests(unittest.TestCase):
    def test_run_with_baseline_classifies_only_introduced_as_blocking(self) -> None:
        shell = MagicMock()
        shell.project_root = Path(".")
        pending = MagicMock()
        pending.requires_confirmation = False
        shell.prepare_command.return_value = pending
        shell.execute.return_value = ShellExecutionResult(
            command_text="pytest -q",
            stdout="1 failed, 9 passed\nFAILED tests/test_keep.py::old",
            stderr="",
            returncode=1,
        )
        runner = TestRunner(shell)
        runner.detect = MagicMock(  # type: ignore[method-assign]
            return_value=TestFrameworkDetector().detect(Path(".")),
        )
        baseline = TestRunResult(
            command="pytest",
            returncode=1,
            passed=9,
            failed=1,
            errors=0,
            skipped=0,
            total=10,
            failed_tests=("tests/test_keep.py::old",),
        )
        outcome = runner.run_with_baseline(baseline=baseline)
        # The only failure existed in baseline -> not introduced -> not blocking.
        self.assertFalse(outcome.blocking)
        self.assertEqual(outcome.classification.preexisting, ("tests/test_keep.py::old",))

    def test_run_with_baseline_blocks_on_new_failure(self) -> None:
        shell = MagicMock()
        shell.project_root = Path(".")
        pending = MagicMock()
        pending.requires_confirmation = False
        shell.prepare_command.return_value = pending
        shell.execute.return_value = ShellExecutionResult(
            command_text="pytest -q",
            stdout="1 failed, 9 passed\nFAILED tests/test_new.py::broke",
            stderr="",
            returncode=1,
        )
        runner = TestRunner(shell)
        runner.detect = MagicMock(  # type: ignore[method-assign]
            return_value=TestFrameworkDetector().detect(Path(".")),
        )
        baseline = TestRunResult(
            command="pytest",
            returncode=0,
            passed=10,
            failed=0,
            errors=0,
            skipped=0,
            total=10,
            failed_tests=(),
        )
        outcome = runner.run_with_baseline(baseline=baseline)
        self.assertTrue(outcome.blocking)
        self.assertEqual(outcome.classification.introduced, ("tests/test_new.py::broke",))


if __name__ == "__main__":
    unittest.main()
