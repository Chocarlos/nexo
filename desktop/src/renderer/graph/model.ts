// Modelo de datos del Grafo de codigo en el renderer. Refleja los contratos del
// runtime (nexo/code_graph_contracts.py: GraphNode, GraphEdge, CommunitySummary,
// ImpactReport) con nombres en camelCase. RuntimeGraphScreen obtiene y valida el
// snapshot del bridge cuando anuncia code_graph. GraphScreen admite snapshots por
// props para previews y degrada a consulta por archivo en runtimes sin esa feature.

export const NODE_KINDS = ["module", "class", "function", "method", "global", "test"] as const;
export type GraphNodeKind = (typeof NODE_KINDS)[number];

export const EDGE_KINDS = ["imports", "calls", "inherits", "tested_by", "configured_by"] as const;
export type GraphEdgeKind = (typeof EDGE_KINDS)[number];

/** Aristas «A usa B» (src depende de dst). tested_by va de la fuente al test que la cubre. */
export const USES_KINDS: readonly GraphEdgeKind[] = ["imports", "calls", "inherits", "configured_by"];

export interface GraphNodeData {
  /** Id canonico del runtime: `nexo/validator.py` (modulo) o `nexo/validator.py::validate_patch`. */
  readonly id: string;
  readonly kind: GraphNodeKind;
  readonly path: string;
  readonly name: string;
  readonly lineno?: number | null;
  /** 0..1, hereda de LearningProfile.module_risk_scores. */
  readonly riskScore?: number;
  readonly testCoverage?: number | null;
  /** Id de la comunidad (GraphRAG) a la que pertenece, si el runtime la calculo. */
  readonly community?: string | null;
  /** Lineas del archivo y techo de `check_architecture`; solo si el runtime los entrega. */
  readonly loc?: number | null;
  readonly locCeiling?: number | null;
  readonly locCeilingSource?: string;
  /** Primera linea del docstring o resumen de la comunidad. */
  readonly description?: string | null;
  /** Posicion opcional (0..100) si el runtime o la demo ya traen layout. */
  readonly x?: number;
  readonly y?: number;
}

export interface GraphEdgeData {
  readonly src: string;
  readonly dst: string;
  readonly kind: GraphEdgeKind;
  /** CALLS es heuristico (< 1.0); IMPORTS/INHERITS = 1.0. */
  readonly confidence?: number;
}

export interface GraphCommunity {
  readonly id: string;
  readonly title: string;
  readonly color?: string;
  readonly summary?: string;
  readonly keywords?: readonly string[];
}

export interface GraphSnapshot {
  readonly nodes: readonly GraphNodeData[];
  readonly edges: readonly GraphEdgeData[];
  readonly communities?: readonly GraphCommunity[];
  /** `networkx` | `dict` ... tal cual lo reporta CodeKnowledgeGraph.stats(). */
  readonly backend?: string;
  readonly contract?: string;
  /** El runtime corto el grafo por GraphConfig.max_nodes. */
  readonly truncated?: boolean;
  readonly building?: boolean;
  /** ISO8601 de la ultima construccion. */
  readonly builtAt?: string | null;
  readonly branch?: string | null;
  readonly project?: string | null;
}

export type GraphLevel = "modules" | "classes" | "functions";

export type GraphHighlight = "entry" | "nearCeiling" | null;

/** Estado de filtros: tambien es el contenido de una consulta guardada. */
export interface GraphFilter {
  readonly text: string;
  readonly level: GraphLevel;
  readonly edgeKinds: readonly GraphEdgeKind[];
  /** Vacio = todas las comunidades. */
  readonly communities: readonly string[];
  /** 0 = sin umbral. */
  readonly minRisk: number;
  readonly highlight: GraphHighlight;
}

export const DEFAULT_FILTER: GraphFilter = {
  text: "",
  level: "modules",
  edgeKinds: ["imports", "calls", "inherits", "tested_by"],
  communities: [],
  minRisk: 0,
  highlight: null,
};

export interface SavedGraphQuery {
  readonly id: string;
  readonly name: string;
  readonly filter: GraphFilter;
}

/** Subgrafo exportable: mismo orden de magnitud que GraphConfig.subgraph_export_cap. */
export interface GraphSubgraphExport {
  readonly format: "nexo.code_graph.subgraph";
  readonly version: 1;
  readonly root: string;
  readonly nodes: readonly GraphNodeData[];
  readonly edges: readonly GraphEdgeData[];
  readonly truncated: boolean;
}

/** Respuesta a «Pregunta al grafo». */
export interface GraphAnswer {
  readonly text: string;
  /** Nodos a resaltar en el lienzo. */
  readonly nodeIds?: readonly string[];
  /** `local` si se calculo en el renderer a partir del snapshot (sin modelo). */
  readonly source?: "local" | "runtime";
  readonly usesModel?: boolean;
  readonly truncated?: boolean;
}

export interface RuntimeGraphImpact {
  readonly dependents: { paths: readonly string[]; count: number };
  readonly risk: { paths: readonly string[]; count: number };
  readonly tests: { paths: readonly string[]; count: number };
  readonly recommendation: string;
  readonly truncated: boolean;
}
