from __future__ import annotations

import re

from nexo.test_runner.models import TestFramework, TestRunResult

_PYTEST_SUMMARY_RE = re.compile(
    r"(?:(\d+) failed)?,?\s*(?:(\d+) passed)?,?\s*(?:(\d+) skipped)?,?\s*(?:(\d+) error[s]?)?",
)
_PYTEST_FAILED_LINE_RE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)
_UNITTEST_RESULT_RE = re.compile(r"^(FAILED|OK)(?:\s*\((.*)\))?", re.MULTILINE)
_UNITTEST_COUNT_RE = re.compile(r"Ran (\d+) test")
_UNITTEST_FAIL_RE = re.compile(r"^(?:FAIL|ERROR):\s+(\S+)", re.MULTILINE)
_JEST_RE = re.compile(r"Tests:\s+(?:(\d+) failed,\s*)?(?:(\d+) passed,\s*)?(\d+) total")


class TestOutputParser:
    def parse(
        self,
        *,
        framework: TestFramework,
        command: str,
        returncode: int,
        stdout: str,
        stderr: str,
    ) -> TestRunResult:
        combined = f"{stdout}\n{stderr}"
        if framework == TestFramework.PYTEST:
            return self._parse_pytest(command, returncode, combined)
        if framework in {TestFramework.UNITTEST, TestFramework.DJANGO}:
            return self._parse_unittest(command, returncode, combined)
        if framework in {TestFramework.JEST, TestFramework.VITEST, TestFramework.ANGULAR}:
            return self._parse_jest(command, returncode, combined)
        return self._fallback(command, returncode, combined)

    def _parse_pytest(self, command: str, returncode: int, text: str) -> TestRunResult:
        failed = passed = skipped = errors = 0
        for line in reversed(text.splitlines()):
            if "passed" in line or "failed" in line or "error" in line:
                f = re.search(r"(\d+) failed", line)
                p = re.search(r"(\d+) passed", line)
                s = re.search(r"(\d+) skipped", line)
                e = re.search(r"(\d+) error", line)
                if f or p or s or e:
                    failed = int(f.group(1)) if f else 0
                    passed = int(p.group(1)) if p else 0
                    skipped = int(s.group(1)) if s else 0
                    errors = int(e.group(1)) if e else 0
                    break
        failed_tests = tuple(dict.fromkeys(_PYTEST_FAILED_LINE_RE.findall(text)))
        total = passed + failed + errors + skipped
        return TestRunResult(
            command=command,
            returncode=returncode,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            failed_tests=failed_tests,
            raw_excerpt=text[-2000:],
            parse_ok=total > 0 or returncode == 0,
        )

    def _parse_unittest(self, command: str, returncode: int, text: str) -> TestRunResult:
        ran_match = _UNITTEST_COUNT_RE.search(text)
        total = int(ran_match.group(1)) if ran_match else 0
        failed_tests = tuple(dict.fromkeys(_UNITTEST_FAIL_RE.findall(text)))
        failures = errors = 0
        detail = _UNITTEST_RESULT_RE.search(text)
        if detail and detail.group(2):
            for part in detail.group(2).split(","):
                part = part.strip()
                if part.startswith("failures="):
                    failures = int(part.split("=")[1])
                elif part.startswith("errors="):
                    errors = int(part.split("=")[1])
        passed = max(0, total - failures - errors)
        return TestRunResult(
            command=command,
            returncode=returncode,
            passed=passed,
            failed=failures,
            errors=errors,
            skipped=0,
            total=total,
            failed_tests=failed_tests,
            raw_excerpt=text[-2000:],
            parse_ok=total > 0 or "OK" in text,
        )

    def _parse_jest(self, command: str, returncode: int, text: str) -> TestRunResult:
        match = _JEST_RE.search(text)
        if not match:
            return self._fallback(command, returncode, text)
        failed = int(match.group(1)) if match.group(1) else 0
        passed = int(match.group(2)) if match.group(2) else 0
        total = int(match.group(3)) if match.group(3) else passed + failed
        failed_tests = tuple(dict.fromkeys(re.findall(r"●\s+(.+)", text)))
        return TestRunResult(
            command=command,
            returncode=returncode,
            passed=passed,
            failed=failed,
            errors=0,
            skipped=max(0, total - passed - failed),
            total=total,
            failed_tests=failed_tests,
            raw_excerpt=text[-2000:],
            parse_ok=True,
        )

    @staticmethod
    def _fallback(command: str, returncode: int, text: str) -> TestRunResult:
        return TestRunResult(
            command=command,
            returncode=returncode,
            passed=0,
            failed=0 if returncode == 0 else 1,
            errors=0,
            skipped=0,
            total=0,
            failed_tests=(),
            raw_excerpt=text[-2000:],
            parse_ok=False,
        )
