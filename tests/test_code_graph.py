"""Sprint 0 del graph layer: contratos congelados + scaffolding + wiring.

Tests de comportamiento (no de internals): que los contratos importen, que la
factory sea perezosa y respete el flag, y que el backend caiga a DictGraphBackend
sin networkx. La logica real (extraccion, consultas, impacto) se testea en
Sprints 1+.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexo.code_graph import (
    CodeKnowledgeGraph,
    DictGraphBackend,
    NetworkXBackend,
    build_code_graph,
    select_graph_backend,
)
from nexo.code_graph_contracts import (
    CommunitySummary,
    EdgeKind,
    GraphConfig,
    GraphEdge,
    GraphNode,
    GraphRetrievalResult,
    ImpactReport,
    NodeKind,
    RiskLevel,
)
from nexo.config import load_graph_config


class TestContractsImport(unittest.TestCase):
    def test_star_import_succeeds(self) -> None:
        namespace: dict[str, object] = {}
        exec("from nexo.code_graph_contracts import *", namespace)  # noqa: S102
        for name in ("GraphNode", "GraphEdge", "ImpactReport", "GraphConfig", "GraphBackend"):
            self.assertIn(name, namespace)

    def test_enums_have_expected_members(self) -> None:
        self.assertEqual(NodeKind.MODULE.value, "module")
        self.assertEqual(EdgeKind.IMPORTS.value, "imports")
        self.assertEqual(EdgeKind.CALLS.value, "calls")
        self.assertEqual(RiskLevel.CRITICAL.value, "critical")

    def test_graphconfig_frozen_defaults_match_contract(self) -> None:
        cfg = GraphConfig()
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.backend_pref, "networkx")
        self.assertEqual(cfg.max_nodes, 50_000)
        self.assertEqual(cfg.impact_risk_threshold, 0.6)
        self.assertEqual(cfg.impact_critical_dependents, 10)
        self.assertFalse(cfg.graphrag_enabled)
        self.assertTrue(cfg.graphrag_summarize_in_dream)
        self.assertEqual(cfg.subgraph_export_cap, 50)


class TestLoadGraphConfig(unittest.TestCase):
    _GRAPH_ENV_KEYS = (
        "NEXO_GRAPH_ENABLED",
        "NEXO_GRAPH_BACKEND",
        "NEXO_GRAPH_MAX_NODES",
        "NEXO_GRAPH_IMPACT_RISK_THRESHOLD",
        "NEXO_GRAPH_IMPACT_CRITICAL_DEPENDENTS",
        "NEXO_GRAPHRAG_ENABLED",
        "NEXO_GRAPHRAG_SUMMARIZE_IN_DREAM",
        "NEXO_GRAPH_SUBGRAPH_EXPORT_CAP",
        "NEXO_GRAPH_AUTOBUILD",
        "NEXO_GRAPH_BUILD_TIMEOUT_SECONDS",
    )

    def _clean_env(self) -> None:
        for key in self._GRAPH_ENV_KEYS:
            os.environ.pop(key, None)

    def test_defaults_when_no_env(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            self._clean_env()
            cfg = load_graph_config()
        self.assertEqual(cfg, GraphConfig())

    def test_env_overrides_applied(self) -> None:
        env = {
            "NEXO_GRAPH_ENABLED": "0",
            "NEXO_GRAPH_BACKEND": "dict",
            "NEXO_GRAPH_MAX_NODES": "1234",
            "NEXO_GRAPHRAG_ENABLED": "1",
        }
        with patch.dict(os.environ, env, clear=False):
            cfg = load_graph_config()
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.backend_pref, "dict")
        self.assertEqual(cfg.max_nodes, 1234)
        self.assertTrue(cfg.graphrag_enabled)

    def test_malformed_int_falls_back_to_default(self) -> None:
        with patch.dict(os.environ, {"NEXO_GRAPH_MAX_NODES": "not-a-number"}, clear=False):
            cfg = load_graph_config()
        self.assertEqual(cfg.max_nodes, 50_000)


class TestBackendSelection(unittest.TestCase):
    def test_forced_dict_backend(self) -> None:
        cls, reason = select_graph_backend(GraphConfig(backend_pref="dict"))
        self.assertIs(cls, DictGraphBackend)
        self.assertIn("dict", reason.lower())

    def test_falls_back_to_dict_when_networkx_absent(self) -> None:
        # sys.modules[name] = None hace que `import networkx` lance ImportError.
        with patch.dict(sys.modules, {"networkx": None}):
            cls, reason = select_graph_backend(GraphConfig(backend_pref="networkx"))
        self.assertIs(cls, DictGraphBackend)
        self.assertIn("networkx", reason.lower())

    @unittest.skipUnless(importlib.util.find_spec("networkx") is not None, "networkx no instalado en este entorno")
    def test_uses_networkx_when_available(self) -> None:
        cls, _reason = select_graph_backend(GraphConfig(backend_pref="networkx"))
        self.assertIs(cls, NetworkXBackend)


class TestBuildCodeGraphFactory(unittest.TestCase):
    def test_returns_none_when_disabled(self) -> None:
        self.assertIsNone(build_code_graph(GraphConfig(enabled=False)))

    def test_returns_lazy_instance_when_enabled(self) -> None:
        graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        self.assertIsInstance(graph, CodeKnowledgeGraph)
        assert graph is not None  # narrow para mypy
        # Perezoso: instancia creada pero NO construida.
        self.assertFalse(graph.is_ready())
        self.assertIsInstance(graph.backend, DictGraphBackend)
        self.assertIn("dict", graph.backend_reason.lower())

    def test_view_a_queries_return_empty_until_built(self) -> None:
        # Vista A ya implementada (Sprint 2): sobre un grafo NO construido degrada a
        # lista vacia (nunca lanza), que es lo que dispara el fallback a BFS.
        graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        assert graph is not None
        self.assertFalse(graph.is_ready())
        self.assertEqual(graph.get_dependents(["chatbot/validator.py"], depth=1), [])
        self.assertEqual(graph.get_dependencies(["chatbot/validator.py"], depth=1), [])
        self.assertEqual(graph.find_entry_points("arquitectura", []), [])

    def test_impact_surface_empty_until_built(self) -> None:
        # Vista C ya implementada (Sprint 3): sin grafo listo devuelve reporte LOW vacio
        # (no lanza), para que el patcher aplique con su politica de riesgo actual.
        from nexo.code_graph_contracts import RiskLevel

        graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        assert graph is not None
        report = graph.impact_surface(["chatbot/validator.py"])
        self.assertEqual(report.risk_level, RiskLevel.LOW)
        self.assertEqual(report.direct_dependents, [])
        self.assertEqual(report.changed_paths, ["chatbot/validator.py"])

    def test_update_file_noop_on_unbuilt_graph(self) -> None:
        # update_file ya implementado (Sprint 4): sobre un grafo no construido es no-op
        # silencioso (no lanza), coherente con el contrato de degradacion con gracia.
        graph = build_code_graph(GraphConfig(enabled=True, backend_pref="dict"))
        assert graph is not None
        graph.update_file("chatbot/validator.py")  # no debe lanzar
        self.assertFalse(graph.is_ready())


class TestContractDriftGuard(unittest.TestCase):
    """Blinda los contratos congelados contra drift accidental en Sprints futuros.

    Si alguien anade/renombra un campo o un miembro de enum (el fallo documentado
    #1: "inventar contratos paralelos"), estos asserts lo detectan de inmediato.
    """

    def test_nodekind_members_exact(self) -> None:
        self.assertEqual(
            {m.value for m in NodeKind},
            {"module", "class", "function", "method", "global", "test"},
        )

    def test_edgekind_members_exact_and_no_modifies(self) -> None:
        self.assertEqual(
            {m.value for m in EdgeKind},
            {"imports", "calls", "inherits", "tested_by", "configured_by"},
        )
        # MODIFIES queda EXPLICITAMENTE fuera de v1.
        self.assertFalse(hasattr(EdgeKind, "MODIFIES"))

    def test_risklevel_members_exact(self) -> None:
        self.assertEqual({m.value for m in RiskLevel}, {"low", "medium", "high", "critical"})

    def _field_names(self, cls: type) -> list[str]:
        return [f.name for f in dataclasses.fields(cls)]

    def test_dataclass_field_sets_frozen(self) -> None:
        self.assertEqual(
            self._field_names(GraphNode),
            ["id", "kind", "path", "name", "lineno", "risk_score", "test_coverage", "docstring_head"],
        )
        self.assertEqual(self._field_names(GraphEdge), ["src", "dst", "kind", "confidence"])
        self.assertEqual(
            self._field_names(ImpactReport),
            [
                "changed_paths",
                "direct_dependents",
                "transitive_risk",
                "affected_tests",
                "risk_level",
                "recommendation",
                "truncated",
            ],
        )
        self.assertEqual(
            self._field_names(CommunitySummary),
            [
                "community_id",
                "member_node_ids",
                "member_paths",
                "title",
                "summary",
                "keywords",
                "generated_by",
                "generated_at",
            ],
        )
        self.assertEqual(
            self._field_names(GraphRetrievalResult),
            ["mode", "community_hits", "node_hits", "expanded_paths"],
        )
        self.assertEqual(
            self._field_names(GraphConfig),
            [
                "enabled",
                "backend_pref",
                "max_nodes",
                "impact_risk_threshold",
                "impact_critical_dependents",
                "graphrag_enabled",
                "graphrag_summarize_in_dream",
                "subgraph_export_cap",
            ],
        )

    def test_graphnode_is_frozen(self) -> None:
        node = GraphNode(id="chatbot/x.py::f", kind=NodeKind.FUNCTION, path="chatbot/x.py", name="f")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            node.name = "other"  # type: ignore[misc]


def _make_mini_repo(root: Path) -> SimpleNamespace:
    """Crea un mini-repo sintetico en disco y devuelve un inventario falso (duck-typed)."""
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "a.py").write_text(
        '"""Modulo a."""\n\n\nclass Base:\n    def ping(self):\n        return 1\n\n\ndef helper():\n    return 2\n',
        encoding="utf-8",
    )
    (root / "pkg" / "b.py").write_text(
        "from pkg.a import Base, helper\n\n\nclass Child(Base):\n    def run(self):\n        return helper()\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_b.py").write_text(
        "from pkg.b import Child\n\n\ndef test_run():\n    assert Child().run() == 2\n",
        encoding="utf-8",
    )
    paths = ["pkg/__init__.py", "pkg/a.py", "pkg/b.py", "tests/test_b.py"]
    return SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
        snapshot=SimpleNamespace(files=[SimpleNamespace(path=p, content_hash="") for p in paths]),
    )


def _feed(backend: object) -> None:
    """Alimenta un backend con un grafo minimo determinista (para tests de paridad)."""
    nodes = [
        GraphNode(id="m/a.py", kind=NodeKind.MODULE, path="m/a.py", name="a.py"),
        GraphNode(id="m/b.py", kind=NodeKind.MODULE, path="m/b.py", name="b.py"),
        GraphNode(id="m/a.py::f", kind=NodeKind.FUNCTION, path="m/a.py", name="f"),
        GraphNode(id="m/b.py::g", kind=NodeKind.FUNCTION, path="m/b.py", name="g"),
    ]
    for node in nodes:
        backend.add_node(node)  # type: ignore[attr-defined]
    edges = [
        GraphEdge(src="m/b.py", dst="m/a.py", kind=EdgeKind.IMPORTS),
        GraphEdge(src="m/b.py::g", dst="m/a.py::f", kind=EdgeKind.CALLS, confidence=0.7),
    ]
    for edge in edges:
        backend.add_edge(edge)  # type: ignore[attr-defined]


class TestDictBackendBehavior(unittest.TestCase):
    def test_traversal_and_removal(self) -> None:
        backend = DictGraphBackend()
        _feed(backend)
        self.assertEqual(backend.node_count(), 4)
        self.assertTrue(backend.has_node("m/a.py"))
        self.assertEqual(backend.neighbors_out("m/b.py", (EdgeKind.IMPORTS,)), ["m/a.py"])
        self.assertEqual(backend.neighbors_in("m/a.py", (EdgeKind.IMPORTS,)), ["m/b.py"])
        self.assertEqual(backend.neighbors_in("m/a.py::f", (EdgeKind.CALLS,)), ["m/b.py::g"])
        # kinds=None devuelve todos los vecinos.
        self.assertEqual(backend.neighbors_in("m/a.py", None), ["m/b.py"])
        # Filtrado por kind ausente -> vacio.
        self.assertEqual(backend.neighbors_out("m/b.py", (EdgeKind.INHERITS,)), [])
        backend.remove_nodes_by_path("m/a.py")
        self.assertFalse(backend.has_node("m/a.py"))
        self.assertEqual(backend.neighbors_out("m/b.py", (EdgeKind.IMPORTS,)), [])

    def test_add_edge_requires_existing_nodes(self) -> None:
        backend = DictGraphBackend()
        backend.add_node(GraphNode(id="x", kind=NodeKind.MODULE, path="x", name="x"))
        backend.add_edge(GraphEdge(src="x", dst="missing", kind=EdgeKind.IMPORTS))
        self.assertEqual(backend.neighbors_out("x", None), [])


@unittest.skipUnless(importlib.util.find_spec("networkx") is not None, "networkx no instalado en este entorno")
class TestBackendParity(unittest.TestCase):
    def test_networkx_matches_dict(self) -> None:
        nx_backend = NetworkXBackend()
        dict_backend = DictGraphBackend()
        _feed(nx_backend)
        _feed(dict_backend)
        self.assertEqual(nx_backend.node_count(), dict_backend.node_count())
        self.assertEqual(sorted(nx_backend.all_node_ids()), sorted(dict_backend.all_node_ids()))
        for node in ("m/a.py", "m/b.py", "m/a.py::f", "m/b.py::g"):
            for kinds in (None, (EdgeKind.IMPORTS,), (EdgeKind.CALLS,)):
                self.assertEqual(
                    sorted(nx_backend.neighbors_in(node, kinds)),
                    sorted(dict_backend.neighbors_in(node, kinds)),
                    msg=f"neighbors_in divergen en {node}/{kinds}",
                )
                self.assertEqual(
                    sorted(nx_backend.neighbors_out(node, kinds)),
                    sorted(dict_backend.neighbors_out(node, kinds)),
                    msg=f"neighbors_out divergen en {node}/{kinds}",
                )
        nx_backend.remove_nodes_by_path("m/a.py")
        dict_backend.remove_nodes_by_path("m/a.py")
        self.assertEqual(nx_backend.node_count(), dict_backend.node_count())


class TestBuildFromInventory(unittest.TestCase):
    def _build(self, root: Path) -> CodeKnowledgeGraph:
        inv = _make_mini_repo(root)
        graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv)
        graph.build_from_inventory()
        return graph

    def test_nodes_and_edges_real(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._build(Path(tmp))
        self.assertTrue(graph.is_ready())
        ids = set(graph.backend.all_node_ids())
        # Nodos: modulos, clase, funcion, metodo, test.
        for expected in ("pkg/a.py", "pkg/a.py::Base", "pkg/a.py::helper", "pkg/b.py::Child", "pkg/b.py::Child.run"):
            self.assertIn(expected, ids)
        node = graph.get_node("tests/test_b.py")
        assert node is not None
        self.assertEqual(node.kind, NodeKind.TEST)
        # IMPORTS, INHERITS, CALLS, TESTED_BY.
        self.assertIn("pkg/a.py", graph.backend.neighbors_out("pkg/b.py", (EdgeKind.IMPORTS,)))
        self.assertIn("pkg/a.py::Base", graph.backend.neighbors_out("pkg/b.py::Child", (EdgeKind.INHERITS,)))
        self.assertIn("pkg/a.py::helper", graph.backend.neighbors_out("pkg/b.py::Child.run", (EdgeKind.CALLS,)))
        self.assertIn("tests/test_b.py", graph.backend.neighbors_out("pkg/b.py", (EdgeKind.TESTED_BY,)))

    def test_no_global_nodes_emitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._build(Path(tmp))
        kinds = {graph.get_node(nid).kind for nid in graph.backend.all_node_ids()}  # type: ignore[union-attr]
        self.assertNotIn(NodeKind.GLOBAL, kinds)

    def test_persistence_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            storage = Path(tmp) / "graph"
            inv = _make_mini_repo(root)
            g1 = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                config=GraphConfig(backend_pref="dict"),
                inventory=inv,
                storage_dir=storage,
            )
            g1.build_from_inventory()
            saved = g1.save()
            self.assertIsNotNone(saved)

            g2 = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), storage_dir=storage
            )
            self.assertTrue(g2.load())
            self.assertEqual(sorted(g1.backend.all_node_ids()), sorted(g2.backend.all_node_ids()))
            self.assertEqual(
                sorted((e.src, e.dst, e.kind.value) for e in g1._edges),
                sorted((e.src, e.dst, e.kind.value) for e in g2._edges),
            )

    def test_syntax_error_degrades_to_module_node(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg").mkdir(parents=True)
            (root / "pkg" / "broken.py").write_text("def oops(:\n    pass\n", encoding="utf-8")
            inv = SimpleNamespace(
                project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
                snapshot=SimpleNamespace(files=[SimpleNamespace(path="pkg/broken.py", content_hash="")]),
            )
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv
            )
            graph.build_from_inventory()
        self.assertIn("pkg/broken.py", graph.backend.all_node_ids())
        # No revento; solo el nodo MODULE degradado.
        self.assertEqual(graph.node_count(), 1)

    def test_max_nodes_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inv = _make_mini_repo(root)
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                config=GraphConfig(backend_pref="dict", max_nodes=2),
                inventory=inv,
            )
            graph.build_from_inventory()
        self.assertTrue(graph.truncated)
        self.assertLessEqual(graph.node_count(), 2)


class TestSprint1Hardening(unittest.TestCase):
    """Cubre los ajustes de la revision de Codex: imports relativos, load() defensivo,
    honestidad de truncado al cargar."""

    def _inv(self, root: Path, paths: list[str]) -> SimpleNamespace:
        return SimpleNamespace(
            project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
            snapshot=SimpleNamespace(files=[SimpleNamespace(path=p, content_hash="") for p in paths]),
        )

    def test_relative_imports_resolved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg").mkdir()
            (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            (root / "pkg" / "a.py").write_text(
                "class Base:\n    pass\n\n\ndef helper():\n    return 1\n", encoding="utf-8"
            )
            # import RELATIVO, como en chatbot/llm_providers/*
            (root / "pkg" / "b.py").write_text(
                "from .a import Base, helper\n\n\nclass Child(Base):\n    def run(self):\n        return helper()\n",
                encoding="utf-8",
            )
            inv = self._inv(root, ["pkg/__init__.py", "pkg/a.py", "pkg/b.py"])
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv
            )
            graph.build_from_inventory()
        self.assertIn("pkg/a.py", graph.backend.neighbors_out("pkg/b.py", (EdgeKind.IMPORTS,)))
        self.assertIn("pkg/a.py::Base", graph.backend.neighbors_out("pkg/b.py::Child", (EdgeKind.INHERITS,)))
        self.assertIn("pkg/a.py::helper", graph.backend.neighbors_out("pkg/b.py::Child.run", (EdgeKind.CALLS,)))

    def test_load_is_defensive_against_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "graph"
            storage.mkdir()
            payload = {
                "version": 1,
                "nodes": [
                    {"id": "ok", "kind": "module", "path": "ok.py", "name": "ok.py"},
                    "no-soy-un-dict",
                    {"id": "x"},  # faltan campos
                ],
                "edges": ["malo", {"src": "ok", "dst": "ok", "kind": "imports"}],
                "file_hashes": "deberia-ser-dict",
            }
            (storage / "graph.json").write_text(json.dumps(payload), encoding="utf-8")
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), storage_dir=storage
            )
            # No debe lanzar; carga la fila valida e ignora el resto.
            loaded = graph.load()
        self.assertTrue(loaded)
        self.assertEqual(graph.backend.all_node_ids(), ["ok"])
        self.assertEqual(graph._file_hashes, {})

    def test_load_ignores_invalid_schema_version_without_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "graph"
            storage.mkdir()
            (storage / "graph.json").write_text(
                json.dumps({"version": {"bad": True}, "nodes": [], "edges": []}),
                encoding="utf-8",
            )
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), storage_dir=storage
            )

            self.assertFalse(graph.load())
            self.assertFalse(graph.is_ready())

    def test_load_reports_truncation_when_max_nodes_lowered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            storage = Path(tmp) / "graph"
            inv = _make_mini_repo(root)
            g1 = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                config=GraphConfig(backend_pref="dict"),
                inventory=inv,
                storage_dir=storage,
            )
            g1.build_from_inventory()
            g1.save()
            self.assertFalse(g1.truncated)

            g2 = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                config=GraphConfig(backend_pref="dict", max_nodes=2),
                storage_dir=storage,
            )
            g2.load()
        # El snapshot decia truncated=False, pero al cargar con max_nodes=2 se recorta:
        # no se debe ocultar la incompletitud.
        self.assertTrue(g2.truncated)
        self.assertLessEqual(g2.node_count(), 2)


class TestViewAQueries(unittest.TestCase):
    """Vista A (Sprint 2): consultas estructurales sobre el grafo construido."""

    def _graph(self, root: Path) -> CodeKnowledgeGraph:
        inv = _make_mini_repo(root)
        graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv)
        graph.build_from_inventory()
        return graph

    def test_get_dependencies_is_forward(self) -> None:
        # b.py importa a.py -> dependencia FORWARD de b.py es a.py.
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
        self.assertIn("pkg/a.py", graph.get_dependencies(["pkg/b.py"], depth=1))
        self.assertNotIn("pkg/b.py", graph.get_dependencies(["pkg/b.py"], depth=1))

    def test_get_dependents_is_reverse(self) -> None:
        # a.py es importado por b.py y por el test -> dependientes de a.py.
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
        dependents = graph.get_dependents(["pkg/a.py"], depth=2)
        self.assertIn("pkg/b.py", dependents)

    def test_call_chain_follows_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
        chain = graph.get_call_chain("pkg/b.py::Child.run")
        self.assertIn("pkg/a.py::helper", chain)

    def test_export_subgraph_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
        nodes, edges = graph.export_subgraph("pkg/a.py", max_nodes=3)
        self.assertLessEqual(len(nodes), 3)
        self.assertTrue(all(e.src in {n.id for n in nodes} and e.dst in {n.id for n in nodes} for e in edges))

    def test_find_entry_points_ranks_by_in_degree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
        entries = graph.find_entry_points("helper base", [])
        # a.py es el mas referenciado -> deberia figurar entre los entry points.
        self.assertIn("pkg/a.py", entries)

    def test_transitive_risk_nodes_filters_by_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inv = _make_mini_repo(root)

            class _Profile:
                module_risk_scores = {"pkg/a.py": 0.9, "pkg/b.py": 0.1}

            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                config=GraphConfig(backend_pref="dict"),
                inventory=inv,
                learning_profile=_Profile(),  # type: ignore[arg-type]
            )
            graph.build_from_inventory()
        risky = graph.transitive_risk_nodes(threshold=0.6)
        self.assertIn("pkg/a.py", risky)
        self.assertNotIn("pkg/b.py", risky)


class TestViewCImpact(unittest.TestCase):
    """Vista C (Sprint 3): superficie de impacto pre-patch (ImpactReport)."""

    def test_impact_surface_reports_dependents_and_tests(self) -> None:
        from nexo.code_graph_contracts import RiskLevel

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inv = _make_mini_repo(root)
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv
            )
            graph.build_from_inventory()
        report = graph.impact_surface(["pkg/b.py"])
        self.assertIn("tests/test_b.py", report.direct_dependents)
        self.assertIn("tests/test_b.py", report.affected_tests)
        self.assertEqual(report.changed_paths, ["pkg/b.py"])
        self.assertIn(report.risk_level, (RiskLevel.MEDIUM, RiskLevel.HIGH))
        self.assertIn("dependiente", report.recommendation)

    def test_impact_critical_when_many_dependents_and_critical_module(self) -> None:
        from nexo.code_graph_contracts import RiskLevel

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inv = _make_mini_repo(root)

            class _Profile:
                module_risk_scores = {"pkg/a.py": 0.9}

            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(),
                # impact_critical_dependents=0 -> cualquier dependiente cuenta; a.py es critico (0.9).
                config=GraphConfig(backend_pref="dict", impact_critical_dependents=0, impact_risk_threshold=0.6),
                inventory=inv,
                learning_profile=_Profile(),  # type: ignore[arg-type]
            )
            graph.build_from_inventory()
        report = graph.impact_surface(["pkg/a.py"])
        self.assertEqual(report.risk_level, RiskLevel.CRITICAL)
        self.assertIn("pkg/b.py", report.direct_dependents)
        self.assertIn("aprobacion", report.recommendation)


class _ProfileStub:
    """LearningProfile minimo duck-typed: solo expone module_risk_scores."""

    def __init__(self, scores: dict[str, float]) -> None:
        self.module_risk_scores = dict(scores)


class TestUpdateLearningProfile(unittest.TestCase):
    """GAP 1: el LearningProfile real llega al grafo en runtime (no solo en el build)."""

    def _graph(self, root: Path) -> CodeKnowledgeGraph:
        inv = _make_mini_repo(root)
        graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv)
        graph.build_from_inventory()
        return graph

    def test_updates_existing_node_risk_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
            self.assertEqual(graph.get_node("pkg/a.py").risk_score, 0.0)  # type: ignore[union-attr]
            graph.update_learning_profile(_ProfileStub({"pkg/a.py": 0.9}))  # type: ignore[arg-type]
        node = graph.get_node("pkg/a.py")
        assert node is not None
        self.assertEqual(node.risk_score, 0.9)
        # Todos los nodos del archivo (modulo + clase + funcion + metodo) heredan el riesgo.
        self.assertEqual(graph.get_node("pkg/a.py::helper").risk_score, 0.9)  # type: ignore[union-attr]
        self.assertEqual(graph.get_node("pkg/a.py::Base").risk_score, 0.9)  # type: ignore[union-attr]
        # Un archivo sin score sigue en 0.0 (no se contamina).
        self.assertEqual(graph.get_node("pkg/b.py").risk_score, 0.0)  # type: ignore[union-attr]

    def test_profile_stored_before_build_is_applied(self) -> None:
        # Caso real del wiring: el grafo se crea sin profile y se construye perezosamente
        # DESPUES de recibirlo. El build debe heredar el module_risk_scores guardado.
        with tempfile.TemporaryDirectory() as tmp:
            inv = _make_mini_repo(Path(tmp))
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv
            )
            graph.update_learning_profile(_ProfileStub({"pkg/a.py": 0.75}))  # type: ignore[arg-type]
            graph.build_from_inventory()
        self.assertEqual(graph.get_node("pkg/a.py").risk_score, 0.75)  # type: ignore[union-attr]

    def test_propagated_risk_visible_in_view_c(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
            graph.update_learning_profile(_ProfileStub({"pkg/a.py": 0.9}))  # type: ignore[arg-type]
        self.assertIn("pkg/a.py", graph.transitive_risk_nodes(threshold=0.6))

    def test_none_profile_resets_scores_without_raising(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
            graph.update_learning_profile(_ProfileStub({"pkg/a.py": 0.9}))  # type: ignore[arg-type]
            graph.update_learning_profile(None)
        self.assertEqual(graph.get_node("pkg/a.py").risk_score, 0.0)  # type: ignore[union-attr]

    def test_public_readers_work_after_update(self) -> None:
        # GAP 2: los metodos publicos siguen funcionando tras update_learning_profile.
        with tempfile.TemporaryDirectory() as tmp:
            graph = self._graph(Path(tmp))
            graph.update_learning_profile(_ProfileStub({"pkg/a.py": 0.9}))  # type: ignore[arg-type]
        self.assertTrue(graph.is_ready())
        self.assertIsInstance(graph.stats(), dict)
        self.assertIsNotNone(graph.get_node("pkg/a.py"))
        self.assertIn("pkg/a.py", graph.get_dependencies(["pkg/b.py"], depth=1))
        self.assertIn("pkg/b.py", graph.get_dependents(["pkg/a.py"], depth=2))
        self.assertIn("pkg/a.py::helper", graph.get_call_chain("pkg/b.py::Child.run"))
        self.assertIn("pkg/a.py", graph.find_entry_points("helper base", []))
        nodes, _edges = graph.export_subgraph("pkg/a.py")
        self.assertTrue(nodes)
        self.assertIsInstance(graph.impact_surface(["pkg/a.py"]).risk_level, RiskLevel)


class TestReadLockingUnderMutation(unittest.TestCase):
    """GAP 2: ninguna lectura publica falla mientras corren update_files/update_learning_profile."""

    def test_readers_never_fail_during_concurrent_updates(self) -> None:
        import threading

        variants = [
            "from pkg.a import Base, helper\n\n\nclass Child(Base):\n    def run(self):\n        return helper()\n",
            (
                "from pkg.a import Base, helper\n\n\nclass Child(Base):\n    def run(self):\n        return helper()\n"
                "\n\ndef extra():\n    return helper()\n"
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inv = _make_mini_repo(root)
            graph = CodeKnowledgeGraph(
                backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv
            )
            graph.build_from_inventory()

            errors: list[BaseException] = []
            stop = threading.Event()

            def _mutate() -> None:
                try:
                    for i in range(60):
                        (root / "pkg" / "b.py").write_text(variants[i % 2], encoding="utf-8")
                        graph.update_file("pkg/b.py")
                        graph.update_learning_profile(_ProfileStub({"pkg/a.py": round(0.1 * (i % 9), 2)}))  # type: ignore[arg-type]
                except BaseException as exc:  # noqa: BLE001 - se reporta al hilo principal
                    errors.append(exc)
                finally:
                    stop.set()

            def _read() -> None:
                try:
                    while not stop.is_set():
                        self.assertIsInstance(graph.stats(), dict)
                        graph.get_node("pkg/a.py")
                        graph.get_dependents(["pkg/a.py"], depth=2)
                        graph.get_dependencies(["pkg/b.py"], depth=2)
                        graph.find_entry_points("helper", [])
                        graph.export_subgraph("pkg/a.py")
                        graph.get_call_chain("pkg/b.py::Child.run")
                        self.assertIsInstance(graph.impact_surface(["pkg/b.py"]).risk_level, RiskLevel)
                except BaseException as exc:  # noqa: BLE001 - se reporta al hilo principal
                    errors.append(exc)

            mutator = threading.Thread(target=_mutate)
            readers = [threading.Thread(target=_read) for _ in range(3)]
            mutator.start()
            for reader in readers:
                reader.start()
            mutator.join(timeout=30)
            for reader in readers:
                reader.join(timeout=30)

        self.assertEqual(errors, [], f"lecturas/mutaciones concurrentes fallaron: {errors!r}")
        self.assertTrue(graph.is_ready())


if __name__ == "__main__":
    unittest.main()
