"""AST extraction and node/edge indexes used by the code graph."""

from __future__ import annotations

import ast
import importlib.util
from collections import defaultdict
from typing import Any

from nexo.code_graph_contracts import EdgeKind, GraphBackend, GraphConfig, GraphEdge, GraphNode, NodeKind

_CALLS_CONFIDENCE = 0.7


def _norm(path: str) -> str:
    return path.replace("\\", "/")


def _path_to_module(path: str) -> str:
    """'nexo/validator.py' -> 'nexo.validator'; '.../__init__.py' -> paquete."""
    p = _norm(path)
    if not p.endswith(".py"):
        return ""
    p = p[: -len(".py")]
    if p.endswith("/__init__"):
        p = p[: -len("/__init__")]
    return p.replace("/", ".")


def _resolve_relative_module(path: str, level: int, module: str) -> str:
    """Resuelve un import relativo (`from ..pkg import x`) a un modulo absoluto dotted.

    Devuelve '' si el nivel se sale del arbol de paquetes. ``level`` es el numero de
    puntos: 1 = paquete del modulo actual, 2 = paquete padre, etc.
    """
    current = _path_to_module(path)
    if not current or level < 1:
        return ""
    is_init = _norm(path).endswith("/__init__.py") or _norm(path) == "__init__.py"
    parts = current.split(".")
    package_parts = parts if is_init else parts[:-1]
    up = level - 1
    if up > len(package_parts):
        return ""
    anchor = package_parts[: len(package_parts) - up] if up else list(package_parts)
    if module:
        anchor = anchor + module.split(".")
    return ".".join(anchor)


def _docstring_head(node: ast.AST) -> str | None:
    if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return None
    doc = ast.get_docstring(node, clean=True)
    if not doc:
        return None
    first = doc.strip().splitlines()[0].strip()
    return first[:200] or None


def _attr_or_name(node: ast.expr) -> str:
    """Nombre simple de un callee/base: ast.Name -> id, ast.Attribute -> attr."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def module_node_id(path: str) -> str:
    return _norm(path)


def func_node_id(path: str, name: str) -> str:
    return f"{_norm(path)}::{name}"


def method_node_id(path: str, class_name: str, method: str) -> str:
    return f"{_norm(path)}::{class_name}.{method}"


# ───────────────────────── Backends (paridad total) ─────────────────────────


class NetworkXBackend:
    """Backend basado en networkx.DiGraph; el DiGraph es perezoso (PJM#0260) para
    que comandos de solo-consulta no paguen el import de networkx en el arranque."""

    @property
    def _g(self) -> Any:
        g = self.__dict__.get("_g")
        if g is None:
            import networkx as nx  # local: solo se importa al primer uso real

            self._nx = nx
            g = self.__dict__["_g"] = nx.DiGraph()
        return g

    def add_node(self, node: GraphNode) -> None:
        self._g.add_node(node.id, path=node.path)

    def add_edge(self, edge: GraphEdge) -> None:
        # Guarda de paridad: solo aristas entre nodos existentes (evita nodos fantasma).
        if not (self._g.has_node(edge.src) and self._g.has_node(edge.dst)):
            return
        if self._g.has_edge(edge.src, edge.dst):
            self._g[edge.src][edge.dst]["kinds"].add(edge.kind)
        else:
            self._g.add_edge(edge.src, edge.dst, kinds={edge.kind})

    def has_node(self, node_id: str) -> bool:
        return bool(self._g.has_node(node_id))

    def _filter(self, kinds_attr: set[EdgeKind], kinds: tuple[EdgeKind, ...] | None) -> bool:
        return kinds is None or bool(kinds_attr.intersection(kinds))

    def neighbors_out(self, node_id: str, kinds: tuple[EdgeKind, ...] | None = None) -> list[str]:
        if not self._g.has_node(node_id):
            return []
        out: list[str] = []
        for dst in self._g.successors(node_id):
            if self._filter(self._g[node_id][dst]["kinds"], kinds):
                out.append(dst)
        return out

    def neighbors_in(self, node_id: str, kinds: tuple[EdgeKind, ...] | None = None) -> list[str]:
        if not self._g.has_node(node_id):
            return []
        out: list[str] = []
        for src in self._g.predecessors(node_id):
            if self._filter(self._g[src][node_id]["kinds"], kinds):
                out.append(src)
        return out

    def remove_nodes_by_path(self, path: str) -> None:
        target = _norm(path)
        doomed = [n for n, data in self._g.nodes(data=True) if (data or {}).get("path") == target]
        self._g.remove_nodes_from(doomed)

    def all_node_ids(self) -> list[str]:
        return list(self._g.nodes)

    def node_count(self) -> int:
        return int(self._g.number_of_nodes())

    def communities(self) -> list[list[str]]:
        if self._g.number_of_nodes() == 0:
            return []
        undirected = self._g.to_undirected()
        try:
            raw = self._nx.community.louvain_communities(undirected, seed=0)
        except Exception:  # pragma: no cover - depende de version networkx/grafo
            raw = list(self._nx.connected_components(undirected))
        return [sorted(str(node) for node in community) for community in raw if community]


class DictGraphBackend:
    """Backend de adyacencia en dict puro: fallback offline sin networkx.

    Paridad total con NetworkXBackend (mismos tests de traversal). Representacion:
    ``_node_paths`` (id -> path) y listas de adyacencia ``_out``/``_in`` por arista.
    """

    def __init__(self) -> None:
        self._node_paths: dict[str, str] = {}
        self._out: dict[str, list[tuple[str, EdgeKind]]] = defaultdict(list)
        self._in: dict[str, list[tuple[str, EdgeKind]]] = defaultdict(list)

    def add_node(self, node: GraphNode) -> None:
        self._node_paths[node.id] = node.path

    def add_edge(self, edge: GraphEdge) -> None:
        if edge.src not in self._node_paths or edge.dst not in self._node_paths:
            return
        if (edge.dst, edge.kind) not in self._out[edge.src]:
            self._out[edge.src].append((edge.dst, edge.kind))
        if (edge.src, edge.kind) not in self._in[edge.dst]:
            self._in[edge.dst].append((edge.src, edge.kind))

    def has_node(self, node_id: str) -> bool:
        return node_id in self._node_paths

    @staticmethod
    def _collect(pairs: list[tuple[str, EdgeKind]], kinds: tuple[EdgeKind, ...] | None) -> list[str]:
        seen: dict[str, None] = {}
        for other, kind in pairs:
            if kinds is None or kind in kinds:
                seen.setdefault(other, None)
        return list(seen)

    def neighbors_out(self, node_id: str, kinds: tuple[EdgeKind, ...] | None = None) -> list[str]:
        return self._collect(self._out.get(node_id, []), kinds)

    def neighbors_in(self, node_id: str, kinds: tuple[EdgeKind, ...] | None = None) -> list[str]:
        return self._collect(self._in.get(node_id, []), kinds)

    def remove_nodes_by_path(self, path: str) -> None:
        target = _norm(path)
        doomed = {n for n, p in self._node_paths.items() if p == target}
        if not doomed:
            return
        for node_id in doomed:
            self._node_paths.pop(node_id, None)
            self._out.pop(node_id, None)
            self._in.pop(node_id, None)
        for node_id in list(self._out):
            self._out[node_id] = [(d, k) for (d, k) in self._out[node_id] if d not in doomed]
        for node_id in list(self._in):
            self._in[node_id] = [(s, k) for (s, k) in self._in[node_id] if s not in doomed]

    def all_node_ids(self) -> list[str]:
        return list(self._node_paths)

    def node_count(self) -> int:
        return len(self._node_paths)

    def communities(self) -> list[list[str]]:
        groups: dict[str, list[str]] = defaultdict(list)
        for node_id, path in self._node_paths.items():
            parts = _norm(path).split("/")
            key = "/".join(parts[:2]) if len(parts) > 1 else parts[0]
            groups[key].append(node_id)
        return [sorted(nodes) for _, nodes in sorted(groups.items()) if nodes]


def select_graph_backend(config: GraphConfig) -> tuple[type[GraphBackend], str]:
    """Elige el backend del grafo y devuelve ``(clase, motivo)`` (el motivo va a /doctor)."""
    if config.backend_pref == "dict":
        return DictGraphBackend, "DictGraphBackend (forzado por config: backend_pref=dict)"
    try:  # find_spec localiza sin ejecutar: un `import networkx` aqui costaria ~0.4s por arranque de engine (PJM#0260)
        found = importlib.util.find_spec("networkx") is not None
    except ImportError:
        found = False
    if found:
        return NetworkXBackend, "NetworkXBackend (networkx disponible)"
    return DictGraphBackend, "DictGraphBackend (networkx no instalado; fallback offline)"


# ───────────────────────── Extractores AST ─────────────────────────


class ASTGraphExtractor:
    """Emite nodos MODULE/TEST + FUNCTION + CLASS + METHOD desde el AST de un archivo.

    NO emite GLOBAL (fuera de v1). Los nodos heredan ``risk_score`` del modulo.
    """

    def extract(self, *, path: str, tree: ast.Module, risk_score: float, is_test: bool) -> list[GraphNode]:
        path = _norm(path)
        nodes: list[GraphNode] = [
            GraphNode(
                id=module_node_id(path),
                kind=NodeKind.TEST if is_test else NodeKind.MODULE,
                path=path,
                name=path.rsplit("/", 1)[-1],
                lineno=1,
                risk_score=risk_score,
                docstring_head=_docstring_head(tree),
            )
        ]
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nodes.append(
                    GraphNode(
                        id=func_node_id(path, node.name),
                        kind=NodeKind.FUNCTION,
                        path=path,
                        name=node.name,
                        lineno=node.lineno,
                        risk_score=risk_score,
                        docstring_head=_docstring_head(node),
                    )
                )
            elif isinstance(node, ast.ClassDef):
                nodes.append(
                    GraphNode(
                        id=func_node_id(path, node.name),
                        kind=NodeKind.CLASS,
                        path=path,
                        name=node.name,
                        lineno=node.lineno,
                        risk_score=risk_score,
                        docstring_head=_docstring_head(node),
                    )
                )
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        nodes.append(
                            GraphNode(
                                id=method_node_id(path, node.name, member.name),
                                kind=NodeKind.METHOD,
                                path=path,
                                name=f"{node.name}.{member.name}",
                                lineno=member.lineno,
                                risk_score=risk_score,
                                docstring_head=_docstring_head(member),
                            )
                        )
        return nodes


class EdgeExtractor:
    """Emite IMPORTS / INHERITS / CALLS desde el AST de un archivo.

    CALLS es heuristico (confidence < 1.0): resuelve el callee primero contra
    simbolos del mismo modulo y luego contra nombres importados internos. No se
    promete precision de compilador (Python sin type-checker no la da).
    """

    def __init__(
        self,
        *,
        module_to_path: dict[str, str],
        funcs_by_module: dict[str, dict[str, str]],
        classes_by_module: dict[str, dict[str, str]],
    ) -> None:
        self._module_to_path = module_to_path
        self._funcs_by_module = funcs_by_module
        self._classes_by_module = classes_by_module

    def extract(self, *, path: str, tree: ast.Module) -> tuple[list[GraphEdge], set[str]]:
        """Devuelve (aristas, modulos_internos_importados). Lo segundo alimenta TESTED_BY."""
        path = _norm(path)
        src_module = module_node_id(path)
        edges: list[GraphEdge] = []
        imported_modules: set[str] = set()
        # Alias local -> node_id de un simbolo interno (para resolver CALLS sobre imports).
        alias_to_symbol: dict[str, str] = {}

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = self._module_to_path.get(alias.name)
                    if target:
                        edges.append(GraphEdge(src=src_module, dst=module_node_id(target), kind=EdgeKind.IMPORTS))
                        imported_modules.add(target)
            elif isinstance(node, ast.ImportFrom):
                # Resuelve tanto imports absolutos (`from nexo.x import y`) como
                # relativos (`from .base import y`, usados en nexo/llm_providers/*).
                if node.level:
                    base = _resolve_relative_module(path, node.level, node.module or "")
                else:
                    base = node.module or ""
                if not base:
                    continue
                base_target = self._module_to_path.get(base)
                if base_target:
                    edges.append(GraphEdge(src=src_module, dst=module_node_id(base_target), kind=EdgeKind.IMPORTS))
                    imported_modules.add(base_target)
                for alias in node.names:
                    sub = f"{base}.{alias.name}"
                    sub_target = self._module_to_path.get(sub)
                    local = alias.asname or alias.name
                    if sub_target:
                        edges.append(GraphEdge(src=src_module, dst=module_node_id(sub_target), kind=EdgeKind.IMPORTS))
                        imported_modules.add(sub_target)
                    elif base_target:
                        # `from nexo.x import foo` -> foo puede ser funcion/clase interna de x.
                        symbol = self._funcs_by_module.get(base_target, {}).get(
                            alias.name
                        ) or self._classes_by_module.get(base_target, {}).get(alias.name)
                        if symbol:
                            alias_to_symbol[local] = symbol

        edges.extend(self._inherits_edges(path, tree, alias_to_symbol))
        edges.extend(self._calls_edges(path, tree, alias_to_symbol))
        return edges, imported_modules

    def _inherits_edges(self, path: str, tree: ast.Module, alias_to_symbol: dict[str, str]) -> list[GraphEdge]:
        same_classes = self._classes_by_module.get(path, {})
        edges: list[GraphEdge] = []
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            child_id = func_node_id(path, node.name)
            for base in node.bases:
                base_name = _attr_or_name(base)
                if not base_name:
                    continue
                target = same_classes.get(base_name) or alias_to_symbol.get(base_name)
                if target and target != child_id:
                    edges.append(GraphEdge(src=child_id, dst=target, kind=EdgeKind.INHERITS))
        return edges

    def _calls_edges(self, path: str, tree: ast.Module, alias_to_symbol: dict[str, str]) -> list[GraphEdge]:
        same_funcs = self._funcs_by_module.get(path, {})
        edges: list[GraphEdge] = []
        seen: set[tuple[str, str]] = set()

        def emit_calls(caller_id: str, body: list[ast.stmt]) -> None:
            for sub in body:
                for inner in ast.walk(sub):
                    if not isinstance(inner, ast.Call):
                        continue
                    callee = _attr_or_name(inner.func)
                    if not callee:
                        continue
                    target = same_funcs.get(callee) or alias_to_symbol.get(callee)
                    if target and target != caller_id and (caller_id, target) not in seen:
                        seen.add((caller_id, target))
                        edges.append(
                            GraphEdge(src=caller_id, dst=target, kind=EdgeKind.CALLS, confidence=_CALLS_CONFIDENCE)
                        )

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                emit_calls(func_node_id(path, node.name), node.body)
            elif isinstance(node, ast.ClassDef):
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        emit_calls(method_node_id(path, node.name, member.name), member.body)
        return edges
