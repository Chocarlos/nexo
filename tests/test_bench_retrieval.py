"""P2-B: el benchmark de retrieval grafo-vs-lexico corre local y es honesto."""

from __future__ import annotations

import json
import unittest

from benchmarks.bench_retrieval import (
    _ground_truth_importers,
    _nexo_py_files,
    _recommendation,
    _to_markdown,
    main,
    run_benchmark,
)


class BenchRetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Una sola construccion del grafo real (cara); se reutiliza en los asserts.
        cls.report = run_benchmark()

    def test_report_shape_and_serializable(self) -> None:
        self.assertEqual(self.report["schema"], "nexo.bench_retrieval/1.1")
        self.assertTrue(self.report["dependency_queries"])
        self.assertIn("recommendation", self.report)
        self.assertIn("impact_query", self.report)
        json.dumps(self.report)  # no debe lanzar

    def test_graph_at_least_as_precise_as_lexical(self) -> None:
        summary = self.report["summary"]
        # La afirmacion central de la auditoria: el grafo NO es peor en precision
        # que el baseline lexico para consultas de dependencia (esperado: bastante mejor).
        self.assertGreaterEqual(summary["graph_precision_avg"], summary["lexical_precision_avg"])
        self.assertGreater(summary["graph_recall_avg"], 0.0)

    def test_impact_view_surfaces_tests(self) -> None:
        impact = self.report["impact_query"]
        # Vista C: cambiar jobs.py debe tocar dependientes y tests (riesgo no LOW).
        self.assertGreater(impact["direct_dependents"], 0)
        self.assertGreaterEqual(impact["affected_tests"], 0)

    def test_no_provider_dependency(self) -> None:
        # El reporte no contiene metricas de tokens/latencia de modelo (es 100% local).
        self.assertNotIn("tokens", self.report["summary"])

    def test_ground_truth_is_ast_exact_not_regex(self) -> None:
        files = [p for p in _nexo_py_files() if p.name == "library.py" and "handlers" in str(p)]
        # Regresion del bug #0053: el patron regex cruzaba lineas y contaba
        # library.py como importador de risk_policy solo por una variable
        # homonima (`risk_policy = getattr(...)`). Con AST no debe contar.
        self.assertEqual(_ground_truth_importers("nexo/risk_policy.py", files), set())

    def test_recommendation_logic_is_evidence_based(self) -> None:
        graph_wins = _recommendation(graph_p=1.0, graph_r=1.0, lex_p=0.4, lex_r=1.0)
        self.assertIn("grafo gana", graph_wins.lower())
        lexical_wins = _recommendation(graph_p=0.3, graph_r=0.8, lex_p=0.6, lex_r=0.9)
        self.assertIn("off", lexical_wins.lower())

    def test_markdown_render(self) -> None:
        md = _to_markdown(self.report)
        self.assertIn("Benchmark de retrieval", md)
        self.assertIn("Recomendacion", md)


class BenchRetrievalMainTests(unittest.TestCase):
    def test_main_exits_zero(self) -> None:
        self.assertEqual(main([]), 0)


if __name__ == "__main__":
    unittest.main()
