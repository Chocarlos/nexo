from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class TestFramework(str, Enum):
    __test__ = False  # not a pytest test class

    PYTEST = "pytest"
    UNITTEST = "unittest"
    JEST = "jest"
    VITEST = "vitest"
    ANGULAR = "angular"
    DJANGO = "django"
    UNKNOWN = "unknown"


class FailureKind(str, Enum):
    INTRODUCED = "introduced"  # failing now, was passing/absent before
    PREEXISTING = "preexisting"  # failing now and before -> not our fault
    FIXED = "fixed"  # was failing before, passing now
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class DetectedFramework:
    framework: TestFramework
    default_command: tuple[str, ...]
    focused_command_template: tuple[str, ...]
    tests_dir: str
    confidence: float
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "framework": self.framework.value,
            "default_command": list(self.default_command),
            "focused_command_template": list(self.focused_command_template),
            "tests_dir": self.tests_dir,
            "confidence": self.confidence,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class TestCaseResult:
    __test__ = False  # not a pytest test class

    name: str
    outcome: str  # passed | failed | error | skipped

    @property
    def is_failure(self) -> bool:
        return self.outcome in {"failed", "error"}


@dataclass(frozen=True)
class TestRunResult:
    __test__ = False  # not a pytest test class

    command: str
    returncode: int
    passed: int
    failed: int
    errors: int
    skipped: int
    total: int
    failed_tests: tuple[str, ...]
    raw_excerpt: str = ""
    parse_ok: bool = True

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and self.failed == 0 and self.errors == 0

    def to_dict(self) -> dict[str, object]:
        return {
            "command": self.command,
            "returncode": self.returncode,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "total": self.total,
            "failed_tests": list(self.failed_tests),
            "ok": self.ok,
            "parse_ok": self.parse_ok,
        }


@dataclass(frozen=True)
class FailureClassification:
    introduced: tuple[str, ...] = ()
    preexisting: tuple[str, ...] = ()
    fixed: tuple[str, ...] = ()
    summary: str = ""

    @property
    def has_introduced(self) -> bool:
        return bool(self.introduced)

    def to_dict(self) -> dict[str, object]:
        return {
            "introduced": list(self.introduced),
            "preexisting": list(self.preexisting),
            "fixed": list(self.fixed),
            "has_introduced": self.has_introduced,
            "summary": self.summary,
        }
