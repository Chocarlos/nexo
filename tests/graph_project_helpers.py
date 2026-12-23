"""Helpers compartidos por los tests del grafo multi-lenguaje y de navegacion (Ola E)."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

from nexo.code_graph import CodeKnowledgeGraph, build_code_graph
from nexo.code_graph_contracts import GraphConfig
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager


def write_project(root: Path, files: Mapping[str, str]) -> None:
    (root / ".git").mkdir(parents=True, exist_ok=True)
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def build_graph(root: Path) -> tuple[CodeKnowledgeGraph, ProjectInventory]:
    context = ProjectContextManager(root, ".chatbot_data")
    inventory = ProjectInventory(
        project_context=context,
        index_file=context.profile.index_file,
        max_file_chars=20000,
    )
    inventory.refresh(force=True)
    graph = build_code_graph(GraphConfig(), inventory)
    assert graph is not None
    graph.build_timeout_seconds = 0  # sin tope de tiempo en tests
    graph.build_from_inventory()
    return graph, inventory


class TempProjectCase(unittest.TestCase):
    """Base: proyecto temporal con `.git` (los tests de inventario lo exigen) y limpieza garantizada."""

    def make_root(self) -> Path:
        root = Path(tempfile.mkdtemp(prefix="nexo-graph-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root


def edge_triples(graph: CodeKnowledgeGraph, kind: str) -> set[tuple[str, str]]:
    return {(edge.src, edge.dst) for edge in graph._edges if edge.kind.value == kind}
