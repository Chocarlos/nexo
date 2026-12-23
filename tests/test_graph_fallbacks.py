"""Sprint 4: matriz de fallback del graph layer (degradacion con gracia).

El grafo es un acelerador y un guardia, nunca un bloqueante: sin networkx, sin grafo
construido, o con build abortado, todo sigue funcionando vía BFS/risk-policy.
"""

from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nexo.app_factory import _make_graph_dirty_tracker
from nexo.code_graph import DictGraphBackend, build_code_graph, select_graph_backend
from nexo.code_graph_contracts import GraphConfig, RiskLevel


class TestFallbackMatrix(unittest.TestCase):
    def test_without_networkx_uses_dict_backend(self) -> None:
        with patch.dict(sys.modules, {"networkx": None}):
            cls, reason = select_graph_backend(GraphConfig(backend_pref="networkx"))
        self.assertIs(cls, DictGraphBackend)
        self.assertIn("networkx", reason.lower())

    def test_unbuilt_graph_degrades_all_queries(self) -> None:
        graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        assert graph is not None
        self.assertFalse(graph.is_ready())
        self.assertEqual(graph.get_dependencies(["x.py"]), [])
        self.assertEqual(graph.get_dependents(["x.py"]), [])
        self.assertEqual(graph.get_call_chain("x.py::f"), [])
        self.assertEqual(graph.export_subgraph("x.py"), ([], []))
        self.assertEqual(graph.impact_surface(["x.py"]).risk_level, RiskLevel.LOW)
        graph.update_file("x.py")  # no-op, no debe lanzar

    def test_disabled_graph_returns_none(self) -> None:
        self.assertIsNone(build_code_graph(GraphConfig(enabled=False)))

    def test_autobuild_off_does_not_start_thread(self) -> None:
        # Sin inventory y con autobuild off, ensure_build_started no hace nada.
        with patch.dict("os.environ", {"NEXO_GRAPH_AUTOBUILD": "0"}, clear=False):
            graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        assert graph is not None
        graph.ensure_build_started()
        self.assertFalse(graph.is_ready())

    def test_dirty_tracker_handler_is_safe_on_unbuilt_graph(self) -> None:
        graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        assert graph is not None
        handler = _make_graph_dirty_tracker(graph)
        # Evento con payload valido e invalido: nunca debe lanzar.
        handler(SimpleNamespace(payload={"applied_paths": ["chatbot/x.py"]}))
        handler(SimpleNamespace(payload={}))
        handler(SimpleNamespace(payload="no-soy-dict"))
        self.assertFalse(graph.is_ready())


if __name__ == "__main__":
    unittest.main()
