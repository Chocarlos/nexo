from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from nexo.code_graph_contracts import ImpactReport, RiskLevel
from nexo.jobs import AgentJob
from nexo.mission_validation import MissionValidationGate
from nexo.patch_record import PatchRecord, PatchRecordStore
from nexo.validation_levels import ValidationLevel


def _job(objective: str, *, affected=(), artifacts=None, kind="patch") -> AgentJob:
    job = AgentJob.create(kind=kind, objective=objective, input_query=objective)
    return job.with_runtime_payload(
        affected_paths=tuple(affected),
        artifacts=artifacts or {},
    )


class MissionValidationGateTests(unittest.TestCase):
    def test_analysis_task_requires_level_0_and_passes(self) -> None:
        gate = MissionValidationGate()
        job = _job("explica como funciona el router", kind="analysis")
        verdict = gate.evaluate(job)
        self.assertEqual(verdict.decision.level, ValidationLevel.LEVEL_0)
        self.assertTrue(verdict.satisfied)

    def test_critical_module_change_requires_level_4(self) -> None:
        gate = MissionValidationGate()
        job = _job(
            "corrige un bug en el patcher",
            affected=("chatbot/patcher.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "sin fallos"},
            },
        )
        verdict = gate.evaluate(job)
        self.assertEqual(verdict.decision.level, ValidationLevel.LEVEL_4)
        # semantic + tests + structural all present -> satisfied
        self.assertTrue(verdict.satisfied, verdict.missing)

    def test_bugfix_blocks_when_tests_missing(self) -> None:
        gate = MissionValidationGate()
        job = _job(
            "arregla la falla en el modulo de inventario",
            affected=("chatbot/inventory.py",),
            artifacts={"post_patch_verification": {"passed": True, "structural": "PASS"}},
        )
        verdict = gate.evaluate(job)
        self.assertEqual(verdict.decision.level, ValidationLevel.LEVEL_2)
        self.assertFalse(verdict.satisfied)
        self.assertIn("tests relevantes en verde (sin fallos introducidos)", verdict.missing)

    def test_preexisting_failures_do_not_block(self) -> None:
        gate = MissionValidationGate()
        job = _job(
            "arregla el bug X",
            affected=("chatbot/inventory.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "test_failure_classification": {
                    "introduced": [],
                    "preexisting": ["tests/test_legacy.py::old"],
                    "summary": "1 preexistente (no atribuible)",
                },
            },
        )
        verdict = gate.evaluate(job)
        self.assertTrue(verdict.satisfied, verdict.missing)

    def test_introduced_failures_block(self) -> None:
        gate = MissionValidationGate()
        job = _job(
            "arregla el bug X",
            affected=("chatbot/inventory.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "test_failure_classification": {
                    "introduced": ["tests/test_new.py::broke"],
                    "summary": "1 introducido",
                },
            },
        )
        verdict = gate.evaluate(job)
        self.assertFalse(verdict.satisfied)

    def test_readonly_job_with_touched_paths_is_not_blocked(self) -> None:
        # Regression: an inspection job lists files in affected_paths but
        # applied no patch. It must not be blocked for missing verification.
        gate = MissionValidationGate()
        job = _job(
            "Read app file",
            kind="inspection",
            affected=("app.py",),
            artifacts={},
        )
        verdict = gate.evaluate(job)
        self.assertTrue(verdict.satisfied, verdict.missing)

    def test_patch_record_evidence_is_collected(self) -> None:
        with TemporaryDirectory() as tmp:
            store = PatchRecordStore.for_data_dir(Path(tmp))
            job = _job(
                "modifica config",
                affected=("chatbot/config.py",),
                artifacts={
                    "post_patch_verification": {"passed": True, "structural": "PASS"},
                    "test_failure_classification": {"introduced": [], "summary": "ok"},
                },
            )
            record = PatchRecord.create(
                mission_id=job.job_id,
                affected_paths=("chatbot/config.py",),
                pre_patch_hash={},
                post_patch_hash={},
                risk_class="FILE_WRITE",
            ).with_validation("PASS")
            store.record(record)
            gate = MissionValidationGate(record_store=store)
            verdict = gate.evaluate(job)
            self.assertIn(record.patch_id, verdict.patch_ids)
            self.assertTrue(verdict.satisfied, verdict.missing)

    def test_impact_report_is_attached_as_non_blocking_evidence(self) -> None:
        class _Graph:
            truncated = False

            def is_ready(self) -> bool:
                return True

            def impact_surface(self, paths):
                self.paths = list(paths)
                return ImpactReport(
                    changed_paths=["chatbot/patcher.py"],
                    direct_dependents=["chatbot/response_cycle_flow.py"],
                    transitive_risk=["chatbot/core.py"],
                    affected_tests=["tests/test_patcher.py"],
                    risk_level=RiskLevel.HIGH,
                    recommendation="revisar superficie de impacto",
                )

        graph = _Graph()
        gate = MissionValidationGate(code_graph=graph)
        job = _job(
            "corrige un bug en el patcher",
            affected=("chatbot/patcher.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "ok"},
            },
        )

        verdict = gate.evaluate(job)

        self.assertTrue(verdict.satisfied, verdict.missing)
        self.assertIsNotNone(verdict.impact)
        assert verdict.impact is not None
        self.assertEqual(verdict.impact["risk_level"], "high")
        self.assertEqual(verdict.impact["direct_dependents_count"], 1)
        self.assertTrue(any("impact=high" in item for item in verdict.evidence))
        self.assertEqual(verdict.to_dict()["impact"], verdict.impact)
        self.assertEqual(graph.paths, ["chatbot/patcher.py"])

    def test_impact_graph_failure_does_not_block_validation(self) -> None:
        class _BoomGraph:
            truncated = False

            def is_ready(self) -> bool:
                return True

            def impact_surface(self, _paths):
                raise RuntimeError("graph unavailable")

        gate = MissionValidationGate(code_graph=_BoomGraph())
        job = _job(
            "corrige un bug en el patcher",
            affected=("chatbot/patcher.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "ok"},
            },
        )

        verdict = gate.evaluate(job)

        self.assertTrue(verdict.satisfied, verdict.missing)
        self.assertIsNone(verdict.impact)


class _StubGraph:
    """Code graph minimo para probar la guardia de impacto (vista C) no bloqueante."""

    def __init__(
        self,
        *,
        ready: bool = True,
        truncated: bool = False,
        level: RiskLevel = RiskLevel.HIGH,
        raises: bool = False,
    ) -> None:
        self._ready = ready
        self.truncated = truncated
        self._level = level
        self._raises = raises

    def is_ready(self) -> bool:
        return self._ready

    def impact_surface(self, paths: list[str]) -> ImpactReport:
        if self._raises:
            raise RuntimeError("graph boom")
        return ImpactReport(
            changed_paths=list(paths),
            direct_dependents=["chatbot/a.py", "chatbot/b.py"],
            transitive_risk=["chatbot/c.py"],
            affected_tests=["tests/test_a.py"],
            risk_level=self._level,
            recommendation="reco de prueba",
        )


class MissionValidationImpactTests(unittest.TestCase):
    """Vista C en el gate: evidencia de impacto sanitizada y NUNCA bloqueante."""

    def _applied_job(self) -> AgentJob:
        return _job(
            "corrige un bug en el patcher",
            affected=("chatbot/patcher.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "ok"},
            },
        )

    def test_impact_attached_when_graph_ready(self) -> None:
        gate = MissionValidationGate(code_graph=_StubGraph(level=RiskLevel.HIGH))
        verdict = gate.evaluate(self._applied_job())
        self.assertIsNotNone(verdict.impact)
        assert verdict.impact is not None
        self.assertEqual(verdict.impact["risk_level"], "high")
        self.assertEqual(verdict.impact["direct_dependents_count"], 2)
        self.assertEqual(verdict.impact["affected_tests_count"], 1)
        self.assertTrue(any("impact=high" in e for e in verdict.evidence), verdict.evidence)
        # Evidencia informativa: el impacto no debe haber tocado `satisfied`.
        self.assertTrue(verdict.satisfied, verdict.missing)
        self.assertEqual(verdict.to_dict()["impact"], verdict.impact)

    def test_critical_impact_never_blocks(self) -> None:
        # CRITICAL es solo evidencia: jamas entra en `missing` ni invalida la mision.
        gate = MissionValidationGate(code_graph=_StubGraph(level=RiskLevel.CRITICAL))
        baseline = MissionValidationGate().evaluate(self._applied_job())
        verdict = gate.evaluate(self._applied_job())
        self.assertEqual(verdict.missing, baseline.missing)
        self.assertTrue(verdict.satisfied, verdict.missing)
        assert verdict.impact is not None
        self.assertEqual(verdict.impact["risk_level"], "critical")

    def test_no_graph_keeps_previous_behavior(self) -> None:
        gate = MissionValidationGate()
        verdict = gate.evaluate(self._applied_job())
        self.assertIsNone(verdict.impact)
        self.assertFalse(any("impact=" in e for e in verdict.evidence), verdict.evidence)

    def test_graph_not_ready_yields_no_impact(self) -> None:
        gate = MissionValidationGate(code_graph=_StubGraph(ready=False))
        self.assertIsNone(gate.evaluate(self._applied_job()).impact)

    def test_truncated_graph_yields_no_impact(self) -> None:
        gate = MissionValidationGate(code_graph=_StubGraph(truncated=True))
        self.assertIsNone(gate.evaluate(self._applied_job()).impact)

    def test_graph_failure_is_swallowed(self) -> None:
        gate = MissionValidationGate(code_graph=_StubGraph(raises=True))
        verdict = gate.evaluate(self._applied_job())
        self.assertIsNone(verdict.impact)
        self.assertTrue(verdict.satisfied, verdict.missing)

    def test_readonly_job_does_not_compute_impact(self) -> None:
        # Sin patch aplicado no se calcula impacto aunque el grafo este listo.
        gate = MissionValidationGate(code_graph=_StubGraph(level=RiskLevel.CRITICAL))
        job = _job("Read app file", kind="inspection", affected=("app.py",), artifacts={})
        verdict = gate.evaluate(job)
        self.assertIsNone(verdict.impact)
        self.assertTrue(verdict.satisfied, verdict.missing)


class ValidationGateRuntimeIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"valgate-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root / "jobs")
        self.gate = MissionValidationGate(record_store=PatchRecordStore.for_data_dir(self.root))
        self.runtime = AgentRuntime(
            job_store=self.store,
            executor=JobExecutor(validation_gate=self.gate),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_gate_is_wired_into_executor(self) -> None:
        self.assertIs(self.runtime.executor.validation_gate, self.gate)


class ValidationGateLspIntegrationTests(unittest.TestCase):
    """Level-4 must degrade safely when no LSP server is installed."""

    def _level4_job(self) -> AgentJob:
        return _job(
            "corrige un bug en el patcher",
            affected=("chatbot/patcher.py",),
            artifacts={
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "ok"},
            },
        )

    def test_level4_passes_when_lsp_unavailable(self) -> None:
        class _NoLsp:
            @staticmethod
            def get_diagnostics(_path):
                return type("Result", (), {"available": False, "payload": (), "fallback_reason": "ausente"})()

        gate = MissionValidationGate(lsp_manager=_NoLsp())
        verdict = gate.evaluate(self._level4_job())
        self.assertEqual(verdict.decision.level, ValidationLevel.LEVEL_4)
        self.assertTrue(verdict.satisfied, verdict.missing)
        self.assertTrue(
            any("lsp=unavailable" in e for e in verdict.evidence),
            verdict.evidence,
        )

    def test_level4_blocks_when_lsp_reports_errors_in_changed_files(self) -> None:
        class _Diag:
            severity = "error"
            path = "chatbot/patcher.py"

        class _Result:
            available = True
            payload = (_Diag(),)
            fallback_reason = ""

        class _Lsp:
            @staticmethod
            def get_diagnostics(_path):
                return _Result()

        gate = MissionValidationGate(lsp_manager=_Lsp())
        verdict = gate.evaluate(self._level4_job())
        self.assertFalse(verdict.satisfied)
        self.assertIn("diagnosticos LSP con errores en archivos modificados", verdict.missing)

    def test_level4_lsp_exception_degrades_not_blocks(self) -> None:
        class _Boom:
            @staticmethod
            def get_diagnostics(_path):
                raise RuntimeError("lsp crashed")

        gate = MissionValidationGate(lsp_manager=_Boom())
        verdict = gate.evaluate(self._level4_job())
        self.assertTrue(verdict.satisfied, verdict.missing)

    def test_level4_uses_typescript_diagnostics_for_changed_react_file(self) -> None:
        calls: list[str] = []

        class _Diag:
            severity = "error"
            path = "desktop/src/App.tsx"

        class _Lsp:
            @staticmethod
            def get_diagnostics(path):
                calls.append(path)
                return type("Result", (), {"available": True, "payload": (_Diag(),), "fallback_reason": ""})()

        gate = MissionValidationGate(lsp_manager=_Lsp())
        job = _job(
            "corrige un bug critico en el renderer",
            affected=("desktop/src/App.tsx",),
            artifacts={
                "risk_hint": "critical",
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "ok"},
            },
        )

        verdict = gate.evaluate(job)

        self.assertEqual(verdict.decision.level, ValidationLevel.LEVEL_4)
        self.assertEqual(calls, ["desktop/src/App.tsx"])
        self.assertFalse(verdict.satisfied)
        self.assertIn("diagnosticos LSP con errores en archivos modificados", verdict.missing)

    def test_level4_runs_typescript_workspace_once_and_keeps_other_fallbacks(self) -> None:
        calls: list[str] = []

        class _Lsp:
            @staticmethod
            def get_diagnostics(path):
                calls.append(path)
                available = not path.endswith(".rs")
                return type("Result", (), {"available": available, "payload": (), "fallback_reason": "ausente"})()

        gate = MissionValidationGate(lsp_manager=_Lsp())
        job = _job(
            "corrige un bug critico multilenguaje",
            affected=("web/a.ts", "web/b.jsx", "native/lib.rs"),
            artifacts={
                "risk_hint": "critical",
                "post_patch_verification": {"passed": True, "structural": "PASS"},
                "completion_evaluation": {"status": "COMPLETE"},
                "test_failure_classification": {"introduced": [], "summary": "ok"},
            },
        )

        verdict = gate.evaluate(job)

        self.assertTrue(verdict.satisfied, verdict.missing)
        self.assertEqual(calls, ["web/a.ts", "native/lib.rs"])
        self.assertTrue(any("1 ruta(s) con fallback" in item for item in verdict.evidence))


if __name__ == "__main__":
    unittest.main()
