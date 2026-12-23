"""Contratos congelados del graph layer de Nexo (Sprint 0).

Esta es LA fuente de verdad de tipos para las tres vistas del grafo:
  - Sustrato (CodeKnowledgeGraph): nodos + aristas + backend.
  - Vista A (Code Knowledge Graph): consultas estructurales.
  - Vista C (Dependency Impact Graph): ImpactReport pre-patch.
  - Capa B (GraphRAG): comunidades + summaries + retrieval.

Regla de oro: el resto del graph layer IMPORTA de aqui, nunca redefine.
Solo aristas internas al repo; CALLS es heuristico (confidence < 1.0). NodeKind.GLOBAL
esta definido pero NO se emite en v1 (puede ser ruido); EdgeKind.MODIFIES queda fuera de
v1 por completo (ni siquiera se define). Ver SPRINT_MAP_graph_layer_nexo.md seccion 3.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

__all__ = [
    "NodeKind",
    "EdgeKind",
    "GraphNode",
    "GraphEdge",
    "GraphBackend",
    "RiskLevel",
    "ImpactReport",
    "CommunitySummary",
    "GraphRetrievalResult",
    "GraphConfig",
]


# ───────────────────────── Sustrato (compartido por A, C, B) ─────────────────────────


class NodeKind(str, Enum):
    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    GLOBAL = "global"  # opcional v1 — puede ser ruido; default: NO emitir
    TEST = "test"


class EdgeKind(str, Enum):
    IMPORTS = "imports"  # modulo -> modulo (solo internos al repo)
    CALLS = "calls"  # funcion/metodo -> funcion/metodo (heuristico)
    INHERITS = "inherits"  # clase -> clase base
    TESTED_BY = "tested_by"  # nodo fuente -> nodo test
    CONFIGURED_BY = "configured_by"  # modulo -> archivo de config (opcional)
    # MODIFIES queda EXPLICITAMENTE fuera de v1: requiere data-flow real. No implementar.


@dataclass(frozen=True)
class GraphNode:
    id: str  # canonico: "nexo/validator.py::validate_patch"
    kind: NodeKind
    path: str  # "nexo/validator.py"
    name: str  # "validate_patch"
    lineno: int | None = None
    risk_score: float = 0.0  # hereda de LearningProfile.module_risk_scores (0.0-1.0)
    test_coverage: float | None = None
    docstring_head: str | None = None  # primera linea del docstring, para B


@dataclass(frozen=True)
class GraphEdge:
    src: str  # GraphNode.id
    dst: str  # GraphNode.id
    kind: EdgeKind
    confidence: float = 1.0  # CALLS heuristico < 1.0; IMPORTS/INHERITS = 1.0


# ───────────────────────── Backend (con fallback obligatorio) ─────────────────────────


class GraphBackend(Protocol):
    """Abstraccion de almacen de grafo. networkx preferido; dict como fallback offline.

    Contrato de orden: ``neighbors_in``/``neighbors_out`` devuelven los vecinos como
    un CONJUNTO (sin duplicados); el orden de la lista NO esta garantizado ni es
    estable entre backends. Cualquier consumidor que necesite determinismo debe
    ordenar el resultado el mismo.
    """

    def add_node(self, node: GraphNode) -> None: ...
    def add_edge(self, edge: GraphEdge) -> None: ...
    def has_node(self, node_id: str) -> bool: ...
    def neighbors_out(self, node_id: str, kinds: tuple[EdgeKind, ...] | None = None) -> list[str]: ...
    def neighbors_in(self, node_id: str, kinds: tuple[EdgeKind, ...] | None = None) -> list[str]: ...
    def remove_nodes_by_path(self, path: str) -> None: ...  # para dirty-tracking
    def all_node_ids(self) -> list[str]: ...
    def node_count(self) -> int: ...
    def communities(self) -> list[list[str]]: ...  # usado solo por B


# ───────────────────────── Vista C: Impacto ─────────────────────────


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass(frozen=True)
class ImpactReport:
    changed_paths: list[str]
    direct_dependents: list[str]  # profundidad 1 (neighbors_in)
    transitive_risk: list[str]  # prof. 2-3 con risk_score > umbral
    affected_tests: list[str]  # nodos TESTED_BY de lo cambiado
    risk_level: RiskLevel
    recommendation: str  # texto inyectable al ReviewAgent
    truncated: bool = False  # True si se corto por max_nodes


# ───────────────────────── Capa B: GraphRAG ─────────────────────────


@dataclass(frozen=True)
class CommunitySummary:
    community_id: str
    member_node_ids: list[str]
    member_paths: list[str]
    title: str  # corto, p.ej. "Capa de seguridad y riesgo"
    summary: str  # 2-4 frases; LLM o fallback no-LLM
    keywords: list[str]
    generated_by: str  # "ollama:llama3" | "fallback_heuristic"
    generated_at: str  # ISO8601


@dataclass(frozen=True)
class GraphRetrievalResult:
    mode: str  # "global" | "local"
    community_hits: list[CommunitySummary] = field(default_factory=list)
    node_hits: list[GraphNode] = field(default_factory=list)
    expanded_paths: list[str] = field(default_factory=list)  # para el context pack


# ───────────────────────── Estado / feature flags ─────────────────────────


@dataclass(frozen=True)
class GraphConfig:
    enabled: bool = True  # NEXO_GRAPH_ENABLED (default 1)
    backend_pref: str = "networkx"  # cae a "dict" si networkx no carga
    max_nodes: int = 50_000  # tope duro de seguridad
    impact_risk_threshold: float = 0.6
    impact_critical_dependents: int = 10  # > esto en CRITICAL si toca modulo critico
    graphrag_enabled: bool = False  # NEXO_GRAPHRAG_ENABLED (default 0, opt-in)
    graphrag_summarize_in_dream: bool = True
    subgraph_export_cap: int = 50
