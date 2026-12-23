"""Sprint 4: sync incremental (dirty-tracking) + tope de tiempo de build."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import EdgeKind, GraphConfig


def _inv(root: Path, paths: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
        snapshot=SimpleNamespace(files=[SimpleNamespace(path=p, content_hash="") for p in paths]),
    )


def _mini(root: Path) -> CodeKnowledgeGraph:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "a.py").write_text("class Base:\n    pass\n\n\ndef helper():\n    return 1\n", encoding="utf-8")
    (root / "pkg" / "b.py").write_text(
        "from pkg.a import Base, helper\n\n\nclass Child(Base):\n    def run(self):\n        return helper()\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_b.py").write_text(
        "from pkg.b import Child\n\n\ndef test_run():\n    pass\n", encoding="utf-8"
    )
    paths = ["pkg/__init__.py", "pkg/a.py", "pkg/b.py", "tests/test_b.py"]
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=_inv(root, paths)
    )
    graph.build_from_inventory()
    return graph


class TestIncrementalUpdate(unittest.TestCase):
    def test_update_rebuilds_only_that_subgraph(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = _mini(root)
            a_before = sorted(n for n in graph.backend.all_node_ids() if n.startswith("pkg/a.py"))
            (root / "pkg" / "b.py").write_text(
                "from pkg.a import Base, helper\n\n\nclass Child(Base):\n    def run(self):\n        return helper()\n\n\ndef nueva():\n    return 99\n",
                encoding="utf-8",
            )
            graph.update_file("pkg/b.py")
            ids = set(graph.backend.all_node_ids())
        self.assertIn("pkg/b.py::nueva", ids)  # nodo nuevo
        self.assertEqual(a_before, sorted(n for n in ids if n.startswith("pkg/a.py")))  # a.py intacto
        self.assertIn("pkg/a.py", graph.backend.neighbors_out("pkg/b.py", (EdgeKind.IMPORTS,)))  # saliente ok
        self.assertIn("tests/test_b.py", graph.backend.neighbors_in("pkg/b.py", (EdgeKind.IMPORTS,)))  # entrante ok

    def test_tested_by_preserved_after_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = _mini(root)
            self.assertIn("tests/test_b.py", graph.backend.neighbors_out("pkg/b.py", (EdgeKind.TESTED_BY,)))
            (root / "pkg" / "b.py").write_text(
                "from pkg.a import Base\n\n\nclass Child(Base):\n    def run(self):\n        return 7\n",
                encoding="utf-8",
            )
            graph.update_file("pkg/b.py")
        # La arista fuente->test (TESTED_BY) se recomputa, no se pierde.
        self.assertIn("tests/test_b.py", graph.backend.neighbors_out("pkg/b.py", (EdgeKind.TESTED_BY,)))

    def test_batch_update_resolves_cross_file_edges(self) -> None:
        # Patch multiarchivo: a.py pasa a importar c.py creado en el MISMO lote. Si se
        # procesaran de a uno y a.py va primero, la arista no resolveria. update_files
        # agrega todos los nodos antes de extraer aristas.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = _mini(root)
            (root / "pkg" / "c.py").write_text("def g():\n    return 5\n", encoding="utf-8")
            (root / "pkg" / "a.py").write_text(
                "from pkg.c import g\n\n\nclass Base:\n    pass\n\n\ndef helper():\n    return g()\n",
                encoding="utf-8",
            )
            graph.update_files(["pkg/a.py", "pkg/c.py"])
            ids = set(graph.backend.all_node_ids())
        self.assertIn("pkg/c.py", ids)
        self.assertIn("pkg/c.py", graph.backend.neighbors_out("pkg/a.py", (EdgeKind.IMPORTS,)))
        self.assertIn("pkg/c.py::g", graph.backend.neighbors_out("pkg/a.py::helper", (EdgeKind.CALLS,)))

    def test_update_noop_when_hash_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = _mini(Path(tmp))
            before = graph.node_count()
            graph.update_file("pkg/b.py")  # sin cambios en disco
            self.assertEqual(graph.node_count(), before)

    def test_update_removes_deleted_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = _mini(root)
            (root / "pkg" / "b.py").unlink()
            graph.update_file("pkg/b.py")
            ids = graph.backend.all_node_ids()
        self.assertNotIn("pkg/b.py", ids)
        self.assertNotIn("pkg/b.py::Child", ids)


class TestBuildTimeout(unittest.TestCase):
    def test_build_aborts_on_timeout(self) -> None:
        # Reloj determinista: 1a llamada (deadline)=0; el resto ya supera el presupuesto.
        clock = {"v": 0.0}

        def _fake_monotonic() -> float:
            value = clock["v"]
            clock["v"] = 1000.0
            return value

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
            inv = _inv(root, ["a.py"])
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                config=GraphConfig(backend_pref="dict"),
                inventory=inv,
                build_timeout_seconds=10.0,
            )
            with patch("nexo.code_graph.time.monotonic", _fake_monotonic):
                graph.build_from_inventory()
        self.assertFalse(graph.is_ready())  # abortado -> fallback
        self.assertTrue(graph.stats()["build_aborted"])


if __name__ == "__main__":
    unittest.main()
