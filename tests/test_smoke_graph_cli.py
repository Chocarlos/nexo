from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from nexo.code_graph_contracts import EdgeKind, GraphEdge, GraphNode, ImpactReport, NodeKind, RiskLevel
from scripts import smoke_graph


class _FakeGraph:
    def __init__(self) -> None:
        self.updated: list[str] = []

    def stats(self) -> dict[str, object]:
        return {"ready": True, "node_count": 2}

    def save(self) -> str:
        return "graph.json"

    def get_dependents(self, paths: list[str], depth: int = 1) -> list[str]:
        return [f"dependent-of:{paths[0]}:{depth}"]

    def impact_surface(self, paths: list[str]) -> ImpactReport:
        return ImpactReport(
            changed_paths=paths,
            direct_dependents=["chatbot/pipeline.py"],
            transitive_risk=[],
            affected_tests=["tests/test_pipeline_with_graph.py"],
            risk_level=RiskLevel.MEDIUM,
            recommendation="impact ok",
        )

    def export_subgraph(self, root: str, max_nodes: int | None = None) -> tuple[list[GraphNode], list[GraphEdge]]:
        del max_nodes
        node = GraphNode(id=root, kind=NodeKind.MODULE, path=root, name=root)
        return [node], [GraphEdge(src=root, dst=root, kind=EdgeKind.IMPORTS)]

    def update_files(self, paths: list[str]) -> None:
        self.updated.extend(paths)


class SmokeGraphCliTests(unittest.TestCase):
    def _run(self, *args: str) -> tuple[int, str, _FakeGraph]:
        graph = _FakeGraph()
        with patch.object(smoke_graph, "build_graph_for_workspace", return_value=graph):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = smoke_graph.main(list(args))
        return rc, out.getvalue(), graph

    def test_impact_command_prints_serializable_report(self) -> None:
        rc, output, _graph = self._run("--impact", "chatbot/code_graph.py")

        self.assertEqual(rc, 0)
        payload = json.loads(output)
        self.assertEqual(payload["risk_level"], "medium")
        self.assertEqual(payload["changed_paths"], ["chatbot/code_graph.py"])
        self.assertEqual(payload["affected_tests"], ["tests/test_pipeline_with_graph.py"])

    def test_dependents_command_respects_depth(self) -> None:
        rc, output, _graph = self._run("--dependents", "chatbot/project_context.py", "--depth", "3")

        self.assertEqual(rc, 0)
        payload = json.loads(output)
        self.assertEqual(payload["depth"], 3)
        self.assertEqual(payload["dependents"], ["dependent-of:chatbot/project_context.py:3"])

    def test_subgraph_command_prints_sanitized_nodes_and_edges(self) -> None:
        rc, output, _graph = self._run("--subgraph", "chatbot/code_graph.py")

        self.assertEqual(rc, 0)
        payload = json.loads(output)
        self.assertEqual(payload["node_count"], 1)
        self.assertEqual(payload["edge_count"], 1)
        self.assertEqual(payload["nodes"][0]["kind"], "module")
        self.assertEqual(payload["edges"][0]["kind"], "imports")

    def test_update_command_rebuilds_paths_and_prints_stats(self) -> None:
        rc, output, graph = self._run("--update", "chatbot/code_graph.py", "chatbot/graphrag.py")

        self.assertEqual(rc, 0)
        self.assertEqual(graph.updated, ["chatbot/code_graph.py", "chatbot/graphrag.py"])
        payload = json.loads(output)
        self.assertEqual(payload["updated"], ["chatbot/code_graph.py", "chatbot/graphrag.py"])
        self.assertEqual(payload["stats"]["node_count"], 2)


if __name__ == "__main__":
    unittest.main()
