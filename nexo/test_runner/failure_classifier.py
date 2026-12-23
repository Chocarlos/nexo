from __future__ import annotations

from nexo.test_runner.models import FailureClassification, TestRunResult


class FailureClassifier:
    """Separates failures introduced by a change from pre-existing ones.

    Contract rule: pre-existing failures must never be hidden, nor blamed on
    the mission. They are reported separately so the validator only blocks on
    failures the patch actually introduced.
    """

    def classify(
        self,
        *,
        baseline: TestRunResult | None,
        after: TestRunResult,
    ) -> FailureClassification:
        after_failed = set(after.failed_tests)

        if baseline is None:
            # No baseline available: be conservative. If the parser could not
            # name tests, treat any failure as introduced (safer to block).
            if after.ok:
                return FailureClassification(summary="sin baseline; post-patch verde")
            if not after_failed:
                return FailureClassification(
                    introduced=("<suite>",) if not after.ok else (),
                    summary="sin baseline y suite roja: tratado como introducido",
                )
            return FailureClassification(
                introduced=tuple(sorted(after_failed)),
                summary=f"sin baseline; {len(after_failed)} fallo(s) tratados como introducidos",
            )

        baseline_failed = set(baseline.failed_tests)
        introduced = sorted(after_failed - baseline_failed)
        preexisting = sorted(after_failed & baseline_failed)
        fixed = sorted(baseline_failed - after_failed)

        parts: list[str] = []
        if introduced:
            parts.append(f"{len(introduced)} introducido(s)")
        if preexisting:
            parts.append(f"{len(preexisting)} preexistente(s) (no atribuibles a la mision)")
        if fixed:
            parts.append(f"{len(fixed)} reparado(s)")
        if not parts:
            parts.append("sin fallos tras el cambio")

        return FailureClassification(
            introduced=tuple(introduced),
            preexisting=tuple(preexisting),
            fixed=tuple(fixed),
            summary="; ".join(parts),
        )
