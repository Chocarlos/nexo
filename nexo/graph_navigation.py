"""Navegacion de codigo respaldada por el grafo (Ola E): definicion, referencias y simbolos.

El grafo ES el indice: no hay servidor LSP persistente ni subprocess. Las respuestas son honestas sobre su
alcance: la definicion se resuelve por nombre (mismo archivo > importado > global) y las referencias salen de
las aristas del grafo (llamadas, herencia, importadores), no de una busqueda textual exhaustiva. Cada
resultado lleva una ``confidence`` y un ``relation`` para que el modelo sepa cuanto fiarse.

Posiciones: ``line`` y ``column`` son 1-based (como los muestran editores y ``rg -n``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.code_graph_contracts import EdgeKind, GraphNode, NodeKind
from nexo.graph_file_metadata import relative_graph_path

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph

MAX_SOURCE_CHARS = 1_000_000
DEFAULT_LIMIT = 25
MAX_LIMIT = 100
_IDENTIFIER_RE = re.compile(r"[A-Za-z_$][\w$]*")
_SYMBOL_KINDS = (NodeKind.FUNCTION, NodeKind.CLASS, NodeKind.METHOD)

SAME_FILE_CONFIDENCE = 0.95
IMPORTED_CONFIDENCE = 0.9
TWO_HOP_CONFIDENCE = 0.7
GLOBAL_UNIQUE_CONFIDENCE = 0.5
GLOBAL_AMBIGUOUS_CONFIDENCE = 0.3
IMPORTER_CONFIDENCE = 0.5


@dataclass(frozen=True)
class NavLocation:
    path: str
    line: int
    name: str
    kind: str
    node_id: str
    confidence: float
    relation: str = ""  # "definition" | "calls" | "inherits" | "imports" | "tested_by"

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "line": self.line,
            "name": self.name,
            "kind": self.kind,
            "id": self.node_id,
            "confidence": round(self.confidence, 2),
            "relation": self.relation,
        }


def _location(node: GraphNode, confidence: float, relation: str = "") -> NavLocation:
    return NavLocation(
        path=node.path,
        line=node.lineno or 1,
        name=node.name,
        kind=node.kind.value,
        node_id=node.id,
        confidence=confidence,
        relation=relation,
    )


class GraphNavigator:
    """Consultas de navegacion sobre un ``CodeKnowledgeGraph`` listo."""

    def __init__(
        self,
        graph: CodeKnowledgeGraph,
        project_root: Path | None = None,
        *,
        read_source: Callable[[str], str | None] | None = None,
    ) -> None:
        self._graph = graph
        self._root = Path(project_root).resolve() if project_root is not None else graph.workspace_root
        self._read_source = read_source or self._read_workspace_source

    # --- API ---------------------------------------------------------------

    def ready(self) -> bool:
        return self._graph.is_ready()

    def document_symbols(self, path: str) -> tuple[NavLocation, ...]:
        nodes = [node for node in self._graph.nodes_in_path(path) if node.kind in _SYMBOL_KINDS]
        return tuple(_location(node, 1.0, "definition") for node in nodes)

    def workspace_symbols(self, query: str, limit: int = DEFAULT_LIMIT) -> tuple[NavLocation, ...]:
        found = self._graph.search_symbols(query, limit=self._clamp(limit))
        return tuple(
            _location(node, 1.0 if node.name.casefold() == query.strip().casefold() else 0.8) for node in found
        )

    def goto_definition(self, path: str, line: int, column: int = 1) -> tuple[NavLocation, ...]:
        """Definicion(es) del simbolo bajo (linea, columna); vacio si no hay un identificador resoluble."""
        token = self._token_at(path, line, column)
        if not token:
            return ()
        own = self._definition_here(path, line, token)
        if own is not None:
            return (_location(own, 1.0, "definition"),)
        return self._resolve_name(path, token)

    def find_references(
        self,
        symbol_or_path: str,
        line: int = 0,
        column: int = 0,
        *,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[NavLocation, ...]:
        """Referencias derivadas del grafo: quien llama, hereda o importa lo definido."""
        cap = self._clamp(limit)
        targets = self._reference_targets(symbol_or_path, line, column)
        results: list[NavLocation] = []
        seen: set[tuple[str, str]] = set()

        def add(location: NavLocation) -> None:
            key = (location.node_id, location.relation)
            if key not in seen:
                seen.add(key)
                results.append(location)

        for target in targets:
            for edge in self._graph.edges_of(target.id, direction="in", kinds=(EdgeKind.CALLS, EdgeKind.INHERITS)):
                source = self._graph.get_node(edge.src)
                if source is not None:
                    add(_location(source, edge.confidence, edge.kind.value))
            # Los ids de modulo son la ruta del archivo: quien importa el archivo que define el simbolo...
            for edge in self._graph.edges_of(target.path, direction="in", kinds=(EdgeKind.IMPORTS,)):
                source = self._graph.get_node(edge.src)
                if source is not None:
                    add(_location(source, min(edge.confidence, IMPORTER_CONFIDENCE), edge.kind.value))
            # ...y los tests que lo cubren (TESTED_BY va del archivo fuente al test).
            for edge in self._graph.edges_of(target.path, direction="out", kinds=(EdgeKind.TESTED_BY,)):
                covering = self._graph.get_node(edge.dst)
                if covering is not None:
                    add(_location(covering, edge.confidence, edge.kind.value))
        results.sort(key=lambda item: (-item.confidence, item.path, item.line, item.relation))
        return tuple(results[:cap])

    # --- resolucion --------------------------------------------------------

    def _definition_here(self, path: str, line: int, token: str) -> GraphNode | None:
        for node in self._graph.nodes_in_path(path):
            if node.kind in _SYMBOL_KINDS and node.lineno == line and node.name.rsplit(".", 1)[-1] == token:
                return node
        return None

    def _resolve_name(self, path: str, name: str) -> tuple[NavLocation, ...]:
        found: dict[str, NavLocation] = {}

        def collect(candidates: list[GraphNode], confidence: float) -> None:
            for node in candidates:
                found.setdefault(node.id, _location(node, confidence, "definition"))

        by_name = self._graph.symbols_named(name)
        collect([node for node in by_name if node.path == _norm(path)], SAME_FILE_CONFIDENCE)
        if not found:
            direct = set(self._graph.imported_paths(path))
            collect([node for node in by_name if node.path in direct], IMPORTED_CONFIDENCE)
            if not found:
                two_hop = {hop for imported in direct for hop in self._graph.imported_paths(imported)} - direct
                collect([node for node in by_name if node.path in two_hop], TWO_HOP_CONFIDENCE)
        if not found and by_name:
            confidence = GLOBAL_UNIQUE_CONFIDENCE if len(by_name) == 1 else GLOBAL_AMBIGUOUS_CONFIDENCE
            collect(by_name[:10], confidence)
        return tuple(sorted(found.values(), key=lambda item: (-item.confidence, item.path, item.line)))

    def _reference_targets(self, symbol_or_path: str, line: int, column: int) -> list[GraphNode]:
        target = symbol_or_path.strip()
        if not target:
            return []
        direct = self._graph.get_node(_norm(target))  # "ruta" o "ruta::Simbolo"
        if direct is not None and line <= 0:
            return [direct]
        if line > 0:
            return [
                node
                for location in self.goto_definition(target, line, column or 1)
                if (node := self._graph.get_node(location.node_id)) is not None
            ][:3]
        return self._graph.symbols_named(target)[:5]

    # --- lectura -----------------------------------------------------------

    def _token_at(self, path: str, line: int, column: int) -> str:
        source = self._read_source(path)
        if not source or line < 1:
            return ""
        lines = source.splitlines()
        if line > len(lines):
            return ""
        text = lines[line - 1]
        position = max(0, column - 1)
        matches = list(_IDENTIFIER_RE.finditer(text))
        for match in matches:
            if match.start() <= position <= match.end():
                return match.group(0)
        if matches and position >= len(text):
            return matches[-1].group(0)
        return ""

    def _read_workspace_source(self, path: str) -> str | None:
        relative = relative_graph_path(_norm(path))
        if relative is None or self._root is None:
            return None
        try:
            resolved = (self._root / relative).resolve()
            resolved.relative_to(self._root)
            if (self._root / relative).resolve() != resolved or not resolved.is_file():
                return None
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError, RuntimeError):
            return None
        return text if len(text) <= MAX_SOURCE_CHARS else None

    @staticmethod
    def _clamp(limit: int) -> int:
        try:
            return max(1, min(int(limit), MAX_LIMIT))
        except (TypeError, ValueError):
            return DEFAULT_LIMIT


def _norm(path: str) -> str:
    return path.replace("\\", "/")


def as_int(value: object, default: int = 0) -> int:
    """Entero tolerante para argumentos que llegan del modelo (pueden venir como texto)."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


_NAVIGATION_NOTES = {
    "goto_definition": "Definicion resuelta por nombre (mismo archivo > importado > global); revisa 'confidence'.",
    "find_references": (
        "Referencias derivadas del grafo (llamadas, herencia, importadores): no es una busqueda textual "
        "exhaustiva; complementa con search_repo si falta algo."
    ),
    "workspace_symbols": "Coincidencias por nombre en el grafo de codigo (exacto > prefijo > subcadena).",
    "document_symbols": "Simbolos del archivo segun el grafo de codigo.",
}
MAX_RENDERED_LINES = 40


def render_locations(name: str, locations: tuple[NavLocation, ...]) -> tuple[str, dict[str, object]]:
    """(texto para el modelo, datos estructurados) de un resultado de navegacion."""
    note = _NAVIGATION_NOTES.get(name, "")
    if not locations:
        return (
            f"Sin resultados en el grafo de codigo. {note}".strip(),
            {"results": [], "count": 0, "note": note},
        )
    lines = [
        f"{item.path}:{item.line}  {item.kind} {item.name}"
        + (f"  [{item.relation}]" if item.relation and item.relation != "definition" else "")
        + (f"  (confianza {item.confidence:.2f})" if item.confidence < 1.0 else "")
        for item in locations[:MAX_RENDERED_LINES]
    ]
    if len(locations) > MAX_RENDERED_LINES:
        lines.append(f"... {len(locations) - MAX_RENDERED_LINES} mas")
    return "\n".join(lines), {
        "results": [item.to_dict() for item in locations],
        "count": len(locations),
        "note": note,
    }
