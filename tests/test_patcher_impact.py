"""Sprint 3: el code graph eleva patches de impacto CRITICAL al flujo de aprobacion.

No inventa bloqueo nuevo: sube la politica de confirmacion existente (awaiting_approval)
y nunca rebaja una mas estricta. Sin grafo listo no cambia nada.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from nexo.code_graph_contracts import ImpactReport, RiskLevel
from nexo.patcher import RepoPatcher
from nexo.risk_policy import RiskClass, RiskDecision


class _StubGraph:
    def __init__(self, level: RiskLevel) -> None:
        self._level = level
        self.truncated = False

    def is_ready(self) -> bool:
        return True

    def impact_surface(self, paths: list[str]) -> ImpactReport:
        return ImpactReport(
            changed_paths=list(paths),
            direct_dependents=["chatbot/a.py", "chatbot/b.py"],
            transitive_risk=[],
            affected_tests=[],
            risk_level=self._level,
            recommendation="reco de prueba",
        )


def _patch() -> object:
    return SimpleNamespace(changes=[SimpleNamespace(path="chatbot/x.py")])


def _decision(policy: str) -> RiskDecision:
    return RiskDecision(risk_class=RiskClass.FILE_WRITE, confirmation_policy=policy, confirmation_token="")


class TestPatcherImpactEscalation(unittest.TestCase):
    def _patcher(self, graph: object) -> RepoPatcher:
        patcher = RepoPatcher.__new__(RepoPatcher)
        patcher.code_graph = graph  # type: ignore[assignment]
        return patcher

    def test_critical_elevates_to_confirm_strict(self) -> None:
        # confirm_strict (no confirm) es lo unico que fuerza awaiting_approval en todas
        # las rutas (_safe_auto_patch_allowed + RepairLoop).
        patcher = self._patcher(_StubGraph(RiskLevel.CRITICAL))
        out = patcher._elevate_for_impact(_decision("auto_approve"), _patch())  # type: ignore[arg-type]
        self.assertEqual(out.confirmation_policy, "confirm_strict")
        self.assertTrue(out.confirmation_token)  # token no vacio para el flujo estricto
        self.assertIn("critico", out.reason.lower())

    def test_critical_elevates_plain_confirm_to_strict(self) -> None:
        # 'confirm' a secas se auto-aplicaria -> debe subir a confirm_strict.
        patcher = self._patcher(_StubGraph(RiskLevel.CRITICAL))
        out = patcher._elevate_for_impact(_decision("confirm"), _patch())  # type: ignore[arg-type]
        self.assertEqual(out.confirmation_policy, "confirm_strict")

    def test_non_critical_does_not_change(self) -> None:
        patcher = self._patcher(_StubGraph(RiskLevel.HIGH))
        out = patcher._elevate_for_impact(_decision("auto_approve"), _patch())  # type: ignore[arg-type]
        self.assertEqual(out.confirmation_policy, "auto_approve")

    def test_no_graph_no_change(self) -> None:
        patcher = self._patcher(None)
        out = patcher._elevate_for_impact(_decision("auto_approve"), _patch())  # type: ignore[arg-type]
        self.assertEqual(out.confirmation_policy, "auto_approve")

    def test_does_not_downgrade_stricter_policy(self) -> None:
        # 'deny' es mas estricta que 'confirm': el impacto CRITICAL no debe rebajarla.
        patcher = self._patcher(_StubGraph(RiskLevel.CRITICAL))
        out = patcher._elevate_for_impact(_decision("deny"), _patch())  # type: ignore[arg-type]
        self.assertEqual(out.confirmation_policy, "deny")

    def test_impact_for_returns_none_without_ready_graph(self) -> None:
        patcher = self._patcher(None)
        self.assertIsNone(patcher.impact_for(_patch()))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
