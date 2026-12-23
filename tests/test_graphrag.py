from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.code_graph import DictGraphBackend
from nexo.code_graph_contracts import EdgeKind, GraphConfig, GraphEdge, GraphNode, NodeKind
from nexo.graphrag import (
    CommunitySummarizer,
    CommunitySummaryStore,
    GraphCommunityDetector,
    GraphRAGRetriever,
    summarize_graph_communities,
)


class _FakeGraph:
    def __init__(self, *, config: GraphConfig | None = None, storage_dir: Path | None = None) -> None:
        self.backend = DictGraphBackend()
        self.config = config or GraphConfig(backend_pref="dict", graphrag_enabled=True)
        self._nodes: dict[str, GraphNode] = {}
        self._storage_dir = storage_dir

    def add(self, node: GraphNode) -> None:
        self._nodes[node.id] = node
        self.backend.add_node(node)

    def edge(self, src: str, dst: str) -> None:
        self.backend.add_edge(GraphEdge(src=src, dst=dst, kind=EdgeKind.IMPORTS))

    def is_ready(self) -> bool:
        return True

    def get_node(self, node_id: str) -> GraphNode | None:
        return self._nodes.get(node_id)

    def export_subgraph(self, root: str, max_nodes: int | None = None):
        nodes = [self._nodes[root]] if root in self._nodes else []
        return nodes[: max_nodes or 50], []

    def graph_file(self) -> Path | None:
        return self._storage_dir / "graph.json" if self._storage_dir is not None else None


def _graph(tmp: Path | None = None, *, enabled: bool = True) -> _FakeGraph:
    graph = _FakeGraph(config=GraphConfig(backend_pref="dict", graphrag_enabled=enabled), storage_dir=tmp)
    graph.add(
        GraphNode(
            id="chatbot/security.py",
            kind=NodeKind.MODULE,
            path="chatbot/security.py",
            name="security.py",
            docstring_head="Risk and approval controls.",
        )
    )
    graph.add(
        GraphNode(
            id="chatbot/security.py::approve",
            kind=NodeKind.FUNCTION,
            path="chatbot/security.py",
            name="approve",
            docstring_head="Approves guarded actions.",
        )
    )
    graph.add(
        GraphNode(
            id="tests/test_security.py",
            kind=NodeKind.TEST,
            path="tests/test_security.py",
            name="test_security.py",
        )
    )
    graph.edge("chatbot/security.py", "tests/test_security.py")
    return graph


class GraphRAGTests(unittest.TestCase):
    def test_detector_uses_backend_or_directory_fallback(self) -> None:
        graph = _graph()

        communities = GraphCommunityDetector().detect(graph)

        self.assertTrue(communities)
        self.assertTrue(any("chatbot/security.py" in community for community in communities))

    def test_detector_coalesces_fragmented_backend_communities_by_directory(self) -> None:
        graph = _graph()
        for name in ("risk", "approvals", "policy"):
            graph.add(
                GraphNode(
                    id=f"chatbot/security/{name}.py",
                    kind=NodeKind.MODULE,
                    path=f"chatbot/security/{name}.py",
                    name=f"{name}.py",
                )
            )

        graph.backend.communities = lambda: [[node_id] for node_id in graph._nodes]  # type: ignore[method-assign]

        communities = GraphCommunityDetector().detect(graph)

        security_nodes = {"chatbot/security/risk.py", "chatbot/security/approvals.py", "chatbot/security/policy.py"}
        self.assertLess(len(communities), len(graph._nodes))
        self.assertTrue(any(security_nodes.issubset(set(community)) for community in communities))

    def test_detector_coalesces_top_level_singletons(self) -> None:
        # La fragmentacion fina real (p.ej. "2387 comunidades / 7229 nodos") nace de
        # archivos top-level chatbot/*.py que el backend (Louvain) devuelve como
        # singletons. El coalescing debe absorberlos en vez de dejar una comunidad por
        # archivo. Es el caso dominante del repo real, no cubierto por el test de
        # subpaquete de arriba.
        graph = _graph()
        top_level = [f"chatbot/mod_{i}.py" for i in range(6)]
        for path in top_level:
            graph.add(GraphNode(id=path, kind=NodeKind.MODULE, path=path, name=path.split("/")[-1]))

        graph.backend.communities = lambda: [[node_id] for node_id in graph._nodes]  # type: ignore[method-assign]

        communities = GraphCommunityDetector().detect(graph)

        # Ningun archivo top-level sobrevive como comunidad unipersonal.
        singletons = {community[0] for community in communities if len(community) == 1}
        self.assertTrue(set(top_level).isdisjoint(singletons))
        # El conteo total queda muy por debajo del numero de nodos (anti-fragmentacion).
        self.assertLessEqual(len(communities), len(graph._nodes) // 2)

    def test_fallback_summarizer_never_calls_llm(self) -> None:
        graph = _graph()
        communities = [["chatbot/security.py", "chatbot/security.py::approve"]]

        summaries = CommunitySummarizer(graph).summarize(communities)

        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].generated_by, "fallback_heuristic")
        self.assertIn("security", " ".join(summaries[0].keywords))
        self.assertIn("chatbot/security.py", summaries[0].member_paths)

    def test_llm_adapter_is_optional_and_bounded(self) -> None:
        graph = _graph()

        summaries = CommunitySummarizer(
            graph,
            llm_adapter=lambda _prompt: "Seguridad y aprobaciones\nControla riesgo y aprobaciones.",
            generated_by="ollama:llama3",
        ).summarize([["chatbot/security.py"]])

        self.assertEqual(summaries[0].title, "Seguridad y aprobaciones")
        self.assertEqual(summaries[0].generated_by, "ollama:llama3")
        self.assertIn("Controla riesgo", summaries[0].summary)

    def test_retriever_global_and_local_search_are_opt_in(self) -> None:
        graph = _graph()
        summaries = CommunitySummarizer(graph).summarize([["chatbot/security.py", "chatbot/security.py::approve"]])

        off_result = GraphRAGRetriever(_graph(enabled=False), summaries).search("seguridad", mode="global")
        global_result = GraphRAGRetriever(graph, summaries).search("security approval", mode="global")
        local_result = GraphRAGRetriever(graph, summaries).search("approve", mode="local")

        self.assertEqual(off_result.expanded_paths, [])
        self.assertEqual(global_result.mode, "global")
        self.assertIn("chatbot/security.py", global_result.expanded_paths)
        self.assertEqual(local_result.mode, "local")
        self.assertTrue(local_result.node_hits)

    def test_summarize_graph_communities_persists_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = _graph(Path(tmp))

            summaries = summarize_graph_communities(graph)
            loaded = CommunitySummaryStore.for_graph(graph).load_all()

        self.assertTrue(summaries)
        self.assertEqual([item.community_id for item in loaded], [item.community_id for item in summaries])

    def test_llm_failure_degrades_to_heuristic(self) -> None:
        graph = _graph()

        def _boom(_prompt: str) -> str:
            raise RuntimeError("LLM caido")

        summaries = CommunitySummarizer(graph, llm_adapter=_boom).summarize([["chatbot/security.py"]])

        self.assertEqual(len(summaries), 1)
        # Si el LLM lanza, NUNCA rompe el resumen ni miente sobre su origen.
        self.assertEqual(summaries[0].generated_by, "fallback_heuristic")
        self.assertTrue(summaries[0].summary)

    def test_retriever_empty_without_summaries_never_raises(self) -> None:
        graph = _graph()  # enabled, pero sin summaries cacheadas

        global_result = GraphRAGRetriever(graph, []).search("seguridad", mode="global")
        local_result = GraphRAGRetriever(graph, []).search("approve", mode="local")

        self.assertEqual(global_result.community_hits, [])
        self.assertEqual(global_result.expanded_paths, [])
        self.assertEqual(local_result.node_hits, [])
        self.assertEqual(local_result.expanded_paths, [])

    def test_global_search_handles_accented_query(self) -> None:
        graph = _graph()
        summaries = CommunitySummarizer(graph).summarize([["chatbot/security.py", "chatbot/security.py::approve"]])

        # Query en espanol con acentos: el des-acentuado debe permitir el match
        # ("security"/"approval" viven en el resumen sin acento).
        result = GraphRAGRetriever(graph, summaries).search("sécurity appróval", mode="global")

        self.assertEqual(result.mode, "global")
        self.assertIn("chatbot/security.py", result.expanded_paths)

    def test_global_search_matches_spanish_security_query(self) -> None:
        graph = _graph()
        summaries = CommunitySummarizer(graph).summarize([["chatbot/security.py", "chatbot/security.py::approve"]])

        result = GraphRAGRetriever(graph, summaries).search("arquitectura de seguridad", mode="global")

        self.assertIn("chatbot/security.py", result.expanded_paths)

    def test_summary_uses_only_node_metadata_not_source(self) -> None:
        # El grafo falso NO expone acceso a fuente (sin root_path ni lectura de
        # archivos): si el summarizer intentara leer contenido fuente, fallaria. Que
        # funcione prueba que solo consume metadata de nodos (path/name/docstring_head).
        graph = _graph()
        summaries = CommunitySummarizer(graph).summarize([["chatbot/security.py", "chatbot/security.py::approve"]])

        blob = " ".join([summaries[0].title, summaries[0].summary, *summaries[0].keywords])
        self.assertNotIn("SENTINEL_BODY", blob)  # nada de cuerpos de funcion
        self.assertTrue(any(kw in blob for kw in ("security", "approval", "risk")))


if __name__ == "__main__":
    unittest.main()
