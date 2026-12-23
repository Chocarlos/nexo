"""Graph layer de Nexo: sustrato compartido + vista A + vista C.

Implementa la extraccion AST -> nodos/aristas, dos backends con paridad
(networkx preferido, dict como fallback offline), construccion desde el inventario
(fuente de verdad), persistencia round-trip a graph.json, consultas estructurales,
impacto pre-patch e incremental sync.

Invariantes (restriccion raiz del sprint map): el grafo es un acelerador y un
guardia, nunca un bloqueante. Si networkx falta -> DictGraphBackend. Si un archivo
no parsea -> se degrada a un nodo MODULE y se continua. La construccion es
sincrona y serializada con un RLock (threading, NO asyncio).
"""

from __future__ import annotations

import ast
import hashlib
import logging
import os
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.chunker import parse_python_source
from nexo.code_graph_contracts import (
    EdgeKind,
    GraphBackend,
    GraphConfig,
    GraphEdge,
    GraphNode,
    ImpactReport,
    NodeKind,
    RiskLevel,
)
from nexo.code_graph_indexers import ASTGraphExtractor as ASTGraphExtractor
from nexo.code_graph_indexers import DictGraphBackend as DictGraphBackend
from nexo.code_graph_indexers import EdgeExtractor as EdgeExtractor
from nexo.code_graph_indexers import NetworkXBackend as NetworkXBackend
from nexo.code_graph_indexers import _norm, _path_to_module
from nexo.code_graph_indexers import func_node_id as func_node_id
from nexo.code_graph_indexers import method_node_id as method_node_id
from nexo.code_graph_indexers import module_node_id as module_node_id
from nexo.code_graph_indexers import select_graph_backend as select_graph_backend
from nexo.code_graph_queries import _DEP_EDGE_KINDS, call_chain, dependency_path, traverse_paths
from nexo.code_graph_ts import (
    TsAliases,
    TsEdgeBuilder,
    TsFileFacts,
    build_ts_nodes,
    extract_ts_facts,
    is_ts_path,
    language_family,
    mirror_edges,
    parse_tsconfig_aliases,
    tree_sitter_available,
    unavailable_reason,
)
from nexo.storage import atomic_write_json

if TYPE_CHECKING:
    from nexo.inventory import ProjectInventory
    from nexo.learning import LearningProfile

LOGGER = logging.getLogger(__name__)
DEFAULT_GRAPH_AUTOBUILD = True
DEFAULT_GRAPH_BUILD_TIMEOUT_SECONDS = 20.0


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip() not in {"0", "false", "False", "no", "NO"}


def _float_env(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


GRAPH_SCHEMA_VERSION = 1
_TESTED_BY_CONFIDENCE = 0.8


# ───────────────────────── helpers de normalizacion / AST ─────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _content_hash(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8", errors="replace")).hexdigest()


_TS_TEST_NAME_RE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
_TSCONFIG_NAME_RE = re.compile(r"^(?:ts|js)config(?:\.[\w-]+)?\.json$")


def _is_test_path(path: str) -> bool:
    p = _norm(path)
    name = p.rsplit("/", 1)[-1]
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or p.startswith("tests/")
        or "/tests/" in p
        or bool(_TS_TEST_NAME_RE.search(name))  # Foo.test.tsx / foo.spec.ts
        or "/__tests__/" in p
    )


# ───────────────────────── Sustrato: CodeKnowledgeGraph ─────────────────────────


class CodeKnowledgeGraph:
    """Sustrato compartido por las vistas A, C y B.

    Mantiene el registro autoritativo de nodos/aristas (para persistencia y para
    enriquecer resultados) y delega la traversal en un GraphBackend intercambiable.
    Toda mutacion se serializa con un RLock (consistente con el runtime threading).
    """

    def __init__(
        self,
        *,
        backend: GraphBackend,
        config: GraphConfig,
        inventory: ProjectInventory | None = None,
        learning_profile: LearningProfile | None = None,
        backend_reason: str = "",
        storage_dir: Path | None = None,
        autobuild: bool = DEFAULT_GRAPH_AUTOBUILD,
        build_timeout_seconds: float = DEFAULT_GRAPH_BUILD_TIMEOUT_SECONDS,
    ) -> None:
        self.backend = backend
        self.config = config
        self._inventory = inventory
        self._learning_profile = learning_profile
        self.backend_reason = backend_reason
        self._storage_dir = storage_dir
        self.autobuild = autobuild
        self.build_timeout_seconds = build_timeout_seconds
        self._lock = threading.RLock()
        self._built = False
        self._truncated = False
        self._nodes: dict[str, GraphNode] = {}
        self._edges: list[GraphEdge] = []
        self._edge_keys: set[tuple[str, str, EdgeKind]] = set()  # dedup del registro autoritativo
        self._file_hashes: dict[str, str] = {}
        self._file_line_counts: dict[str, int] = {}
        self._loc_ceilings: dict[str, int] = {}
        self._built_at = ""
        self._build_thread: threading.Thread | None = None
        self._build_aborted = False  # True si el build se corto por timeout
        self._updates_since_save = 0
        # Version de la ESTRUCTURA (nodos/aristas): las comunidades solo dependen de ella, asi que se
        # calculan una vez por version y no en cada snapshot/consulta (NEXO-4pb.10: 1,6 s por llamada).
        self._structure_version = 0
        self._communities_cache: tuple[int, list[list[str]], bool] | None = None
        # Ola E: re-exports/default de los archivos TS/JS indexados (seguir barriles en updates
        # incrementales sin re-parsear todo) y alias de tsconfig. Vacios si tree-sitter no esta.
        self._ts_lite: dict[str, TsFileFacts] = {}
        self._ts_aliases: TsAliases | None = None

    # --- Estado ---------------------------------------------------------------

    def is_ready(self) -> bool:
        """True solo si el grafo esta construido y tiene nodos (cortocircuito seguro)."""
        return self._built and self.backend.node_count() > 0

    @property
    def truncated(self) -> bool:
        return self._truncated

    def node_count(self) -> int:
        return self.backend.node_count()

    def edge_count(self) -> int:
        return len(self._edges)

    def stats(self) -> dict[str, object]:
        # A proposito NO adquiere self._lock: stats() debe poder observar un build EN
        # CURSO (que mantiene el lock hasta ~build_timeout) para reportar building=True.
        # Bloquear aqui haria que el indicador de progreso nunca se viera. En su lugar
        # toma un snapshot atomico de _edges (consistente, sin observar estado intermedio
        # de la iteracion) — opcion explicitamente avalada por el contrato del gap.
        edges_snapshot = list(self._edges)
        by_kind: dict[str, int] = defaultdict(int)
        for edge in edges_snapshot:
            by_kind[edge.kind.value] += 1
        build_thread = self._build_thread
        files_by_language: dict[str, int] = defaultdict(int)
        for node in list(self._nodes.values()):
            if node.kind in (NodeKind.MODULE, NodeKind.TEST):
                files_by_language[language_family(node.path) or "other"] += 1
        return {
            "files_by_language": dict(sorted(files_by_language.items())),
            "ts_support": self._ts_support_label(),
            "backend": type(self.backend).__name__,
            "backend_reason": self.backend_reason,
            "ready": self.is_ready(),
            "node_count": self.node_count(),
            "edge_count": len(edges_snapshot),
            "edges_by_kind": dict(sorted(by_kind.items())),
            "truncated": self._truncated,
            "build_aborted": self._build_aborted,
            "building": build_thread is not None and build_thread.is_alive(),
            "built_at": self._built_at,
            "files_tracked": len(self._file_hashes),
        }

    @staticmethod
    def _ts_enabled() -> bool:
        """TS/JS se indexa si tree-sitter esta instalado y el operador no lo apago (NEXO_GRAPH_TS_ENABLED=0)."""
        return _bool_env("NEXO_GRAPH_TS_ENABLED", True) and tree_sitter_available()

    @classmethod
    def _ts_support_label(cls) -> str:
        if not _bool_env("NEXO_GRAPH_TS_ENABLED", True):
            return "desactivado (NEXO_GRAPH_TS_ENABLED=0)"
        return "activo" if tree_sitter_available() else unavailable_reason()

    @property
    def workspace_root(self) -> Path | None:
        context = getattr(self._inventory, "project_context", None)
        root = getattr(getattr(context, "profile", None), "root_path", None)
        return Path(root).resolve() if isinstance(root, (str, Path)) else None

    def _communities_state(self) -> tuple[list[list[str]], bool]:
        """(comunidades, backend las soporta) de la version actual de la estructura (con el lock tomado).

        El backend se ejecuta UNA vez por version: el mismo resultado alimenta el detector y la bandera de
        disponibilidad (antes cada estado HTTP/bridge volvia a ejecutar Louvain solo para saber si existia).
        """
        from nexo.graphrag import GraphCommunityDetector

        cached = self._communities_cache
        if cached is None or cached[0] != self._structure_version:
            supported, raw = False, []
            probe = getattr(self.backend, "communities", None)
            if callable(probe):
                try:
                    raw, supported = probe(), True
                except (
                    Exception
                ):  # NotImplementedError y fallos del backend: sin soporte, queda el respaldo por directorio
                    raw, supported = [], False
            cached = (
                self._structure_version,
                GraphCommunityDetector().detect(self, backend_communities=raw if supported else []),
                supported,
            )
            self._communities_cache = cached
        # Copia: quien consume el snapshot nunca muta la cache compartida.
        return [list(group) for group in cached[1]], cached[2]

    def communities_supported(self) -> bool:
        """True si el backend calcula comunidades; no repite el calculo si la estructura no cambio."""
        with self._lock:
            return self._communities_state()[1]

    def _degrees(self) -> dict[str, int]:
        degree: dict[str, int] = defaultdict(int)
        for edge in self._edges:
            degree[edge.src] += 1
            degree[edge.dst] += 1
        return degree

    def export_snapshot(
        self, *, max_nodes: int = 2000, max_edges: int = 8000, include_communities: bool = True
    ) -> tuple[tuple[GraphNode, ...], tuple[GraphEdge, ...], dict[str, object], bool]:
        """Bounded, consistent view; callers never inspect mutable graph internals.

        Cuando el tope recorta, los modulos van primero y dentro de cada grupo mandan los mas conectados
        (antes: orden alfabetico, que dejaba fuera todo el proyecto desde la mitad del alfabeto). Las
        consultas que no necesitan comunidades pasan ``include_communities=False``.
        """
        node_cap = max(1, min(int(max_nodes), 2000))
        edge_cap = max(1, min(int(max_edges), 8000))
        with self._lock:
            degree = self._degrees()
            ordered = sorted(
                self._nodes.values(), key=lambda node: (node.kind.value != "module", -degree.get(node.id, 0), node.id)
            )
            nodes = tuple(ordered[:node_cap])
            selected = {node.id for node in nodes}
            edges = [edge for edge in self._edges if edge.src in selected and edge.dst in selected]
            stats = self.stats()
            stats["file_line_counts"] = {
                path: self._file_line_counts[path]
                for path in {node.path for node in nodes}
                if path in self._file_line_counts
            }
            stats["loc_ceilings"] = dict(self._loc_ceilings)
            stats["communities"] = self._communities_state()[0] if include_communities else []
            return nodes, tuple(edges[:edge_cap]), stats, len(nodes) < len(ordered) or len(edges) > edge_cap

    def top_connected(self, limit: int = 5) -> list[tuple[GraphNode, int]]:
        """Modulos con mas relaciones con OTROS archivos (imports y llamadas agregados por archivo).

        Excluye tests y las relaciones internas de un mismo archivo; desempata por ruta (determinista).
        """
        with self._lock:
            if not self.is_ready():
                return []
            by_path: dict[str, int] = defaultdict(int)
            for edge in self._edges:
                if edge.kind not in _DEP_EDGE_KINDS:
                    continue
                src, dst = self._nodes.get(edge.src), self._nodes.get(edge.dst)
                if src is None or dst is None or src.path == dst.path:
                    continue
                by_path[src.path] += 1
                by_path[dst.path] += 1
            modules = {node.path: node for node in self._nodes.values() if node.kind is NodeKind.MODULE}
            ranked = sorted(
                ((count, path) for path, count in by_path.items() if path in modules),
                key=lambda item: (-item[0], item[1]),
            )
            return [(modules[path], count) for count, path in ranked[: max(1, int(limit))]]

    def get_node(self, node_id: str) -> GraphNode | None:
        # Lock en lectura: un get durante update_files (pop + re-add) no debe observar
        # el hueco transitorio. RLock -> reentra sin problema con el build del mismo hilo.
        with self._lock:
            return self._nodes.get(node_id)

    # --- Consultas de navegacion (Ola E; las usa nexo.graph_navigation) ---------

    def nodes_in_path(self, path: str) -> list[GraphNode]:
        """Nodos de un archivo ordenados por linea (modulo primero)."""
        target = _norm(path)
        with self._lock:
            found = [node for node in self._nodes.values() if node.path == target]
        return sorted(found, key=lambda node: (node.kind not in (NodeKind.MODULE, NodeKind.TEST), node.lineno or 0))

    def symbols_named(self, name: str) -> list[GraphNode]:
        """Simbolos (funcion/clase/metodo) cuyo nombre es exactamente ``name`` (o el del metodo sin clase)."""
        with self._lock:
            found = [
                node
                for node in self._nodes.values()
                if node.kind in (NodeKind.FUNCTION, NodeKind.CLASS, NodeKind.METHOD)
                and (node.name == name or node.name.rsplit(".", 1)[-1] == name)
            ]
        return sorted(found, key=lambda node: (node.path, node.lineno or 0))

    def search_symbols(self, query: str, limit: int = 25) -> list[GraphNode]:
        """Busqueda por nombre: exacto > prefijo > subcadena (sin distinguir mayusculas); determinista."""
        needle = query.strip().casefold()
        if not needle:
            return []
        ranked: list[tuple[int, int, str, int, GraphNode]] = []
        with self._lock:
            for node in self._nodes.values():
                if node.kind not in (NodeKind.FUNCTION, NodeKind.CLASS, NodeKind.METHOD):
                    continue
                plain = node.name.rsplit(".", 1)[-1].casefold()
                full = node.name.casefold()
                if plain == needle or full == needle:
                    rank = 0
                elif plain.startswith(needle) or full.startswith(needle):
                    rank = 1
                elif needle in full:
                    rank = 2
                else:
                    continue
                ranked.append((rank, len(node.name), node.path, node.lineno or 0, node))
        ranked.sort(key=lambda item: item[:4])
        return [item[4] for item in ranked[: max(1, int(limit))]]

    def edges_of(self, node_id: str, *, direction: str, kinds: tuple[EdgeKind, ...]) -> list[GraphEdge]:
        """Aristas del registro autoritativo (con confianza) que entran ('in') o salen ('out') de un nodo."""
        with self._lock:
            if direction == "in":
                found = [edge for edge in self._edges if edge.dst == node_id and edge.kind in kinds]
            else:
                found = [edge for edge in self._edges if edge.src == node_id and edge.kind in kinds]
        return sorted(found, key=lambda edge: (edge.kind.value, edge.src, edge.dst))

    def imported_paths(self, path: str) -> list[str]:
        """Archivos que ``path`` importa (aristas IMPORTS salientes del modulo), ordenados."""
        module = module_node_id(path)
        with self._lock:
            targets = {
                node.path
                for edge in self._edges
                if edge.src == module and edge.kind is EdgeKind.IMPORTS and (node := self._nodes.get(edge.dst))
            }
        return sorted(targets)

    def update_learning_profile(self, profile: LearningProfile | None) -> None:
        """Propaga un LearningProfile fresco al grafo en runtime (cierre del GAP 1).

        El grafo real wireado en Nexo se construye antes de que exista el LearningProfile,
        asi que sin esta API GraphNode.risk_score/transitive_risk se quedan en 0.0. Aqui:
          - se guarda ``profile`` para que un build/update_files POSTERIOR (perezoso o en
            background) herede ``module_risk_scores`` desde el inicio;
          - si el grafo YA tiene nodos, se refresca ``GraphNode.risk_score`` in-place SIN
            reconstruir (GraphNode es frozen -> ``dataclasses.replace``). El backend solo
            guarda id/path, no risk_score, asi que basta con actualizar ``self._nodes``.

        Serializado con el RLock. Garantia 'acelerador, nunca bloqueante': cualquier fallo
        se traga y degrada — nunca se propaga al caller (vive en el refresh de learning,
        un path no critico).
        """
        try:
            with self._lock:
                self._learning_profile = profile
                if not self._nodes:
                    return  # build perezoso aun no ocurrio; el profile guardado se aplicara al construir
                scores = profile.module_risk_scores if profile is not None else {}
                for node_id, node in list(self._nodes.items()):
                    new_score = float(scores.get(node.path, 0.0))
                    if new_score != node.risk_score:
                        self._nodes[node_id] = replace(node, risk_score=new_score)
        except Exception:  # noqa: BLE001 - el grafo nunca tumba el refresh de learning
            LOGGER.warning("Graph layer: update_learning_profile fallo; se ignora (no critico).")

    # --- Construccion (Sprint 1) ----------------------------------------------

    def build_from_inventory(self, inventory: ProjectInventory | None = None) -> None:
        inv = inventory or self._inventory
        if inv is None:
            raise ValueError("build_from_inventory requiere un ProjectInventory (fuente de verdad).")
        with self._lock:
            self._reset()
            root = inv.project_context.profile.root_path
            risk_scores = self._learning_profile.module_risk_scores if self._learning_profile else {}
            # Tope de tiempo: si el build excede el presupuesto, se aborta y is_ready()
            # queda False -> fallback a BFS. El grafo nunca debe colgar el arranque.
            deadline = time.monotonic() + self.build_timeout_seconds if self.build_timeout_seconds > 0 else None

            def _over_budget() -> bool:
                if deadline is not None and time.monotonic() > deadline:
                    self._build_aborted = True
                    return True
                return False

            # Pase 0: leer + parsear los .py (y, con tree-sitter, los .ts/.tsx/.js/.jsx) del inventario
            # una sola vez.
            parsed: dict[str, ast.Module] = {}
            ts_enabled = self._ts_enabled()
            ts_parsed: dict[str, TsFileFacts | None] = {}
            ts_config_texts: dict[str, str] = {}
            for entry in inv.snapshot.files:
                if _over_budget():
                    break
                path = _norm(entry.path)
                if ts_enabled and _TSCONFIG_NAME_RE.match(path.rsplit("/", 1)[-1]):
                    config_text = self._read_source(root, path)
                    self._file_line_counts.pop(path, None)
                    if config_text is not None:
                        ts_config_texts[path] = config_text
                    continue
                is_python = path.endswith(".py")
                if not is_python and not (ts_enabled and is_ts_path(path)):
                    continue
                source = self._read_source(root, path)
                if source is None:
                    continue
                self._file_hashes[path] = _content_hash(source)
                if not is_python:
                    ts_parsed[path] = extract_ts_facts(path, source)  # None = degradado a nodo MODULE
                    continue
                tree = parse_python_source(source)
                if tree is not None:
                    parsed[path] = tree
                else:
                    # Degradacion con gracia: emitir solo el nodo MODULE y seguir.
                    self._add_node(
                        GraphNode(
                            id=module_node_id(path),
                            kind=NodeKind.TEST if _is_test_path(path) else NodeKind.MODULE,
                            path=path,
                            name=path.rsplit("/", 1)[-1],
                            lineno=1,
                            risk_score=float(risk_scores.get(path, 0.0)),
                        )
                    )

            # Pase 1: nodos.
            node_extractor = ASTGraphExtractor()
            for path, tree in parsed.items():
                if _over_budget():
                    break
                risk = float(risk_scores.get(path, 0.0))
                for node in node_extractor.extract(path=path, tree=tree, risk_score=risk, is_test=_is_test_path(path)):
                    if not self._add_node(node):
                        break  # tope max_nodes alcanzado
                if self._truncated:
                    break
            for path, facts in ts_parsed.items():
                if self._truncated or _over_budget():
                    break
                for node in build_ts_nodes(
                    path,
                    facts,
                    risk_score=float(risk_scores.get(path, 0.0)),
                    is_test=_is_test_path(path),
                    module_id=module_node_id(path),
                ):
                    if not self._add_node(node):
                        break  # tope max_nodes alcanzado

            # Indices para resolucion de aristas (con todos los nodos ya presentes).
            module_to_path = {_path_to_module(p): p for p in parsed if _path_to_module(p)}
            funcs_by_module, classes_by_module = self._symbol_indices()

            # Pase 2: aristas (IMPORTS/INHERITS/CALLS) + TESTED_BY.
            edge_extractor = EdgeExtractor(
                module_to_path=module_to_path,
                funcs_by_module=funcs_by_module,
                classes_by_module=classes_by_module,
            )
            imports_by_test: dict[str, set[str]] = {}
            for path, tree in parsed.items():
                if _over_budget():
                    break
                edges, imported = edge_extractor.extract(path=path, tree=tree)
                for edge in edges:
                    self._add_edge(edge)
                if _is_test_path(path):
                    imports_by_test[path] = imported
            self._add_tested_by_edges(parsed, imports_by_test)
            if ts_parsed:
                self._build_ts_edges(ts_parsed, ts_config_texts, funcs_by_module, classes_by_module, _over_budget)

            # Si el build se aborto por timeout, NO se marca listo: is_ready()=False
            # -> el pipeline/patcher caen al BFS/risk-policy. Nunca cuelga el arranque.
            if self._build_aborted:
                LOGGER.warning(
                    "Graph layer: build abortado por timeout (%.1fs); queda en fallback.",
                    self.build_timeout_seconds,
                )
                return
            self._built = True
            self._built_at = _now_iso()
            LOGGER.info(
                "Graph layer construido: %d nodos, %d aristas (truncated=%s, %s)",
                self.node_count(),
                self.edge_count(),
                self._truncated,
                type(self.backend).__name__,
            )

    def _read_source(self, root: Path, path: str) -> str | None:
        from nexo.graph_file_metadata import CEILING_FILE, relative_graph_path, static_loc_ceilings

        relative = relative_graph_path(path)
        if relative is None:
            return None
        try:
            resolved = (root / relative).resolve()
            resolved.relative_to(root.resolve())
            source = resolved.read_text(encoding="utf-8", errors="replace")
            if (root / relative).resolve() != resolved:
                return None
            if len(source) <= 1_000_000:
                self._file_line_counts[path] = len(source.splitlines())
            else:
                self._file_line_counts.pop(path, None)
            if relative == CEILING_FILE:
                self._loc_ceilings = static_loc_ceilings(source) if len(source) <= 1_000_000 else {}
            return source
        except (OSError, ValueError, RuntimeError):
            return None

    def _reset(self) -> None:
        self._structure_version += 1
        self.backend = type(self.backend)()
        self._nodes.clear()
        self._edges.clear()
        self._edge_keys.clear()
        self._file_hashes.clear()
        self._file_line_counts.clear()
        self._loc_ceilings.clear()
        self._built = False
        self._truncated = False
        self._build_aborted = False
        self._ts_lite = {}
        self._ts_aliases = None

    def _add_node(self, node: GraphNode) -> bool:
        """Agrega un nodo respetando max_nodes. Devuelve False si se alcanzo el tope."""
        if node.id in self._nodes:
            return True
        if len(self._nodes) >= self.config.max_nodes:
            self._truncated = True
            return False
        self._nodes[node.id] = node
        self._structure_version += 1
        self.backend.add_node(node)
        return True

    def _add_edge(self, edge: GraphEdge) -> None:
        if edge.src not in self._nodes or edge.dst not in self._nodes:
            return
        key = (edge.src, edge.dst, edge.kind)
        if key in self._edge_keys:
            return  # dedup: no inflar _edges/edge_count/persistencia (los backends ya deduplican)
        self._edge_keys.add(key)
        self._edges.append(edge)
        self._structure_version += 1
        self.backend.add_edge(edge)

    def _symbol_indices(self) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        funcs: dict[str, dict[str, str]] = defaultdict(dict)
        classes: dict[str, dict[str, str]] = defaultdict(dict)
        for node in self._nodes.values():
            if node.kind is NodeKind.FUNCTION:
                funcs[node.path][node.name] = node.id
            elif node.kind is NodeKind.METHOD:
                funcs[node.path][node.name.split(".", 1)[-1]] = node.id
            elif node.kind is NodeKind.CLASS:
                classes[node.path][node.name] = node.id
        return funcs, classes

    def _add_tested_by_edges(self, parsed: dict[str, ast.Module], imports_by_test: dict[str, set[str]]) -> None:
        # Por convencion de nombre: tests/test_foo.py -> modulos cuyo stem == foo.
        stem_to_modules: dict[str, list[str]] = defaultdict(list)
        for path in parsed:
            if _is_test_path(path):
                continue
            stem = path.rsplit("/", 1)[-1][: -len(".py")]
            stem_to_modules[stem].append(path)

        for test_path in (p for p in parsed if _is_test_path(p)):
            test_node = module_node_id(test_path)
            targets: set[str] = set(imports_by_test.get(test_path, set()))
            stem = test_path.rsplit("/", 1)[-1][: -len(".py")]
            if stem.startswith("test_"):
                # La convencion de nombre solo se aplica si el stem es INEQUIVOCO
                # (un unico modulo lo lleva). Con stems duplicados (p.ej. storage,
                # jobs en nexo/ y nexo/runtime/) generaria falsos positivos;
                # ahi mandan los imports reales del test.
                stem_matches = stem_to_modules.get(stem[len("test_") :], [])
                if len(stem_matches) == 1:
                    targets.update(stem_matches)
            for target in targets:
                self._add_edge(
                    GraphEdge(
                        src=module_node_id(target),
                        dst=test_node,
                        kind=EdgeKind.TESTED_BY,
                        confidence=_TESTED_BY_CONFIDENCE,
                    )
                )

    # --- TypeScript/JavaScript (Ola E) -----------------------------------------

    def _ts_known_paths(self) -> set[str]:
        return {
            node.path
            for node in self._nodes.values()
            if node.kind in (NodeKind.MODULE, NodeKind.TEST) and is_ts_path(node.path)
        }

    def _python_module_paths(self) -> set[str]:
        return {
            node.path
            for node in self._nodes.values()
            if node.kind in (NodeKind.MODULE, NodeKind.TEST) and node.path.endswith(".py")
        }

    def _ts_edge_builder(
        self,
        known_paths: set[str],
        funcs: dict[str, dict[str, str]],
        classes: dict[str, dict[str, str]],
    ) -> TsEdgeBuilder:
        return TsEdgeBuilder(
            known_paths=known_paths,
            funcs=funcs,
            classes=classes,
            lite=self._ts_lite,
            has_node=lambda node_id: node_id in self._nodes,
            aliases=self._ts_aliases,
        )

    def _build_ts_edges(
        self,
        ts_parsed: dict[str, TsFileFacts | None],
        config_texts: dict[str, str],
        funcs: dict[str, dict[str, str]],
        classes: dict[str, dict[str, str]],
        over_budget: Callable[[], bool],
    ) -> None:
        """IMPORTS/CALLS/INHERITS de los archivos TS/JS, espejos de contrato hacia Python y TESTED_BY."""
        self._ts_aliases = parse_tsconfig_aliases(config_texts) if config_texts else None
        self._ts_lite = {path: facts.lite() for path, facts in ts_parsed.items() if facts is not None}
        builder = self._ts_edge_builder(set(ts_parsed), funcs, classes)
        python_modules = self._python_module_paths()
        imports_by_test: dict[str, set[str]] = {}
        for path, facts in ts_parsed.items():
            if over_budget():
                return
            if facts is None:
                continue
            edges, imported = builder.edges_for(path, facts)
            for edge in (*edges, *mirror_edges(path, facts, python_modules)):
                self._add_edge(edge)
            if _is_test_path(path):
                imports_by_test[path] = imported
        self._add_ts_tested_by_edges(set(ts_parsed), imports_by_test)

    def _update_ts_edges(
        self,
        changed_ts: dict[str, TsFileFacts | None],
        deleted: set[str],
        funcs: dict[str, dict[str, str]],
        classes: dict[str, dict[str, str]],
    ) -> None:
        """Aristas de los TS/JS del lote (nodos ya agregados) y refresco de los re-exports guardados."""
        for path in deleted:
            self._ts_lite.pop(path, None)
        for path, facts in changed_ts.items():
            if facts is None:
                self._ts_lite.pop(path, None)
            else:
                self._ts_lite[path] = facts.lite()
        if not changed_ts:
            return
        known = self._ts_known_paths()
        builder = self._ts_edge_builder(known, funcs, classes)
        python_modules = self._python_module_paths()
        imports_by_test: dict[str, set[str]] = {}
        for path, facts in changed_ts.items():
            if facts is None:
                continue
            edges, imported = builder.edges_for(path, facts)
            for edge in (*edges, *mirror_edges(path, facts, python_modules)):
                self._add_edge(edge)
            if _is_test_path(path):
                imports_by_test[path] = imported
        self._add_ts_tested_by_edges(known, imports_by_test)

    def _add_ts_tested_by_edges(self, ts_paths: set[str], imports_by_test: dict[str, set[str]]) -> None:
        """TESTED_BY para TS/JS: `Foo.test.tsx` -> `Foo.tsx` (mismo directorio, stem inequivoco) + imports."""
        sources: dict[tuple[str, str], list[str]] = defaultdict(list)
        for path in ts_paths:
            if _is_test_path(path):
                continue
            directory, _, name = path.rpartition("/")
            sources[(directory, name.split(".", 1)[0])].append(path)
        for test_path in (p for p in ts_paths if _is_test_path(p)):
            directory, _, name = test_path.rpartition("/")
            targets = {t for t in imports_by_test.get(test_path, set()) if not _is_test_path(t)}
            match = re.match(r"^(.+?)\.(?:test|spec)\.[cm]?[jt]sx?$", name)
            if match:
                same_stem = sources.get((directory, match.group(1)), [])
                if len(same_stem) == 1:
                    targets.update(same_stem)
            for target in targets:
                self._add_edge(
                    GraphEdge(
                        src=module_node_id(target),
                        dst=module_node_id(test_path),
                        kind=EdgeKind.TESTED_BY,
                        confidence=_TESTED_BY_CONFIDENCE,
                    )
                )

    # --- Persistencia (Sprint 1) ----------------------------------------------

    def graph_file(self) -> Path | None:
        if self._storage_dir is None:
            return None
        return self._storage_dir / "graph.json"

    def to_payload(self) -> dict[str, object]:
        return {
            "version": GRAPH_SCHEMA_VERSION,
            "built_at": self._built_at,
            "truncated": self._truncated,
            "nodes": [
                {
                    "id": n.id,
                    "kind": n.kind.value,
                    "path": n.path,
                    "name": n.name,
                    "lineno": n.lineno,
                    "risk_score": n.risk_score,
                    "test_coverage": n.test_coverage,
                    "docstring_head": n.docstring_head,
                }
                for n in self._nodes.values()
            ],
            "edges": [
                {"src": e.src, "dst": e.dst, "kind": e.kind.value, "confidence": e.confidence} for e in self._edges
            ],
            "file_hashes": dict(self._file_hashes),
            "file_line_counts": dict(self._file_line_counts),
            "loc_ceilings": dict(self._loc_ceilings),
        }

    def save(self) -> Path | None:
        target = self.graph_file()
        if target is None:
            return None
        with self._lock:
            atomic_write_json(target, self.to_payload())
        return target

    def load(self) -> bool:
        """Carga graph.json en el backend. Devuelve True si se cargo un grafo no vacio.

        Defensivo ante graph.json corrupto (JSON valido pero con tipos inesperados):
        cualquier fila mal formada se ignora en silencio y jamas se propaga una
        excepcion (garantia 'acelerador, nunca bloqueante').
        """
        target = self.graph_file()
        if target is None or not target.exists():
            return False
        import json

        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            LOGGER.warning("graph.json ilegible; se ignora y el grafo quedara no listo.")
            return False
        if not isinstance(payload, dict):
            return False
        try:
            version = int(payload.get("version", 0))
        except (TypeError, ValueError):
            LOGGER.warning("graph.json con version invalida; se ignora y el grafo quedara no listo.")
            return False
        if version != GRAPH_SCHEMA_VERSION:
            return False
        raw_nodes = payload.get("nodes")
        raw_edges = payload.get("edges")
        raw_nodes = raw_nodes if isinstance(raw_nodes, list) else []
        raw_edges = raw_edges if isinstance(raw_edges, list) else []
        with self._lock:
            self._reset()
            for raw in raw_nodes:
                if not isinstance(raw, dict):
                    continue
                try:
                    node = GraphNode(
                        id=str(raw["id"]),
                        kind=NodeKind(str(raw["kind"])),
                        path=str(raw["path"]),
                        name=str(raw["name"]),
                        lineno=raw.get("lineno"),
                        risk_score=float(raw.get("risk_score", 0.0)),
                        test_coverage=raw.get("test_coverage"),
                        docstring_head=raw.get("docstring_head"),
                    )
                except (KeyError, ValueError, TypeError):
                    continue
                self._add_node(node)
            for raw in raw_edges:
                if not isinstance(raw, dict):
                    continue
                try:
                    self._add_edge(
                        GraphEdge(
                            src=str(raw["src"]),
                            dst=str(raw["dst"]),
                            kind=EdgeKind(str(raw["kind"])),
                            confidence=float(raw.get("confidence", 1.0)),
                        )
                    )
                except (KeyError, ValueError, TypeError):
                    continue
            raw_hashes = payload.get("file_hashes")
            self._file_hashes = {str(k): str(v) for k, v in raw_hashes.items()} if isinstance(raw_hashes, dict) else {}
            from nexo.graph_file_metadata import integer_metadata

            self._file_line_counts = integer_metadata(payload.get("file_line_counts"))
            self._loc_ceilings = integer_metadata(payload.get("loc_ceilings"), minimum=1)
            # Honestidad de completitud: si el max_nodes actual (o filas descartadas)
            # dejaron menos nodos que los persistidos, refleja 'truncated' aunque el
            # snapshot dijera lo contrario. Nunca ocultamos un grafo incompleto.
            self._truncated = bool(payload.get("truncated", False)) or (self.backend.node_count() < len(raw_nodes))
            self._built_at = str(payload.get("built_at", ""))
            self._built = self.backend.node_count() > 0
        return self._built

    # --- Vista A: consultas estructurales (Sprint 2) --------------------------

    def _node_ids_for_paths(self, paths: set[str]) -> list[str]:
        return [nid for nid, node in self._nodes.items() if node.path in paths]

    def _traverse_paths(
        self,
        paths: list[str],
        depth: int,
        *,
        direction: str,
        kinds: tuple[EdgeKind, ...] | None = None,
        same_language: bool = False,
    ) -> list[str]:
        """BFS a nivel de archivo sobre aristas de uso. direction='out' (dependencias
        que usa) o 'in' (dependientes que lo usan). Devuelve PATHS deterministas.

        ``same_language`` descarta (sin expandir) los vecinos de otra familia de lenguaje: asi las
        aristas espejo Python<->TypeScript no cuentan como "importadores"."""

        if not self.is_ready() or int(depth) < 1:
            return []
        # Lock en lectura: evita observar estado intermedio durante un update_file
        # concurrente (es reentrante, asi que no choca con el build del mismo hilo).
        with self._lock:
            start = {_norm(p) for p in paths}
            return traverse_paths(
                self.backend,
                self._nodes,
                start,
                self._node_ids_for_paths(start),
                depth,
                direction=direction,
                kinds=kinds,
                same_language=same_language,
            )

    def dependency_path(self, start: str, end: str, *, max_visited: int = 20_000) -> tuple[list[str] | None, bool]:
        """Camino dirigido sobre relaciones de uso, en una sola revision del grafo."""
        with self._lock:
            if not self.is_ready() or start not in self._nodes or end not in self._nodes:
                return None, self._truncated
            return dependency_path(self.backend, start, end, max_visited=max_visited, truncated=self._truncated)

    def get_dependencies(self, paths: list[str], depth: int = 1) -> list[str]:
        """Forward: archivos de los que dependen ``paths`` (imports+calls salientes).

        Es el drop-in estructural de ``path_resolver.dependency_targets`` para la
        expansion de contexto del pipeline (vista A).
        """
        return self._traverse_paths(paths, depth, direction="out")

    def get_dependents(self, paths: list[str], depth: int = 1) -> list[str]:
        """Reverse: archivos que dependen de ``paths`` (quien los importa/llama).

        Primitiva compartida con la vista C (impacto pre-patch): ``neighbors_in``.
        """
        return self._traverse_paths(paths, depth, direction="in")

    def get_import_dependents(self, paths: list[str], depth: int = 1) -> list[str]:
        """Reverse restringido a aristas IMPORTS: archivos que importan ``paths``.

        ``get_dependents`` agrega aristas CALLS heuristicas (utiles para impacto
        pre-patch, sesgadas como sustituto de "quien importa este modulo"). Esta
        variante es la metrica alineada con ground truths de importadores puros
        (p.ej. ``benchmarks/bench_retrieval.py``).
        """
        return self._traverse_paths(paths, depth, direction="in", kinds=(EdgeKind.IMPORTS,), same_language=True)

    def get_call_chain(self, func_id: str, depth: int = 3) -> list[str]:
        """Forward sobre CALLS desde una funcion/metodo: 'que dispara que'."""
        # Gate is_ready() FUERA del lock: durante el build inicial (is_ready()=False) corta
        # sin bloquear; ya listo, toma el lock para una traversal consistente vs update_files.
        if not self.is_ready() or int(depth) < 1:
            return []
        with self._lock:
            return call_chain(self.backend, func_id, depth)

    def find_entry_points(self, intent: str, seed_paths: list[str], limit: int = 8) -> list[str]:
        """Modulos con mayor in-degree (mas usados) y/o que matchean la intencion.

        Semillas para retrieval; devuelve PATHS ordenados por relevancia.
        """
        if not self.is_ready() or limit < 1:
            return []
        intent_tokens = {t for t in re.findall(r"[a-z0-9_]+", intent.lower()) if len(t) > 2}
        seeds = {_norm(p) for p in seed_paths}
        # Lock en lectura: itera _nodes + backend sin observar un update_files a medias.
        with self._lock:
            scored: list[tuple[int, str]] = []
            for node in list(self._nodes.values()):
                if node.kind not in (NodeKind.MODULE, NodeKind.TEST):
                    continue
                score = len(self.backend.neighbors_in(node.id, _DEP_EDGE_KINDS))
                if intent_tokens and intent_tokens & set(re.findall(r"[a-z0-9_]+", node.path.lower())):
                    score += 5
                if node.path in seeds:
                    score += 3
                scored.append((score, node.path))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [path for _, path in scored[:limit]]

    def export_subgraph(self, root: str, max_nodes: int | None = None) -> tuple[list[GraphNode], list[GraphEdge]]:
        """Subgrafo acotado (BFS bidireccional) alrededor de ``root`` (node id o path)."""
        if not self.is_ready():
            return [], []
        cap = max_nodes or self.config.subgraph_export_cap
        if cap < 1:
            return [], []
        # Lock en lectura: la BFS + el filtrado de _nodes/_edges deben ver un estado
        # coherente (sin un update_files reescribiendo _edges a mitad de la seleccion).
        with self._lock:
            # Si root es un PATH de archivo, siembra TODOS sus nodos (modulo+funciones+
            # clases) para un vecindario util; si es un node id concreto, usa ese nodo.
            seeds = self._node_ids_for_paths({_norm(root)})
            if not seeds and self.backend.has_node(root):
                seeds = [root]
            selected: dict[str, None] = {}
            for seed in seeds:
                if len(selected) >= cap:  # respeta el tope aun si las semillas ya lo exceden
                    break
                selected.setdefault(seed, None)
            frontier = list(selected)
            while frontier and len(selected) < cap:
                nid = frontier.pop(0)
                for other in sorted(set(self.backend.neighbors_out(nid)) | set(self.backend.neighbors_in(nid))):
                    if other not in selected and len(selected) < cap:
                        selected.setdefault(other, None)
                        frontier.append(other)
            sel = set(selected)
            nodes = [self._nodes[n] for n in selected if n in self._nodes]
            edges = [e for e in self._edges if e.src in sel and e.dst in sel]
            return nodes, edges

    def transitive_risk_nodes(
        self, threshold: float | None = None, seeds: list[str] | None = None, depth: int = 2
    ) -> list[str]:
        """Modulos con riesgo estructural > umbral. Con ``seeds``: dependientes de
        riesgo de esos paths (vista C); sin ``seeds``: modulos de riesgo globales."""
        if not self.is_ready():
            return []
        thr = self.config.impact_risk_threshold if threshold is None else threshold
        # Lock en lectura: _risk_by_path() + get_dependents() (RLock reentrante) deben
        # operar sobre el mismo snapshot de _nodes/_edges.
        with self._lock:
            risk_by_path = self._risk_by_path()
            if seeds:
                candidates = self.get_dependents(seeds, depth=depth)
                return sorted(p for p in candidates if risk_by_path.get(p, 0.0) > thr)
            return sorted(p for p, score in risk_by_path.items() if score > thr)

    # --- Vista C: impacto pre-patch (Sprint 3) --------------------------------

    def _risk_by_path(self) -> dict[str, float]:
        risk_by_path: dict[str, float] = {}
        for node in self._nodes.values():
            if node.risk_score > risk_by_path.get(node.path, 0.0):
                risk_by_path[node.path] = node.risk_score
        return risk_by_path

    def _tests_for_paths(self, paths: list[str]) -> list[str]:
        tests: set[str] = set()
        for path in paths:
            node_id = module_node_id(path)
            if not self.backend.has_node(node_id):
                continue
            for test_id in self.backend.neighbors_out(node_id, (EdgeKind.TESTED_BY,)):
                node = self._nodes.get(test_id)
                if node is not None:
                    tests.add(node.path)
        return sorted(tests)

    def node_impact(self, node_id: str) -> tuple[GraphNode, ImpactReport] | None:
        """Seleccion y reporte de impacto pertenecen a la misma revision."""
        with self._lock:
            node = self._nodes.get(node_id)
            if node is None or not self.config.enabled or not self.is_ready():
                return None
            return node, self.impact_surface([node.path])

    def impact_surface(self, changed_paths: list[str]) -> ImpactReport:
        """Superficie de impacto de un cambio: dependientes, riesgo transitivo, tests.

        Reutiliza la primitiva REVERSE de la vista A (``get_dependents`` =
        ``neighbors_in``); C es A + ponderacion de riesgo + mapeo de tests. Sin grafo
        listo devuelve un reporte vacio LOW (el patcher aplica con su politica actual).
        """
        changed = sorted({_norm(p) for p in changed_paths})
        if not self.is_ready():
            return ImpactReport(
                changed_paths=changed,
                direct_dependents=[],
                transitive_risk=[],
                affected_tests=[],
                risk_level=RiskLevel.LOW,
                recommendation="Graph layer no disponible; impacto no calculado (se aplica con la politica de riesgo actual).",
                truncated=self._truncated,
            )
        # Lock en lectura: todo el calculo de impacto (dependientes + riesgo transitivo +
        # tests + ponderacion) se hace sobre UN solo snapshot consistente. Las llamadas
        # anidadas (get_dependents/transitive_risk_nodes) reentran el RLock sin bloquear.
        with self._lock:
            direct = self.get_dependents(changed, depth=1)
            transitive = self.transitive_risk_nodes(seeds=changed, depth=3)
            affected_tests = self._tests_for_paths(changed)
            risk_by_path = self._risk_by_path()
            thr = self.config.impact_risk_threshold
            n_dep = len(direct)
            crit = self.config.impact_critical_dependents
            # Un modulo es "critico" si tiene riesgo de aprendizaje alto (LearningProfile)
            # O es un hub estructural (muchos dependientes propios). Lo segundo hace CRITICAL
            # alcanzable aun sin LearningProfile (risk_score=0), p.ej. validator.py/contracts.py.
            touches_critical = any(
                risk_by_path.get(p, 0.0) > thr or len(self.get_dependents([p], depth=1)) >= crit for p in changed
            )
            if n_dep > crit:
                risk_level = RiskLevel.CRITICAL if touches_critical else RiskLevel.HIGH
            elif touches_critical or n_dep >= max(1, crit // 2):
                risk_level = RiskLevel.HIGH
            elif n_dep > 0 or affected_tests:
                risk_level = RiskLevel.MEDIUM
            else:
                risk_level = RiskLevel.LOW
            recommendation = (
                f"Cambiar {len(changed)} archivo(s) afecta {n_dep} dependiente(s) directo(s) "
                f"y {len(affected_tests)} test(s). Riesgo estructural: {risk_level.value}."
            )
            if risk_level == RiskLevel.CRITICAL:
                recommendation += " Recomendado elevar a aprobacion explicita antes de aplicar."
            return ImpactReport(
                changed_paths=changed,
                direct_dependents=direct,
                transitive_risk=transitive,
                affected_tests=affected_tests,
                risk_level=risk_level,
                recommendation=recommendation,
                truncated=self._truncated,
            )

    def try_impact_surface(self, path: str) -> ImpactReport | None:
        """Impacto de UN archivo para las pistas del turno, sin esperar al lock.

        None si el grafo no esta listo o esta truncado (dependientes incompletos), si el
        archivo no es un modulo suyo o si un build/update en curso tiene el lock: una
        lectura del modelo no debe quedar bloqueada tras una reconstruccion del grafo.
        """
        norm = _norm(path)
        if not self.is_ready() or self._truncated:
            return None
        if not self._lock.acquire(blocking=False):
            return None
        try:
            if not self.backend.has_node(module_node_id(norm)):
                return None
            return self.impact_surface([norm])
        finally:
            self._lock.release()

    # --- Sync incremental + build en background (Sprint 4) --------------------

    def ensure_build_started(self) -> None:
        """Lanza UNA vez el build en un hilo daemon (acotado en tiempo). No bloquea:
        hasta que termine, is_ready()=False -> el pipeline/patcher usan el fallback.

        Idempotente y thread-safe. Si autobuild esta off o ya hay build/grafo, no hace
        nada. Threading (NO asyncio), consistente con el runtime.
        """
        if not self.autobuild or self._inventory is None:
            return
        with self._lock:
            if self._built or (self._build_thread is not None and self._build_thread.is_alive()):
                return
            self._build_thread = threading.Thread(target=self._timed_build, name="code-graph-build", daemon=True)
            self._build_thread.start()

    def _timed_build(self) -> None:
        try:
            self.build_from_inventory()
        except Exception:  # noqa: BLE001 - el build jamas tumba el proceso; degrada a fallback
            LOGGER.warning("Graph layer: build en background fallo; se queda en fallback (BFS).")

    def _path_risk_score(self, path: str) -> float:
        scores = self._learning_profile.module_risk_scores if self._learning_profile else {}
        return float(scores.get(path, 0.0))

    def _build_module_to_path(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for node in self._nodes.values():
            if node.kind in (NodeKind.MODULE, NodeKind.TEST):
                module = _path_to_module(node.path)
                if module:
                    mapping[module] = node.path
        return mapping

    def _drop_path_from_registry(self, path: str) -> None:
        doomed = {nid for nid, node in self._nodes.items() if node.path == path}
        for nid in doomed:
            self._nodes.pop(nid, None)
        if doomed:
            self._structure_version += 1
            self._edges = [e for e in self._edges if e.src not in doomed and e.dst not in doomed]
            self._edge_keys = {(e.src, e.dst, e.kind) for e in self._edges}

    def update_file(self, path: str) -> None:
        """Reconstruccion incremental de UN archivo (atajo de update_files)."""
        self.update_files([path])

    def update_files(self, paths: list[str]) -> None:
        """Reconstruccion incremental por LOTE (dirty-tracking).

        Procesa TODAS las rutas juntas bajo un solo lock: PRIMERO agrega los nodos de
        todo el lote y SOLO DESPUES extrae aristas, para que las aristas cruzadas DENTRO
        del mismo patch (p.ej. a.py que pasa a importar b.py creado en el mismo patch) se
        resuelvan. Compara content_hash (no-op si no cambio). No re-escanea el repo
        entero, degrada con gracia y nunca lanza.
        """
        inv = self._inventory
        if inv is None:
            return
        norm_paths = list(dict.fromkeys(_norm(p) for p in paths))
        with self._lock:
            # Chequeo DENTRO del lock: si hay un build en curso (que mantiene el lock),
            # se espera y se procesa al terminar con el contenido actual del disco.
            if not self._built:
                return
            root = inv.project_context.profile.root_path
            changed: dict[str, ast.Module | None] = {}  # .py modificados (None = no parsea)
            changed_ts: dict[str, TsFileFacts | None] = {}  # .ts/.tsx/.js/.jsx modificados (None = no parsea)
            ts_enabled = self._ts_enabled()
            deleted: set[str] = set()
            new_hashes: dict[str, str] = {}
            for path in norm_paths:
                source = self._read_source(root, path)
                if source is None:
                    deleted.add(path)
                    continue
                new_hash = _content_hash(source)
                if self._file_hashes.get(path) == new_hash:
                    continue  # sin cambios reales
                new_hashes[path] = new_hash
                if ts_enabled and is_ts_path(path):
                    changed_ts[path] = extract_ts_facts(path, source)
                    continue
                if not path.endswith(".py"):
                    continue
                tree = parse_python_source(source)
                if tree is not None:
                    changed[path] = tree
                else:
                    changed[path] = None  # degradado a nodo MODULE
            batch = set(changed) | set(changed_ts) | deleted
            if not batch and not new_hashes:
                return
            # Aristas entrantes (no-TESTED_BY) desde FUERA del lote.
            incoming = self._incoming_edges_for_paths(batch)
            for path in batch:
                self.backend.remove_nodes_by_path(path)
                self._drop_path_from_registry(path)
            # PRIMERO: nodos de todo el lote (clave para resolver aristas cruzadas).
            for path, tree in changed.items():
                risk = self._path_risk_score(path)
                if tree is None:
                    self._add_node(
                        GraphNode(
                            id=module_node_id(path),
                            kind=NodeKind.TEST if _is_test_path(path) else NodeKind.MODULE,
                            path=path,
                            name=path.rsplit("/", 1)[-1],
                            lineno=1,
                            risk_score=risk,
                        )
                    )
                    continue
                for node in ASTGraphExtractor().extract(
                    path=path, tree=tree, risk_score=risk, is_test=_is_test_path(path)
                ):
                    self._add_node(node)
            for path, ts_facts in changed_ts.items():
                for node in build_ts_nodes(
                    path,
                    ts_facts,
                    risk_score=self._path_risk_score(path),
                    is_test=_is_test_path(path),
                    module_id=module_node_id(path),
                ):
                    self._add_node(node)
            # DESPUES: aristas (indices globales frescos, ya incluyen los nodos del lote).
            funcs, classes = self._symbol_indices()
            edge_extractor = EdgeExtractor(
                module_to_path=self._build_module_to_path(), funcs_by_module=funcs, classes_by_module=classes
            )
            for path, tree in changed.items():
                if tree is None:
                    continue
                out_edges, _imported = edge_extractor.extract(path=path, tree=tree)
                for edge in out_edges:
                    self._add_edge(edge)
            if changed_ts or deleted:
                self._update_ts_edges(changed_ts, deleted, funcs, classes)
            for edge in incoming:  # re-anade las que sigan teniendo ambos extremos
                self._add_edge(edge)
            for path in batch:
                self._refresh_tested_by_for_path(path)
            for path, new_hash in new_hashes.items():
                self._file_hashes[path] = new_hash
            for path in deleted:
                self._file_hashes.pop(path, None)
                self._file_line_counts.pop(path, None)
                if path == "scripts/check_architecture.py":
                    self._loc_ceilings.clear()
            self._mark_dirty_persist()

    def _incoming_edges_for_paths(self, batch: set[str]) -> list[GraphEdge]:
        # Entrantes desde FUERA del lote (excluye TESTED_BY -se recomputa aparte- y las
        # aristas intra-lote, que se re-extraen). Cubre las salientes fuente->test tambien.
        return [
            e
            for e in self._edges
            if e.kind != EdgeKind.TESTED_BY
            and (dst := self._nodes.get(e.dst)) is not None
            and dst.path in batch
            and (src := self._nodes.get(e.src)) is not None
            and src.path not in batch
        ]

    def _refresh_tested_by_for_path(self, path: str) -> None:
        """Recomputa las aristas TESTED_BY que tocan ``path`` (ambas direcciones) a
        partir de los imports actuales, tras una actualizacion incremental."""
        module_id = module_node_id(path)
        if not self.backend.has_node(module_id):
            return
        if _is_test_path(path):
            # archivo de test: cada modulo fuente que importa -> TESTED_BY fuente->test
            for src in self.backend.neighbors_out(module_id, (EdgeKind.IMPORTS,)):
                node = self._nodes.get(src)
                if node is not None and not _is_test_path(node.path):
                    self._add_edge(
                        GraphEdge(src=src, dst=module_id, kind=EdgeKind.TESTED_BY, confidence=_TESTED_BY_CONFIDENCE)
                    )
        else:
            # archivo fuente: cada test que lo importa -> TESTED_BY fuente->test
            for dst in self.backend.neighbors_in(module_id, (EdgeKind.IMPORTS,)):
                node = self._nodes.get(dst)
                if node is not None and _is_test_path(node.path):
                    self._add_edge(
                        GraphEdge(src=module_id, dst=dst, kind=EdgeKind.TESTED_BY, confidence=_TESTED_BY_CONFIDENCE)
                    )

    def _mark_dirty_persist(self) -> None:
        """Persistencia incremental: guarda tras N updates (evita I/O por update)."""
        self._updates_since_save += 1
        if self._storage_dir is not None and self._updates_since_save >= 10:
            self._updates_since_save = 0
            try:
                self.save()
            except OSError:
                LOGGER.warning("Graph layer: persistencia incremental fallo (no critico).")


# ───────────────────────── Factory perezosa ─────────────────────────


def build_code_graph(
    config: GraphConfig,
    inventory: ProjectInventory | None = None,
    learning_profile: LearningProfile | None = None,
) -> CodeKnowledgeGraph | None:
    """Construye (perezosamente) el grafo o devuelve None si esta deshabilitado.

    No ejecuta ``build_from_inventory``: solo selecciona backend y deriva el
    directorio de persistencia. La construccion real es perezosa y acotada para no
    colgar nunca el arranque. El backend se instancia sin importar networkx
    (DiGraph bajo demanda, PJM#0260).
    """
    if not config.enabled:
        LOGGER.debug("Graph layer deshabilitado (NEXO_GRAPH_ENABLED=0); se omite la construccion.")
        return None
    backend_cls, reason = select_graph_backend(config)
    backend = backend_cls()
    try:
        storage_dir = inventory.index_file.parent / "graph" if inventory is not None else None
    except AttributeError:
        storage_dir = None
    LOGGER.info("Graph layer activo: %s", reason)
    return CodeKnowledgeGraph(
        backend=backend,
        config=config,
        inventory=inventory,
        learning_profile=learning_profile,
        backend_reason=reason,
        storage_dir=storage_dir,
        autobuild=_bool_env("NEXO_GRAPH_AUTOBUILD", DEFAULT_GRAPH_AUTOBUILD),
        build_timeout_seconds=_float_env("NEXO_GRAPH_BUILD_TIMEOUT_SECONDS", DEFAULT_GRAPH_BUILD_TIMEOUT_SECONDS),
    )
