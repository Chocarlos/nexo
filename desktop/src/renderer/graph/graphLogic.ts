// Logica pura del Grafo de codigo: proyeccion por nivel, filtros, impacto
// (dependientes directos, cadena, tests afectados), caminos, consultas guardadas,
// respuesta local a «Pregunta al grafo» y subgrafo exportable. Sin React ni DOM, para
// poder probarla aislada. Todo es lineal en nodos + aristas salvo los recorridos
// acotados (maxNodes) para que un grafo de decenas de miles de nodos no bloquee la UI.
import {
  DEFAULT_FILTER,
  EDGE_KINDS,
  USES_KINDS,
  type GraphEdgeData,
  type GraphEdgeKind,
  type GraphFilter,
  type GraphHighlight,
  type GraphLevel,
  type GraphNodeData,
  type GraphNodeKind,
  type GraphSnapshot,
  type GraphSubgraphExport,
  type SavedGraphQuery,
} from "./model";

// ───────────────────────── Proyeccion ─────────────────────────

export interface Projection {
  readonly nodes: readonly GraphNodeData[];
  readonly edges: readonly GraphEdgeData[];
  readonly byId: ReadonlyMap<string, GraphNodeData>;
  /** Aristas salientes / entrantes por nodo (ya filtradas por tipo). */
  readonly out: ReadonlyMap<string, readonly GraphEdgeData[]>;
  readonly inn: ReadonlyMap<string, readonly GraphEdgeData[]>;
}

const LEVEL_KINDS: Record<GraphLevel, ReadonlySet<GraphNodeKind>> = {
  modules: new Set<GraphNodeKind>(["module", "test"]),
  classes: new Set<GraphNodeKind>(["class", "test"]),
  functions: new Set<GraphNodeKind>(["function", "method", "test"]),
};

/**
 * Proyecta el grafo al nivel pedido. En «modulos» las aristas entre simbolos (llamadas,
 * herencia) se pliegan al modulo que los contiene, para que el grafo de modulos refleje
 * tambien las dependencias que solo existen a nivel de funcion.
 */
export function projectGraph(snapshot: GraphSnapshot, level: GraphLevel, edgeKinds: readonly GraphEdgeKind[] = EDGE_KINDS): Projection {
  const allowedKinds = new Set(edgeKinds);
  const visibleKinds = LEVEL_KINDS[level];
  const all = new Map<string, GraphNodeData>();
  for (const node of snapshot.nodes) all.set(node.id, node);

  let moduleByPath: Map<string, string> | null = null;
  if (level === "modules") {
    moduleByPath = new Map();
    for (const node of snapshot.nodes) if (node.kind === "module") moduleByPath.set(node.path, node.id);
  }
  const representative = (id: string): string | null => {
    const node = all.get(id);
    if (!node) return null;
    if (visibleKinds.has(node.kind)) return node.id;
    if (moduleByPath) return moduleByPath.get(node.path) ?? null;
    return null;
  };

  const nodes: GraphNodeData[] = [];
  const byId = new Map<string, GraphNodeData>();
  for (const node of snapshot.nodes) {
    if (!visibleKinds.has(node.kind)) continue;
    nodes.push(node);
    byId.set(node.id, node);
  }

  const seen = new Set<string>();
  const edges: GraphEdgeData[] = [];
  const out = new Map<string, GraphEdgeData[]>();
  const inn = new Map<string, GraphEdgeData[]>();
  for (const edge of snapshot.edges) {
    if (!allowedKinds.has(edge.kind)) continue;
    const src = representative(edge.src);
    const dst = representative(edge.dst);
    if (src === null || dst === null || src === dst) continue;
    const key = `${src}\u0000${dst}\u0000${edge.kind}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const projected: GraphEdgeData = src === edge.src && dst === edge.dst ? edge : { ...edge, src, dst };
    edges.push(projected);
    let o = out.get(src);
    if (!o) out.set(src, (o = []));
    o.push(projected);
    let i = inn.get(dst);
    if (!i) inn.set(dst, (i = []));
    i.push(projected);
  }
  return { nodes, edges, byId, out, inn };
}

// ───────────────────────── Impacto ─────────────────────────

export interface Impact {
  readonly id: string;
  /** Quienes lo usan directamente (profundidad 1). */
  readonly dependents: readonly string[];
  /** Todos los que lo usan, directa o transitivamente (incluye los directos), por profundidad. */
  readonly chain: readonly string[];
  readonly chainDepth: ReadonlyMap<string, number>;
  /** A quienes usa directamente. */
  readonly dependencies: readonly string[];
  /** Tests que cubren el nodo (aristas tested_by) o, si es un test, lo que cubre. */
  readonly tests: readonly string[];
  /** Tests del nodo + tests de toda la cadena de dependientes. */
  readonly affectedTests: readonly string[];
  /** Se corto el recorrido por `maxNodes`. */
  readonly truncated: boolean;
}

const USES = new Set<GraphEdgeKind>(USES_KINDS);
const EMPTY: readonly string[] = [];

function unique(values: Iterable<string>): string[] {
  return [...new Set(values)];
}

export function computeImpact(projection: Projection, id: string, options: { maxNodes?: number } = {}): Impact {
  const maxNodes = options.maxNodes ?? 5000;
  const node = projection.byId.get(id);
  if (!node) {
    return { id, dependents: EMPTY, chain: EMPTY, chainDepth: new Map(), dependencies: EMPTY, tests: EMPTY, affectedTests: EMPTY, truncated: false };
  }
  const usesIn = (nid: string) => (projection.inn.get(nid) ?? []).filter((edge) => USES.has(edge.kind));
  const testsOf = (nid: string) => (projection.out.get(nid) ?? []).filter((edge) => edge.kind === "tested_by").map((edge) => edge.dst);

  const dependents = unique(usesIn(id).map((edge) => edge.src)).filter((other) => other !== id);
  const dependencies = unique((projection.out.get(id) ?? []).filter((edge) => USES.has(edge.kind)).map((edge) => edge.dst));

  // BFS por niveles sobre los dependientes (cadena de impacto), acotada.
  const chainDepth = new Map<string, number>();
  let frontier = dependents;
  let depth = 1;
  let truncated = false;
  for (const dependent of dependents) chainDepth.set(dependent, 1);
  while (frontier.length > 0 && !truncated) {
    const next: string[] = [];
    depth += 1;
    for (const current of frontier) {
      for (const edge of usesIn(current)) {
        const other = edge.src;
        if (other === id || chainDepth.has(other)) continue;
        if (chainDepth.size >= maxNodes) {
          truncated = true;
          break;
        }
        chainDepth.set(other, depth);
        next.push(other);
      }
      if (truncated) break;
    }
    frontier = next;
  }

  let tests: string[];
  if (node.kind === "test") {
    tests = unique((projection.inn.get(id) ?? []).filter((edge) => edge.kind === "tested_by").map((edge) => edge.src));
  } else {
    tests = unique(testsOf(id));
  }
  const affected = new Set<string>(tests);
  if (node.kind !== "test") {
    for (const member of chainDepth.keys()) for (const test of testsOf(member)) affected.add(test);
  }
  const chain = [...chainDepth.entries()].sort((a, b) => a[1] - b[1] || a[0].localeCompare(b[0])).map(([key]) => key);
  return { id, dependents, chain, chainDepth, dependencies, tests, affectedTests: [...affected], truncated };
}

export type NodeRelation = "sel" | "dep" | "dnt" | "chain" | "tst" | "dim";

/** Papel de cada nodo respecto a la seleccion: pinta el lienzo y la lista. */
export function relationMap(projection: Projection, impact: Impact | null): Map<string, NodeRelation> {
  const map = new Map<string, NodeRelation>();
  if (!impact || !projection.byId.has(impact.id)) return map;
  for (const id of impact.chain) map.set(id, "chain");
  for (const id of impact.affectedTests) map.set(id, "tst");
  for (const id of impact.dependents) map.set(id, "dnt");
  for (const id of impact.dependencies) map.set(id, "dep");
  for (const id of impact.tests) map.set(id, "tst");
  map.set(impact.id, "sel");
  return map;
}

/** Camino mas corto «A usa ... usa B» siguiendo aristas de uso. null si no existe. */
export function findPath(projection: Projection, from: string, to: string, maxVisited = 20_000): string[] | null {
  if (!projection.byId.has(from) || !projection.byId.has(to)) return null;
  if (from === to) return [from];
  const parent = new Map<string, string>([[from, from]]);
  let frontier = [from];
  while (frontier.length > 0 && parent.size <= maxVisited) {
    const next: string[] = [];
    for (const current of frontier) {
      for (const edge of projection.out.get(current) ?? []) {
        if (!USES.has(edge.kind) || parent.has(edge.dst)) continue;
        parent.set(edge.dst, current);
        if (edge.dst === to) {
          const path = [to];
          let cursor = to;
          while (cursor !== from) {
            cursor = parent.get(cursor) as string;
            path.push(cursor);
          }
          return path.reverse();
        }
        next.push(edge.dst);
      }
    }
    frontier = next;
  }
  return null;
}

/** Puntos de entrada: nadie los usa pero usan a otros (y no son tests). */
export function entryPoints(projection: Projection): string[] {
  const result: string[] = [];
  for (const node of projection.nodes) {
    if (node.kind === "test") continue;
    const used = (projection.inn.get(node.id) ?? []).some((edge) => USES.has(edge.kind));
    const uses = (projection.out.get(node.id) ?? []).some((edge) => USES.has(edge.kind));
    if (!used && uses) result.push(node.id);
  }
  return result;
}

/** Fraccion del techo de `check_architecture` usada (null si el runtime no dio loc y techo). */
export function ceilingRatio(node: GraphNodeData): number | null {
  if (typeof node.loc !== "number" || typeof node.locCeiling !== "number" || node.locCeiling <= 0) return null;
  return node.loc / node.locCeiling;
}

export const NEAR_CEILING = 0.9;

// ───────────────────────── Filtros ─────────────────────────

function normalize(text: string): string {
  return text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

export function nodeMatchesText(node: GraphNodeData, query: string): boolean {
  const needle = normalize(query.trim());
  if (!needle) return true;
  return normalize(node.name).includes(needle) || normalize(node.path).includes(needle) || normalize(node.id).includes(needle);
}

/** Ids de la proyeccion que cumplen el filtro (texto, comunidad, riesgo, resaltado). */
export function matchingIds(projection: Projection, filter: GraphFilter): Set<string> {
  const communities = new Set(filter.communities);
  const entries = filter.highlight === "entry" ? new Set(entryPoints(projection)) : null;
  const matched = new Set<string>();
  for (const node of projection.nodes) {
    if (!nodeMatchesText(node, filter.text)) continue;
    if (communities.size > 0 && !(node.community && communities.has(node.community))) continue;
    if (filter.minRisk > 0 && (node.riskScore ?? 0) < filter.minRisk) continue;
    if (entries && !entries.has(node.id)) continue;
    if (filter.highlight === "nearCeiling") {
      const ratio = ceilingRatio(node);
      if (ratio === null || ratio < NEAR_CEILING) continue;
    }
    matched.add(node.id);
  }
  return matched;
}

export function isDefaultFilter(filter: GraphFilter): boolean {
  return (
    filter.text === "" &&
    filter.level === DEFAULT_FILTER.level &&
    filter.communities.length === 0 &&
    filter.minRisk === 0 &&
    filter.highlight === null &&
    filter.edgeKinds.length === DEFAULT_FILTER.edgeKinds.length &&
    DEFAULT_FILTER.edgeKinds.every((kind) => filter.edgeKinds.includes(kind))
  );
}

export function toggleIn<T>(values: readonly T[], value: T): T[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

// ───────────────────────── Estadisticas ─────────────────────────

export interface GraphStats {
  readonly nodes: number;
  readonly edges: number;
  readonly modules: number;
  readonly edgesByKind: Readonly<Record<string, number>>;
  readonly byCommunity: ReadonlyMap<string, number>;
}

export function graphStats(snapshot: GraphSnapshot): GraphStats {
  const edgesByKind: Record<string, number> = {};
  for (const edge of snapshot.edges) edgesByKind[edge.kind] = (edgesByKind[edge.kind] ?? 0) + 1;
  const byCommunity = new Map<string, number>();
  let modules = 0;
  for (const node of snapshot.nodes) {
    if (node.kind === "module") modules += 1;
    if (node.community) byCommunity.set(node.community, (byCommunity.get(node.community) ?? 0) + 1);
  }
  return { nodes: snapshot.nodes.length, edges: snapshot.edges.length, modules, edgesByKind, byCommunity };
}

// ───────────────────────── Consultas guardadas ─────────────────────────

export const SAVED_QUERIES_KEY = "nexo.graph.queries.v1";
const MAX_SAVED = 30;

export type StorageLike = Pick<Storage, "getItem" | "setItem">;

const HIGHLIGHTS: readonly GraphHighlight[] = ["entry", "nearCeiling", null];
const LEVELS: readonly GraphLevel[] = ["modules", "classes", "functions"];

/** Sanea un filtro leido de almacenamiento: un valor corrupto nunca rompe la pantalla. */
export function sanitizeFilter(value: unknown): GraphFilter {
  const raw = (typeof value === "object" && value !== null ? value : {}) as Record<string, unknown>;
  const level = LEVELS.includes(raw.level as GraphLevel) ? (raw.level as GraphLevel) : DEFAULT_FILTER.level;
  const edgeKinds = Array.isArray(raw.edgeKinds)
    ? raw.edgeKinds.filter((kind): kind is GraphEdgeKind => EDGE_KINDS.includes(kind as GraphEdgeKind))
    : [...DEFAULT_FILTER.edgeKinds];
  const communities = Array.isArray(raw.communities) ? raw.communities.filter((id): id is string => typeof id === "string").slice(0, 100) : [];
  const minRisk = typeof raw.minRisk === "number" && Number.isFinite(raw.minRisk) ? Math.min(1, Math.max(0, raw.minRisk)) : 0;
  const highlight = HIGHLIGHTS.includes(raw.highlight as GraphHighlight) ? (raw.highlight as GraphHighlight) : null;
  return { text: typeof raw.text === "string" ? raw.text.slice(0, 200) : "", level, edgeKinds, communities, minRisk, highlight };
}

export function loadSavedQueries(storage: StorageLike | null | undefined): SavedGraphQuery[] {
  if (!storage) return [];
  try {
    const parsed: unknown = JSON.parse(storage.getItem(SAVED_QUERIES_KEY) ?? "[]");
    if (!Array.isArray(parsed)) return [];
    const result: SavedGraphQuery[] = [];
    for (const item of parsed) {
      if (typeof item !== "object" || item === null) continue;
      const record = item as Record<string, unknown>;
      if (typeof record.id !== "string" || typeof record.name !== "string" || !record.name.trim()) continue;
      result.push({ id: record.id, name: record.name.slice(0, 80), filter: sanitizeFilter(record.filter) });
    }
    return result.slice(0, MAX_SAVED);
  } catch {
    return [];
  }
}

export function persistSavedQueries(storage: StorageLike | null | undefined, queries: readonly SavedGraphQuery[]): boolean {
  if (!storage) return false;
  try {
    storage.setItem(SAVED_QUERIES_KEY, JSON.stringify(queries.slice(0, MAX_SAVED)));
    return true;
  } catch {
    return false;
  }
}

export function addSavedQuery(queries: readonly SavedGraphQuery[], name: string, filter: GraphFilter, makeId: () => string): SavedGraphQuery[] {
  const clean = name.trim().slice(0, 80);
  if (!clean) return [...queries];
  const without = queries.filter((query) => query.name.toLowerCase() !== clean.toLowerCase());
  return [...without, { id: makeId(), name: clean, filter }].slice(-MAX_SAVED);
}

export function removeSavedQuery(queries: readonly SavedGraphQuery[], id: string): SavedGraphQuery[] {
  return queries.filter((query) => query.id !== id);
}

// ───────────────────────── Subgrafo exportable ─────────────────────────

export const DEFAULT_SUBGRAPH_CAP = 50;

/**
 * Subgrafo acotado alrededor de `root` (BFS bidireccional sobre el grafo COMPLETO, como
 * CodeKnowledgeGraph.export_subgraph): mismo tope por defecto que GraphConfig.subgraph_export_cap.
 */
export function exportSubgraph(snapshot: GraphSnapshot, root: string, cap: number = DEFAULT_SUBGRAPH_CAP): GraphSubgraphExport {
  const byId = new Map(snapshot.nodes.map((node) => [node.id, node] as const));
  if (!byId.has(root) || cap < 1) return { format: "nexo.code_graph.subgraph", version: 1, root, nodes: [], edges: [], truncated: false };
  const adjacent = new Map<string, string[]>();
  for (const edge of snapshot.edges) {
    if (!byId.has(edge.src) || !byId.has(edge.dst)) continue;
    (adjacent.get(edge.src) ?? adjacent.set(edge.src, []).get(edge.src)!).push(edge.dst);
    (adjacent.get(edge.dst) ?? adjacent.set(edge.dst, []).get(edge.dst)!).push(edge.src);
  }
  const selected = new Set<string>([root]);
  let truncated = false;
  let frontier = [root];
  while (frontier.length > 0) {
    const next: string[] = [];
    for (const current of frontier) {
      for (const other of [...new Set(adjacent.get(current) ?? [])].sort()) {
        if (selected.has(other)) continue;
        if (selected.size >= cap) {
          truncated = true;
          continue;
        }
        selected.add(other);
        next.push(other);
      }
    }
    frontier = next;
  }
  return {
    format: "nexo.code_graph.subgraph",
    version: 1,
    root,
    nodes: snapshot.nodes.filter((node) => selected.has(node.id)),
    edges: snapshot.edges.filter((edge) => selected.has(edge.src) && selected.has(edge.dst)),
    truncated,
  };
}

// ───────────────────────── «Pregunta al grafo» (local) ─────────────────────────

/**
 * Respuesta calculada en el renderer a partir del snapshot, sin modelo: localiza el
 * simbolo citado en la pregunta y resume su impacto. Si no encuentra ninguno, lo dice.
 * El texto lo compone quien llama (i18n); aqui solo se devuelven los datos.
 */
export interface LocalAskResult {
  readonly nodeId: string | null;
  readonly candidates: readonly string[];
  readonly impact: Impact | null;
}

const STOPWORDS = new Set(["que", "se", "rompe", "si", "cambio", "cambia", "quien", "quienes", "usa", "usan", "el", "la", "los", "las", "de", "del", "un", "una", "what", "breaks", "if", "change", "who", "uses", "the", "of", "a", "an"]);

export function askLocally(projection: Projection, question: string, selectedId: string | null): LocalAskResult {
  const tokens = normalize(question)
    .split(/[^a-z0-9_./:-]+/u)
    .map((token) => token.replace(/^[.:/-]+|[.:/-]+$/gu, ""))
    .filter((token) => token.length >= 2 && !STOPWORDS.has(token));
  let best: { id: string; score: number } | null = null;
  const candidates: { id: string; score: number }[] = [];
  for (const node of projection.nodes) {
    const name = normalize(node.name);
    const path = normalize(node.path);
    let score = 0;
    for (const token of tokens) {
      if (name === token || name === `${token}.py` || path.endsWith(`/${token}`) || path === token) score = Math.max(score, 3);
      else if (name.includes(token)) score = Math.max(score, 2);
      else if (path.includes(token)) score = Math.max(score, 1);
    }
    if (score > 0) {
      candidates.push({ id: node.id, score });
      if (!best || score > best.score) best = { id: node.id, score };
    }
  }
  const nodeId = best?.id ?? (tokens.length === 0 && selectedId && projection.byId.has(selectedId) ? selectedId : null);
  candidates.sort((a, b) => b.score - a.score || a.id.localeCompare(b.id));
  return {
    nodeId,
    candidates: candidates.slice(0, 8).map((candidate) => candidate.id),
    impact: nodeId ? computeImpact(projection, nodeId) : null,
  };
}

// ───────────────────────── Simbolos y llamadas (pestanas del inspector) ─────────────────────────

export interface SymbolIndex {
  readonly symbolsByPath: ReadonlyMap<string, readonly GraphNodeData[]>;
  readonly callsOut: ReadonlyMap<string, readonly GraphEdgeData[]>;
  readonly callsIn: ReadonlyMap<string, readonly GraphEdgeData[]>;
  readonly byId: ReadonlyMap<string, GraphNodeData>;
}

/** Indices sobre el grafo COMPLETO (independientes del nivel) para simbolos y llamadas. */
export function buildSymbolIndex(snapshot: GraphSnapshot): SymbolIndex {
  const byId = new Map<string, GraphNodeData>();
  const symbolsByPath = new Map<string, GraphNodeData[]>();
  for (const node of snapshot.nodes) {
    byId.set(node.id, node);
    if (node.kind === "class" || node.kind === "function" || node.kind === "method") {
      let list = symbolsByPath.get(node.path);
      if (!list) symbolsByPath.set(node.path, (list = []));
      list.push(node);
    }
  }
  const callsOut = new Map<string, GraphEdgeData[]>();
  const callsIn = new Map<string, GraphEdgeData[]>();
  for (const edge of snapshot.edges) {
    if (edge.kind !== "calls") continue;
    let o = callsOut.get(edge.src);
    if (!o) callsOut.set(edge.src, (o = []));
    o.push(edge);
    let i = callsIn.get(edge.dst);
    if (!i) callsIn.set(edge.dst, (i = []));
    i.push(edge);
  }
  return { symbolsByPath, callsOut, callsIn, byId };
}

export interface NodeCalls {
  /** A quien llama (ids, sin duplicados, sin los propios simbolos del archivo). */
  readonly out: readonly string[];
  /** Quien lo llama. */
  readonly in: readonly string[];
  /** Alguna arista es heuristica (confianza < 1). */
  readonly heuristic: boolean;
}

/** Llamadas de un nodo; para un modulo agrega las de todos sus simbolos. */
export function callsFor(index: SymbolIndex, node: GraphNodeData): NodeCalls {
  const owners = node.kind === "module" ? [node.id, ...(index.symbolsByPath.get(node.path) ?? []).map((symbol) => symbol.id)] : [node.id];
  const own = new Set(owners);
  const out = new Set<string>();
  const inn = new Set<string>();
  let heuristic = false;
  for (const owner of owners) {
    for (const edge of index.callsOut.get(owner) ?? []) {
      if (own.has(edge.dst)) continue;
      out.add(edge.dst);
      if ((edge.confidence ?? 1) < 1) heuristic = true;
    }
    for (const edge of index.callsIn.get(owner) ?? []) {
      if (own.has(edge.src)) continue;
      inn.add(edge.src);
      if ((edge.confidence ?? 1) < 1) heuristic = true;
    }
  }
  return { out: [...out], in: [...inn], heuristic };
}

/** «cadena/camino de A a B» (o «from A to B»): resuelve A y B contra el grafo y busca el camino. */
export interface PathQuestion {
  readonly from: string;
  readonly to: string;
  readonly path: string[] | null;
}

export function askPath(projection: Projection, question: string): PathQuestion | null {
  const match = /(?:\bde\b|\bfrom\b)\s+([^\s,?¿]+)\s+(?:\ba\b|\bto\b|\bhasta\b)\s+([^\s,?¿]+)/iu.exec(question);
  if (!match) return null;
  const from = askLocally(projection, match[1], null).nodeId;
  const to = askLocally(projection, match[2], null).nodeId;
  if (!from || !to || from === to) return null;
  return { from, to, path: findPath(projection, from, to) };
}
