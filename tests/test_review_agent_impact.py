"""Sprint 3: el ReviewAgent refleja el ImpactReport en su evaluacion.

Un impacto alto/critico baja el score (mas escrutinio) y aporta una nota; un impacto
LOW o ausente no cambia nada (drop-in).
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from nexo.code_graph_contracts import ImpactReport, RiskLevel
from nexo.review_agent import ReviewAgent


def _report(level: RiskLevel) -> ImpactReport:
    return ImpactReport(
        changed_paths=["chatbot/x.py"],
        direct_dependents=["chatbot/a.py", "chatbot/b.py"],
        transitive_risk=[],
        affected_tests=["tests/test_x.py"],
        risk_level=level,
        recommendation="reco",
    )


_VALIDATION = SimpleNamespace(requires_revision=False, issues=(), guidance=())


def _score(impact: ImpactReport | None) -> int:
    return ReviewAgent._score(
        validation=_VALIDATION,  # type: ignore[arg-type]
        patch=None,
        response="x" * 250,
        effective_mode="programacion",
        route_reason="general",
        impact_report=impact,
    )


class TestReviewAgentImpact(unittest.TestCase):
    def test_critical_lowers_score_more_than_high(self) -> None:
        baseline = _score(None)
        high = _score(_report(RiskLevel.HIGH))
        critical = _score(_report(RiskLevel.CRITICAL))
        self.assertLess(high, baseline)
        self.assertLess(critical, high)

    def test_low_impact_does_not_change_score(self) -> None:
        self.assertEqual(_score(_report(RiskLevel.LOW)), _score(None))

    def test_impact_notes_present_for_high_absent_for_low(self) -> None:
        self.assertTrue(ReviewAgent._impact_notes(_report(RiskLevel.HIGH)))
        self.assertEqual(ReviewAgent._impact_notes(_report(RiskLevel.LOW)), ())
        self.assertEqual(ReviewAgent._impact_notes(None), ())

    def test_evaluate_reflects_impact_in_notes(self) -> None:
        agent = ReviewAgent(validator=SimpleNamespace())  # type: ignore[arg-type]
        decision = agent.evaluate(
            user_input="cambia x",
            response="hecho",
            effective_mode="programacion",
            route_reason="general",
            retrieval_paths=(),
            pending_patch=None,
            validation=_VALIDATION,  # type: ignore[arg-type]
            impact_report=_report(RiskLevel.CRITICAL),
        )
        self.assertTrue(any("impacto estructural" in note.lower() for note in decision.notes))


if __name__ == "__main__":
    unittest.main()
