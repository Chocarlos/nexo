"""Pruebas de diagnose_test_output: salida REAL de tests -> diagnostico estructurado (P0-A)."""

from __future__ import annotations

import unittest

from nexo.test_diagnosis import diagnose_test_output
from nexo.test_runner.models import TestFramework

PYTEST_ASSERTION = """============================= test session starts =============================
collected 1 item

tests/test_calc.py F                                                     [100%]

================================== FAILURES ===================================
________________________________ test_add _____________________________________

    def test_add():
        result = add(2, 2)
>       assert result == 5
E       assert 4 == 5

tests/test_calc.py:8: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_calc.py::test_add - assert 4 == 5
============================== 1 failed in 0.03s ===============================
"""

PYTEST_IMPORT_ERROR = """============================= test session starts =============================
collected 0 items / 1 error

==================================== ERRORS ===================================
_______________________ ERROR collecting tests/test_x.py ______________________
ImportError while importing test module 'tests/test_x.py'.
tests/test_x.py:3: in <module>
    from app.missing import thing
E   ModuleNotFoundError: No module named 'app.missing'
=========================== short test summary info ===========================
ERROR tests/test_x.py
=============================== 1 error in 0.10s ===============================
"""

PYTEST_MULTI = """================================== FAILURES ===================================
________________________________ test_one _____________________________________

>       assert compute(1) == 2
E       assert 1 == 2

tests/test_multi.py:5: AssertionError
________________________________ test_two _____________________________________

    def test_two():
>       data["missing"]
E       KeyError: 'missing'

tests/test_multi.py:11: KeyError
=========================== short test summary info ===========================
FAILED tests/test_multi.py::test_one - assert 1 == 2
FAILED tests/test_multi.py::test_two - KeyError: 'missing'
============================== 2 failed in 0.05s ===============================
"""

UNITTEST_FAIL = """test_add (tests.test_calc.CalcTests) ... FAIL

======================================================================
FAIL: test_add (tests.test_calc.CalcTests)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_calc.py", line 12, in test_add
    self.assertEqual(add(2, 2), 5)
AssertionError: 4 != 5

----------------------------------------------------------------------
Ran 1 test in 0.001s

FAILED (failures=1)
"""

PYTEST_PASS = """============================= test session starts =============================
collected 3 items

tests/test_calc.py ...                                                   [100%]

============================== 3 passed in 0.02s ==============================
"""


class DiagnoseTestOutputTests(unittest.TestCase):
    def test_pytest_assertion_failure(self) -> None:
        report = diagnose_test_output(stdout=PYTEST_ASSERTION, stderr="", command="pytest", returncode=1)
        self.assertEqual(report.outcome, "fail")
        self.assertEqual(report.failed, 1)
        self.assertEqual(len(report.failures), 1)
        diag = report.failures[0]
        self.assertEqual(diag.error_type, "AssertionError")
        self.assertEqual(diag.probable_file, "tests/test_calc.py")
        self.assertEqual(diag.probable_line, 8)
        self.assertIn("4 == 5", diag.message)
        self.assertIn("esperado", diag.root_cause_hypothesis)

    def test_pytest_module_not_found(self) -> None:
        report = diagnose_test_output(stdout=PYTEST_IMPORT_ERROR, stderr="", command="pytest", returncode=2)
        self.assertEqual(report.outcome, "fail")
        self.assertTrue(report.failures)
        types = {d.error_type for d in report.failures}
        self.assertIn("ModuleNotFoundError", types)
        diag = next(d for d in report.failures if d.error_type == "ModuleNotFoundError")
        self.assertIn("import", diag.root_cause_hypothesis.lower())
        self.assertEqual(diag.probable_file, "tests/test_x.py")

    def test_pytest_multiple_failures_split_per_test(self) -> None:
        report = diagnose_test_output(stdout=PYTEST_MULTI, stderr="", command="pytest", returncode=1)
        self.assertEqual(report.failed, 2)
        self.assertEqual(len(report.failures), 2)
        by_test = {d.test_id: d for d in report.failures}
        self.assertIn("test_one", by_test)
        self.assertIn("test_two", by_test)
        self.assertEqual(by_test["test_two"].error_type, "KeyError")
        self.assertEqual(by_test["test_two"].probable_line, 11)

    def test_unittest_failure(self) -> None:
        report = diagnose_test_output(
            stdout=UNITTEST_FAIL,
            stderr="",
            command="python -m unittest",
            returncode=1,
            framework=TestFramework.UNITTEST,
        )
        self.assertEqual(report.outcome, "fail")
        self.assertTrue(report.failures)
        diag = report.failures[0]
        self.assertEqual(diag.error_type, "AssertionError")
        self.assertEqual(diag.probable_file, "tests/test_calc.py")
        self.assertEqual(diag.probable_line, 12)

    def test_passing_run_has_no_failures(self) -> None:
        report = diagnose_test_output(stdout=PYTEST_PASS, stderr="", command="pytest", returncode=0)
        self.assertEqual(report.outcome, "pass")
        self.assertEqual(report.failures, ())
        self.assertIn("OK", report.render())

    def test_unparseable_nonzero_returncode_is_fail(self) -> None:
        report = diagnose_test_output(stdout="", stderr="boom", command="pytest", returncode=1)
        self.assertEqual(report.outcome, "fail")
        # No confabula exito: render deja claro que fallo.
        self.assertIn("fail", report.render().lower())

    def test_render_is_bounded(self) -> None:
        report = diagnose_test_output(stdout=PYTEST_MULTI, stderr="", command="pytest", returncode=1)
        self.assertLessEqual(len(report.render(max_chars=120)), 120)

    def test_report_is_json_serializable(self) -> None:
        import json

        report = diagnose_test_output(stdout=PYTEST_ASSERTION, stderr="", command="pytest", returncode=1)
        json.dumps(report.to_dict())


if __name__ == "__main__":
    unittest.main()
