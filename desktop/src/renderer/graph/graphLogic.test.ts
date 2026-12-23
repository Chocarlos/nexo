import { describe, expect, it } from "vitest";
import { makeDemoSnapshot, makeDemoSnapshotWithSymbols, makeSyntheticSnapshot } from "./demoGraph";
import {
  addSavedQuery,
  askLocally,
  askPath,
  buildSymbolIndex,
  callsFor,
  ceilingRatio,
  computeImpact,
  entryPoints,
  exportSubgraph,
  findPath,
  graphStats,
  isDefaultFilter,
  loadSavedQueries,
  matchingIds,
  persistSavedQueries,
  projectGraph,
  relationMap,
  removeSavedQuery,
  sanitizeFilter,
  SAVED_QUERIES_KEY,
  toggleIn,
} from "./graphLogic";
import { DEFAULT_FILTER, type GraphEdgeData, type GraphNodeData, type GraphSnapshot } from "./model";

const mod = (id: string, over: Partial<GraphNodeData> = {}): GraphNodeData => ({ id, kind: "module", path: id, name: id, ...over });
const imp = (src: string, dst: string): GraphEdgeData => ({ src, dst, kind: "imports", confidence: 1 });
const tst = (src: string, dst: string): GraphEdgeData => ({ src, dst, kind: "tested_by", confidence: 1 });

// a -> b -> c ; d -> b ; e -> a ; b tiene test tb ; e tiene test te ; ciclo x <-> y
const SNAP: GraphSnapshot = {
  nodes: [mod("a"), mod("b"), mod("c"), mod("d"), mod("e"), mod("tb", { kind: "test" }), mod("te", { kind: "test" }), mod("x"), mod("y")],
  edges: [imp("a", "b"), imp("b", "c"), imp("d", "b"), imp("e", "a"), tst("b", "tb"), tst("e", "te"), imp("x", "y"), imp("y", "x")],
};

describe("computeImpact", () => {
  const p = projectGraph(SNAP, "modules");

  it("separa dependientes directos, cadena, dependencias y tests", () => {
    const impact = computeImpact(p, "b");
    expect([...impact.dependents].sort()).toEqual(["a", "d"]);
    expect([...impact.chain].sort()).toEqual(["a", "d", "e"]);
    expect(impact.chainDepth.get("a")).toBe(1);
    expect(impact.chainDepth.get("e")).toBe(2);
    expect(impact.dependencies).toEqual(["c"]);
    expect(impact.tests).toEqual(["tb"]);
    // tests afectados: los de b y los de su cadena (e -> te)
    expect([...impact.affectedTests].sort()).toEqual(["tb", "te"]);
    expect(impact.truncated).toBe(false);
  });

  it("un punto de entrada no tiene dependientes y una hoja no tiene dependencias", () => {
    expect(computeImpact(p, "e").dependents).toEqual([]);
    expect(computeImpact(p, "c").dependencies).toEqual([]);
  });

  it("tolera ciclos y no se incluye a si mismo en la cadena", () => {
    const impact = computeImpact(p, "x");
    expect(impact.chain).toEqual(["y"]);
    expect(impact.dependents).toEqual(["y"]);
  });

  it("para un test devuelve lo que cubre", () => {
    expect(computeImpact(p, "tb").tests).toEqual(["b"]);
  });

  it("un id desconocido devuelve un impacto vacio sin lanzar", () => {
    const impact = computeImpact(p, "nope");
    expect(impact.chain).toEqual([]);
    expect(impact.affectedTests).toEqual([]);
  });

  it("acota el recorrido con maxNodes y lo marca como truncado", () => {
    const nodes = Array.from({ length: 50 }, (_, i) => mod(`n${i}`));
    const edges = nodes.slice(1).map((n, i) => imp(n.id, nodes[i].id));
    const proj = projectGraph({ nodes, edges }, "modules");
    const impact = computeImpact(proj, "n0", { maxNodes: 10 });
    expect(impact.chain.length).toBe(10);
    expect(impact.truncated).toBe(true);
  });

  it("relationMap marca seleccion, usa, lo usan, cadena y tests", () => {
    const rel = relationMap(p, computeImpact(p, "b"));
    expect(rel.get("b")).toBe("sel");
    expect(rel.get("c")).toBe("dep");
    expect(rel.get("a")).toBe("dnt");
    expect(rel.get("e")).toBe("chain");
    expect(rel.get("tb")).toBe("tst");
    expect(rel.get("x")).toBeUndefined();
    expect(relationMap(p, null).size).toBe(0);
  });
});

describe("projectGraph", () => {
  const snap = makeDemoSnapshotWithSymbols();

  it("en modulos pliega las llamadas entre simbolos al modulo que los contiene", () => {
    const p = projectGraph(snap, "modules");
    expect(p.nodes.every((n) => n.kind === "module" || n.kind === "test")).toBe(true);
    const life = "nexo/runtime/lifecycle.py";
    expect(p.out.get(life)?.some((e) => e.dst === "nexo/runtime/scheduler.py" && e.kind === "imports")).toBe(true);
    // sin autoaristas ni duplicados
    expect(p.edges.every((e) => e.src !== e.dst)).toBe(true);
    const keys = p.edges.map((e) => `${e.src}|${e.dst}|${e.kind}`);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("en funciones solo deja simbolos y sus llamadas", () => {
    const p = projectGraph(snap, "functions");
    expect(p.nodes.map((n) => n.kind).every((k) => k === "function" || k === "method" || k === "test")).toBe(true);
    expect(p.edges.every((e) => e.kind === "calls")).toBe(true);
    expect(p.edges.length).toBeGreaterThan(0);
  });

  it("en clases conserva la herencia entre clases", () => {
    const p = projectGraph(snap, "classes");
    expect(p.edges.some((e) => e.kind === "inherits")).toBe(true);
  });

  it("respeta el filtro de tipos de arista", () => {
    const p = projectGraph(makeDemoSnapshot(), "modules", ["tested_by"]);
    expect(p.edges.every((e) => e.kind === "tested_by")).toBe(true);
  });
});

describe("demo del board", () => {
  const snap = makeDemoSnapshot();
  const p = projectGraph(snap, "modules");

  it("lifecycle.py tiene los vecinos del board", () => {
    const life = "nexo/runtime/lifecycle.py";
    const impact = computeImpact(p, life);
    expect(impact.dependents).toHaveLength(4); // session, http, cli, tui
    expect(impact.dependencies).toHaveLength(6);
    expect(impact.chain.length).toBeGreaterThanOrEqual(5); // + multiplexer
    expect(impact.tests).toHaveLength(2);
  });

  it("entryPoints no incluye tests ni nodos usados", () => {
    const entries = entryPoints(p);
    expect(entries).toContain("nexo/cli.py");
    expect(entries).not.toContain("nexo/runtime/lifecycle.py");
    expect(entries.some((id) => id.startsWith("tests/"))).toBe(false);
  });

  it("ceilingRatio solo existe cuando hay loc y techo", () => {
    const byPath = (path: string) => snap.nodes.find((n) => n.path === path)!;
    expect(ceilingRatio(byPath("nexo/runtime/lifecycle.py"))).toBeCloseTo(978 / 980);
    expect(ceilingRatio(byPath("nexo/redaction.py"))).toBeNull();
    expect(ceilingRatio(mod("z"))).toBeNull();
  });

  it("graphStats cuenta nodos, aristas, modulos y comunidades", () => {
    const stats = graphStats(snap);
    expect(stats.nodes).toBe(snap.nodes.length);
    expect(stats.edges).toBe(snap.edges.length);
    expect(stats.modules).toBe(snap.nodes.filter((n) => n.kind === "module").length);
    expect(stats.edgesByKind.imports).toBe(32);
    expect(stats.byCommunity.get("run")).toBe(7);
  });
});

describe("findPath", () => {
  const p = projectGraph(SNAP, "modules");
  it("encuentra el camino mas corto siguiendo uso", () => {
    expect(findPath(p, "e", "c")).toEqual(["e", "a", "b", "c"]);
    expect(findPath(p, "a", "a")).toEqual(["a"]);
  });
  it("devuelve null si no hay camino o el nodo no existe", () => {
    expect(findPath(p, "c", "a")).toBeNull();
    expect(findPath(p, "a", "nope")).toBeNull();
  });
});

describe("filtros", () => {
  const snap = makeDemoSnapshot();
  const p = projectGraph(snap, "modules");

  it("busca por nombre, ruta e id sin distinguir mayusculas ni tildes", () => {
    expect(matchingIds(p, { ...DEFAULT_FILTER, text: "LIFECYCLE" }).size).toBe(2); // modulo + test
    expect(matchingIds(p, { ...DEFAULT_FILTER, text: "bridge/" }).size).toBe(3);
    expect(matchingIds(p, { ...DEFAULT_FILTER, text: "zzz" }).size).toBe(0);
  });

  it("filtra por comunidad y por riesgo minimo", () => {
    expect(matchingIds(p, { ...DEFAULT_FILTER, communities: ["seg"] }).size).toBe(4);
    const risky = matchingIds(p, { ...DEFAULT_FILTER, minRisk: 0.7 });
    expect(risky.size).toBeGreaterThan(0);
    expect([...risky].every((id) => (p.byId.get(id)?.riskScore ?? 0) >= 0.7)).toBe(true);
  });

  it("resalta puntos de entrada y nodos cerca del techo", () => {
    const entries = matchingIds(p, { ...DEFAULT_FILTER, highlight: "entry" });
    expect(entries.has("nexo/cli.py")).toBe(true);
    const near = matchingIds(p, { ...DEFAULT_FILTER, highlight: "nearCeiling" });
    expect(near.has("nexo/runtime/lifecycle.py")).toBe(true);
    expect(near.has("nexo/redaction.py")).toBe(false);
  });

  it("isDefaultFilter y toggleIn", () => {
    expect(isDefaultFilter(DEFAULT_FILTER)).toBe(true);
    expect(isDefaultFilter({ ...DEFAULT_FILTER, text: "x" })).toBe(false);
    expect(isDefaultFilter({ ...DEFAULT_FILTER, edgeKinds: ["imports"] })).toBe(false);
    expect(toggleIn(["a"], "b")).toEqual(["a", "b"]);
    expect(toggleIn(["a", "b"], "a")).toEqual(["b"]);
  });
});

describe("consultas guardadas", () => {
  const memory = () => {
    const data = new Map<string, string>();
    return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), data };
  };

  it("guarda, recarga y elimina consultas", () => {
    const storage = memory();
    let n = 0;
    let queries = addSavedQuery([], "  Riesgo alto ", { ...DEFAULT_FILTER, minRisk: 0.7 }, () => `q${++n}`);
    queries = addSavedQuery(queries, "Seguridad", { ...DEFAULT_FILTER, communities: ["seg"] }, () => `q${++n}`);
    expect(persistSavedQueries(storage, queries)).toBe(true);
    const loaded = loadSavedQueries(storage);
    expect(loaded.map((q) => q.name)).toEqual(["Riesgo alto", "Seguridad"]);
    expect(loaded[0].filter.minRisk).toBe(0.7);
    expect(removeSavedQuery(loaded, "q1").map((q) => q.name)).toEqual(["Seguridad"]);
  });

  it("un nombre repetido sustituye a la consulta anterior y un nombre vacio se ignora", () => {
    let n = 0;
    const base = addSavedQuery([], "A", DEFAULT_FILTER, () => `q${++n}`);
    const replaced = addSavedQuery(base, "a", { ...DEFAULT_FILTER, minRisk: 0.5 }, () => `q${++n}`);
    expect(replaced).toHaveLength(1);
    expect(replaced[0].filter.minRisk).toBe(0.5);
    expect(addSavedQuery(base, "   ", DEFAULT_FILTER, () => "x")).toHaveLength(1);
  });

  it("datos corruptos o almacenamiento roto nunca lanzan", () => {
    const storage = memory();
    storage.setItem(SAVED_QUERIES_KEY, "{no es json");
    expect(loadSavedQueries(storage)).toEqual([]);
    storage.setItem(SAVED_QUERIES_KEY, JSON.stringify([{ id: 1 }, null, { id: "x", name: "ok", filter: { level: "zzz", minRisk: 9, edgeKinds: ["imports", "raro"] } }]));
    const [only] = loadSavedQueries(storage);
    expect(only.filter).toMatchObject({ level: "modules", minRisk: 1, edgeKinds: ["imports"] });
    expect(loadSavedQueries(null)).toEqual([]);
    expect(persistSavedQueries(null, [])).toBe(false);
    const throwing = { getItem: () => { throw new Error("x"); }, setItem: () => { throw new Error("x"); } };
    expect(loadSavedQueries(throwing)).toEqual([]);
    expect(persistSavedQueries(throwing, [])).toBe(false);
    expect(sanitizeFilter("basura")).toEqual(DEFAULT_FILTER);
  });
});

describe("exportSubgraph", () => {
  const snap = makeDemoSnapshot();
  it("exporta el vecindario del nodo con sus aristas internas", () => {
    const life = "nexo/runtime/lifecycle.py";
    const sub = exportSubgraph(snap, life, 50);
    expect(sub.format).toBe("nexo.code_graph.subgraph");
    expect(sub.root).toBe(life);
    expect(sub.nodes.some((n) => n.id === life)).toBe(true);
    const ids = new Set(sub.nodes.map((n) => n.id));
    expect(sub.edges.every((e) => ids.has(e.src) && ids.has(e.dst))).toBe(true);
    expect(sub.truncated).toBe(false);
  });
  it("respeta el tope y marca truncado", () => {
    const sub = exportSubgraph(snap, "nexo/runtime/lifecycle.py", 5);
    expect(sub.nodes).toHaveLength(5);
    expect(sub.truncated).toBe(true);
  });
  it("un root desconocido devuelve un subgrafo vacio", () => {
    expect(exportSubgraph(snap, "nope").nodes).toEqual([]);
    expect(exportSubgraph(snap, "nexo/cli.py", 0).nodes).toEqual([]);
  });
});

describe("askLocally", () => {
  const snap = makeDemoSnapshot();
  const p = projectGraph(snap, "modules");
  it("localiza el simbolo citado y calcula su impacto", () => {
    const result = askLocally(p, "¿qué se rompe si cambio lifecycle?", null);
    expect(result.nodeId).toBe("nexo/runtime/lifecycle.py");
    expect(result.impact?.dependents).toHaveLength(4);
  });
  it("sin coincidencia no inventa nodo", () => {
    const result = askLocally(p, "¿qué pasa con zorbulon?", null);
    expect(result.nodeId).toBeNull();
    expect(result.impact).toBeNull();
  });
  it("sin tokens usa la seleccion", () => {
    expect(askLocally(p, "que se rompe si cambio", "nexo/cli.py").nodeId).toBe("nexo/cli.py");
  });
});

describe("rendimiento", () => {
  it("proyecta y calcula el impacto de 30 000 nodos con ~60 000 aristas con holgura", () => {
    const snap = makeSyntheticSnapshot(30_000);
    // Mejor de 2 pasadas para absorber GC/CI cargado sin perder la deteccion de un coste cuadratico.
    let best = Infinity;
    let chain = 0;
    for (let run = 0; run < 2; run += 1) {
      const start = performance.now();
      const p = projectGraph(snap, "modules");
      const impact = computeImpact(p, snap.nodes[1].id);
      matchingIds(p, { ...DEFAULT_FILTER, text: "mod1" });
      best = Math.min(best, performance.now() - start);
      chain = impact.chain.length;
    }
    expect(best).toBeLessThan(8000);
    expect(chain).toBeGreaterThan(0);
  });
});

describe("simbolos y llamadas", () => {
  const snap = makeDemoSnapshotWithSymbols();
  const index = buildSymbolIndex(snap);
  const life = "nexo/runtime/lifecycle.py";

  it("agrupa los simbolos por archivo", () => {
    expect(index.symbolsByPath.get(life)?.map((s) => s.name).sort()).toEqual(["LifecycleManager", "LifecycleManager.tick", "start_job"]);
  });

  it("las llamadas de un modulo agregan las de sus simbolos y excluyen las internas", () => {
    const calls = callsFor(index, index.byId.get(life)!);
    expect([...calls.out].sort()).toEqual(["nexo/runtime/execution.py::run_action", "nexo/runtime/scheduler.py::Scheduler.next_job"]);
    expect(calls.heuristic).toBe(true);
    // start_job llama a tick, pero ambos son del mismo archivo: no cuenta como entrante.
    expect(calls.in).toEqual([]);
  });

  it("las llamadas de un metodo concreto", () => {
    const calls = callsFor(index, index.byId.get(`${life}::LifecycleManager.tick`)!);
    expect(calls.in).toEqual([`${life}::start_job`]);
    expect(calls.out).toHaveLength(2);
  });
});

describe("askPath", () => {
  const p = projectGraph(makeDemoSnapshot(), "modules");
  it("responde a «de A a B» con el camino mas corto", () => {
    const result = askPath(p, "cadena de cli a redaction")!;
    expect(result.path?.[0]).toBe("nexo/cli.py");
    expect(result.path?.at(-1)).toBe("nexo/redaction.py");
  });
  it("devuelve null path si no hay camino y null si no es una pregunta de camino", () => {
    expect(askPath(p, "camino de redaction a cli")!.path).toBeNull();
    expect(askPath(p, "que se rompe si cambio lifecycle")).toBeNull();
  });
});
