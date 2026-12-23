from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from nexo.shell_runner import SafeShellRunner
from nexo.test_runner.detector import TestFrameworkDetector
from nexo.test_runner.failure_classifier import FailureClassifier
from nexo.test_runner.models import (
    DetectedFramework,
    FailureClassification,
    TestFramework,
    TestRunResult,
)
from nexo.test_runner.parser import TestOutputParser


@dataclass(frozen=True)
class TestRunOutcome:
    __test__ = False  # not a pytest test class

    detected: DetectedFramework
    baseline: TestRunResult | None
    after: TestRunResult
    classification: FailureClassification
    requires_approval: bool = False
    skipped: bool = False
    skip_reason: str = ""

    @property
    def blocking(self) -> bool:
        """True only when the change introduced new failures."""
        if self.skipped:
            return False
        return self.classification.has_introduced

    def to_dict(self) -> dict[str, object]:
        return {
            "detected": self.detected.to_dict(),
            "baseline": self.baseline.to_dict() if self.baseline else None,
            "after": self.after.to_dict(),
            "classification": self.classification.to_dict(),
            "requires_approval": self.requires_approval,
            "skipped": self.skipped,
            "skip_reason": self.skip_reason,
            "blocking": self.blocking,
        }


class TestRunner:
    """First-class test runner: detect -> run -> parse -> classify.

    Built on top of SafeShellRunner so policy/sandbox rules still apply. A
    baseline run (before the patch) lets the classifier separate pre-existing
    failures from those the mission introduced.
    """

    __test__ = False  # not a pytest test class

    def __init__(self, shell_runner: SafeShellRunner) -> None:
        self.shell_runner = shell_runner
        self.detector = TestFrameworkDetector()
        self.parser = TestOutputParser()
        self.classifier = FailureClassifier()

    def detect(self, project_root: Path | None = None) -> DetectedFramework:
        root = project_root or self.shell_runner.project_root
        return self.detector.detect(Path(root))

    def run_suite(
        self,
        *,
        detected: DetectedFramework | None = None,
        focus_target: str = "",
    ) -> TestRunResult | None:
        detected = detected or self.detect()
        if detected.framework == TestFramework.UNKNOWN or not detected.default_command:
            return None
        if focus_target and detected.focused_command_template:
            argv = [part.replace("{target}", focus_target) for part in detected.focused_command_template]
        else:
            argv = list(detected.default_command)
        command_text = " ".join(argv)
        pending = self.shell_runner.prepare_command(command_text)
        if pending.requires_confirmation:
            return TestRunResult(
                command=command_text,
                returncode=-1,
                passed=0,
                failed=0,
                errors=0,
                skipped=0,
                total=0,
                failed_tests=(),
                raw_excerpt="ejecucion de tests requiere aprobacion segun policy",
                parse_ok=False,
            )
        result = self.shell_runner.execute(pending)
        return self.parser.parse(
            framework=detected.framework,
            command=result.command_text,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    def run_with_baseline(
        self,
        *,
        baseline: TestRunResult | None,
        focus_target: str = "",
    ) -> TestRunOutcome:
        detected = self.detect()
        if detected.framework == TestFramework.UNKNOWN or not detected.default_command:
            empty = TestRunResult(
                command="",
                returncode=0,
                passed=0,
                failed=0,
                errors=0,
                skipped=0,
                total=0,
                failed_tests=(),
                parse_ok=False,
            )
            return TestRunOutcome(
                detected=detected,
                baseline=baseline,
                after=empty,
                classification=FailureClassification(summary="sin framework de tests local"),
                skipped=True,
                skip_reason="no se detecto framework de tests",
            )
        after = self.run_suite(detected=detected, focus_target=focus_target)
        assert after is not None
        if after.returncode == -1 and not after.parse_ok:
            return TestRunOutcome(
                detected=detected,
                baseline=baseline,
                after=after,
                classification=FailureClassification(summary="ejecucion bloqueada por policy"),
                requires_approval=True,
            )
        classification = self.classifier.classify(baseline=baseline, after=after)
        return TestRunOutcome(
            detected=detected,
            baseline=baseline,
            after=after,
            classification=classification,
        )
