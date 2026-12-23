"""Sprint 2: integracion drop-in de la vista A en el pipeline.

Verifica que la expansion de dependencias use el grafo cuando esta listo, caiga al
BFS lexico cuando no lo esta, y nunca rompa el turno si el grafo falla.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig
from nexo.pipeline import AgentPipeline, GatheredFile


class _FakeLogger:
    def info(self, *args: object, **kwargs: object) -> None: ...
    def warning(self, *args: object, **kwargs: object) -> None: ...


class _FakeResolver:
    """Resolver lexico de respaldo: registra si se uso y devuelve un sentinela."""

    def __init__(self) -> None:
        self.called = False

    def dependency_targets(self, gathered_files: object, *, limit: int, exclude: set[str]) -> tuple[str, ...]:
        self.called = True
        return ("FALLBACK_BFS.py",)


def _build_mini_graph(root: Path, *, max_nodes: int = 50_000) -> CodeKnowledgeGraph:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (root / "pkg" / "b.py").write_text(
        "from pkg.a import helper\n\n\ndef run():\n    return helper()\n", encoding="utf-8"
    )
    inv = SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
        snapshot=SimpleNamespace(
            files=[SimpleNamespace(path=p, content_hash="") for p in ("pkg/__init__.py", "pkg/a.py", "pkg/b.py")]
        ),
    )
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        config=GraphConfig(backend_pref="dict", max_nodes=max_nodes),
        inventory=inv,
    )
    graph.build_from_inventory()
    return graph


def _pipeline_with(code_graph: object, resolver: _FakeResolver) -> AgentPipeline:
    # Se evita __init__ (necesita project_context real); este test aisla un solo metodo.
    pipeline = AgentPipeline.__new__(AgentPipeline)
    pipeline.code_graph = code_graph  # type: ignore[assignment]
    pipeline.activity_logger = _FakeLogger()  # type: ignore[assignment]
    pipeline.path_resolver = resolver  # type: ignore[assignment]
    return pipeline


class TestGraphFirstDependencyExpansion(unittest.TestCase):
    def test_uses_graph_when_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = _build_mini_graph(Path(tmp))
            resolver = _FakeResolver()
            pipeline = _pipeline_with(graph, resolver)
            targets = pipeline._dependency_targets_graph_first(
                (GatheredFile(path="pkg/b.py", content=""),), limit=5, exclude=set()
            )
        self.assertIn("pkg/a.py", targets)
        self.assertFalse(resolver.called, "con grafo listo no debe usar el resolver lexico")

    def test_falls_back_to_bfs_when_graph_absent(self) -> None:
        resolver = _FakeResolver()
        pipeline = _pipeline_with(None, resolver)
        targets = pipeline._dependency_targets_graph_first(
            (GatheredFile(path="pkg/b.py", content=""),), limit=5, exclude=set()
        )
        self.assertEqual(targets, ("FALLBACK_BFS.py",))
        self.assertTrue(resolver.called)

    def test_falls_back_when_graph_not_ready(self) -> None:
        resolver = _FakeResolver()
        # Grafo creado pero sin construir -> is_ready() False -> fallback.
        unbuilt = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"))
        pipeline = _pipeline_with(unbuilt, resolver)
        targets = pipeline._dependency_targets_graph_first(
            (GatheredFile(path="pkg/b.py", content=""),), limit=5, exclude=set()
        )
        self.assertEqual(targets, ("FALLBACK_BFS.py",))
        self.assertTrue(resolver.called)

    def test_falls_back_when_graph_truncated(self) -> None:
        # Un grafo truncado por max_nodes no garantiza "grafo >= BFS" -> fallback.
        resolver = _FakeResolver()
        with tempfile.TemporaryDirectory() as tmp:
            graph = _build_mini_graph(Path(tmp), max_nodes=2)
            self.assertTrue(graph.truncated)
            self.assertTrue(graph.is_ready())
            pipeline = _pipeline_with(graph, resolver)
            targets = pipeline._dependency_targets_graph_first(
                (GatheredFile(path="pkg/b.py", content=""),), limit=5, exclude=set()
            )
        self.assertEqual(targets, ("FALLBACK_BFS.py",))
        self.assertTrue(resolver.called)

    def test_graph_failure_never_breaks_turn(self) -> None:
        class _BoomGraph:
            def is_ready(self) -> bool:
                return True

            def get_dependencies(self, *args: object, **kwargs: object) -> list[str]:
                raise RuntimeError("boom")

        resolver = _FakeResolver()
        pipeline = _pipeline_with(_BoomGraph(), resolver)
        targets = pipeline._dependency_targets_graph_first(
            (GatheredFile(path="pkg/b.py", content=""),), limit=5, exclude=set()
        )
        self.assertEqual(targets, ("FALLBACK_BFS.py",))
        self.assertTrue(resolver.called)

    def test_graph_expansion_uses_requested_depth(self) -> None:
        class _DepthGraph:
            truncated = False

            def __init__(self) -> None:
                self.depth = 0

            def is_ready(self) -> bool:
                return True

            def get_dependencies(self, _paths: list[str], *, depth: int) -> list[str]:
                self.depth = depth
                return ["pkg/deep.py"]

        graph = _DepthGraph()
        resolver = _FakeResolver()
        pipeline = _pipeline_with(graph, resolver)

        targets = pipeline._dependency_targets_graph_first(
            (GatheredFile(path="pkg/b.py", content=""),), limit=5, exclude=set(), depth=3
        )

        self.assertEqual(targets, ("pkg/deep.py",))
        self.assertEqual(graph.depth, 3)
        self.assertFalse(resolver.called)


if __name__ == "__main__":
    unittest.main()
